"""经费核对单：把通用经费表里的出账记录做成一份可复核、可会签、可追溯的快照文件。

设计要点（对应业务场景）：

1. 核对单是一次「复核」的冻结结果：金额、关联评价、会签资格、可付款额度
   都在建单那一刻写进 items，之后补交评价只新增凭据，绝不回写历史文件。
2. 关联服务评价必须按「关联服务类型 + 关联服务ID」精确匹配，不能只看
   服务项文本里的编号，否则同编号的别的服务会串进文件。
3. 一份核对单可以提交会签申请；试算文件的申请默认暂扣付款确认，只有正式
   经费出账文件（kind=formal）签发后才办理付款。
4. 同一笔经费只有一个可付款额度：付款按经费 ID 全局去重，银行回执按
   bank_ref 幂等，重送只记一次到账。
5. 补件凭据绑定到核对单的轮次；会签人可以从旧试算文件 run 待签申请，
   看到可付款金额、原文件保留的佐证以及这笔钱要在哪份正式文件上继续。
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any

from app.store import store

SHEETS = "_fund_review_sheets"
REQUESTS = "_fund_review_requests"
SUPPLEMENTS = "_fund_review_supplements"
PAYMENTS = "_fund_review_payments"

# 会签资格 / 付款状态常量
ELIGIBLE = "可会签"
PENDING_SUPPLEMENT = "待补件"
WAITING_ISSUE = "待签发"
PAID = "已付讫"
WITHHELD = "暂扣"
READY_TO_PAY = "待付款"
REQUEST_PENDING = "待会签"
REQUEST_PAID = "已付款"
REQUEST_SUPERSEDED = "已由其他申请承接"


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _money(value: Any) -> float:
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return 0.0


def _money_text(value: Any) -> str:
    return f"{_money(value):.2f}"


def _next_seq(rows: list[dict[str, Any]], field: str, prefix: str, year: int) -> str:
    used = 0
    for row in rows:
        current = str(row.get(field, ""))
        if current.startswith(f"{prefix}-{year}-"):
            used = max(used, _int(current.rsplit("-", 1)[-1]) or 0)
    return f"{prefix}-{year}-{used + 1:04d}"


def _service_link(row: dict[str, Any]) -> tuple[str, int | None]:
    return str(row.get("关联服务类型") or ""), _int(row.get("关联服务ID"))


def _eval_matches(evaluation: dict[str, Any], service_type: str, service_id: int | None) -> bool:
    """评价是否属于这笔经费关联的那一项服务。

    只认结构化的「类型 + 编号」；服务项文本一律不参与匹配。
    """
    if not service_type or service_id is None:
        return False
    eval_type, eval_id = _service_link(evaluation)
    return eval_type == service_type and eval_id == service_id


def _eval_status_usable(evaluation: dict[str, Any]) -> bool:
    return str(evaluation.get("status", "")) != "已撤回"


class FundReviewService:
    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------
    def _sheets(self) -> list[dict[str, Any]]:
        return store.rows(SHEETS)

    def _requests(self) -> list[dict[str, Any]]:
        return store.rows(REQUESTS)

    def _supplements(self) -> list[dict[str, Any]]:
        return store.rows(SUPPLEMENTS)

    def _payments(self) -> list[dict[str, Any]]:
        return store.rows(PAYMENTS)

    def _sheet(self, number: str) -> dict[str, Any] | None:
        for sheet in self._sheets():
            if sheet.get("sheet_number") == number:
                return sheet
        return None

    def _request(self, request_id: int) -> dict[str, Any] | None:
        for request in self._requests():
            if _int(request.get("id")) == request_id:
                return request
        return None

    def _linked_evals(self, service_type: str, service_id: int | None) -> list[dict[str, Any]]:
        return [
            row for row in store.rows("service_eval")
            if _eval_matches(row, service_type, service_id) and _eval_status_usable(row)
        ]

    def _eval_snapshot(self, evaluation: dict[str, Any]) -> dict[str, Any]:
        service_type, service_id = _service_link(evaluation)
        return {
            "评价ID": evaluation.get("id"),
            "登记编号": evaluation.get("登记编号", ""),
            "评价对象": evaluation.get("评价对象", ""),
            "评分": evaluation.get("评分", ""),
            "反馈建议": evaluation.get("反馈建议", ""),
            "状态": evaluation.get("status", ""),
            "关联服务类型": service_type,
            "关联服务ID": service_id,
        }

    def _build_item(self, fund: dict[str, Any], *, sign: bool) -> dict[str, Any]:
        service_type, service_id = _service_link(fund)
        evals = self._linked_evals(service_type, service_id) if service_type and service_id is not None else []
        evidence = [self._eval_snapshot(row) for row in sorted(
            evals, key=lambda row: _int(row.get("id")) or 0)]
        amount = _money(fund.get("金额"))
        signed = _money(fund.get("已签金额"))

        if not service_type or service_id is None:
            # 不挂服务评价的经费不需要补件，直接按已签金额判断。
            eligibility = ELIGIBLE
        elif evidence:
            eligibility = ELIGIBLE
        else:
            eligibility = PENDING_SUPPLEMENT

        # 正式出账文件只给「资格成立」的经费签发金额；试算文件不动钱。
        if sign and eligibility == ELIGIBLE and signed <= 0:
            signed = amount
            fund["已签金额"] = amount
            fund["审批状态"] = "已签发"

        # 可付款金额是「资格成立后这笔钱应是多少」；能不能真正付出去，
        # 还要看经费是否已在正式出账文件上签发（已签金额 > 0）。
        payable = amount if eligibility == ELIGIBLE else 0.0
        primary = evidence[-1] if evidence else None
        return {
            "经费ID": fund.get("id"),
            "登记编号": fund.get("登记编号", ""),
            "支出项目": fund.get("支出项目", ""),
            "金额": amount,
            "已签金额": signed,
            "可付款金额": round(payable, 2),
            "会签资格": eligibility,
            "暂缺补件": eligibility == PENDING_SUPPLEMENT,
            "关联服务类型": service_type,
            "关联服务ID": service_id,
            "关联老人ID": fund.get("关联老人ID"),
            "评价": primary,
            "佐证": evidence,
        }

    def _now_sheet_number(self) -> str:
        year = datetime.now().year
        return _next_seq(self._sheets(), "sheet_number", "RECON", year)

    def _now_request_number(self) -> str:
        year = datetime.now().year
        return _next_seq(self._requests(), "request_number", "SIGN", year)

    def _now_credential_number(self) -> str:
        year = datetime.now().year
        return _next_seq(self._supplements(), "credential_number", "SUPP", year)

    def _now_payment_number(self) -> str:
        year = datetime.now().year
        return _next_seq(self._payments(), "payment_number", "PAY", year)

    # ------------------------------------------------------------------
    # 核对单
    # ------------------------------------------------------------------
    def create_sheet(
        self,
        fund_ids: list[int],
        *,
        kind: str = "trial",
        signer: str = "",
        round_no: int | None = None,
        batch: str = "",
        remark: str = "",
    ) -> dict[str, Any]:
        kind = (kind or "trial").strip()
        if kind not in ("trial", "formal"):
            return {"ok": False, "message": f"核对单类型只支持 trial / formal，收到 {kind}"}
        if not fund_ids:
            return {"ok": False, "message": "请先选择本轮要复核的经费"}

        funds: list[dict[str, Any]] = []
        seen: set[int] = set()
        for raw in fund_ids:
            fund_id = _int(raw)
            if fund_id is None or fund_id in seen:
                continue
            fund = store.find("fund_use", fund_id)
            if fund is None:
                return {"ok": False, "message": f"经费 {fund_id} 不存在"}
            seen.add(fund_id)
            funds.append(fund)
        if not funds:
            return {"ok": False, "message": "没有可复核的有效经费"}

        items = [self._build_item(fund, sign=kind == "formal") for fund in funds]
        number = self._now_sheet_number()
        if round_no is None:
            round_no = 1 + sum(1 for sheet in self._sheets() if sheet.get("kind") == kind)
        sheet = {
            "sheet_number": number,
            "kind": kind,
            "round": int(round_no),
            "signer": signer,
            "batch": batch or str(funds[0].get("批次编号") or ""),
            "remark": remark,
            "status": "待会签",
            "created_at": _now(),
            "items": items,
            "金额合计": round(sum(item["金额"] for item in items), 2),
            "可付款合计": round(sum(item["可付款金额"] for item in items), 2),
            "暂缺补件数": sum(1 for item in items if item["暂缺补件"]),
        }
        self._sheets().append(sheet)
        return {"ok": True, "message": f"已生成经费核对单 {number}", "sheet": copy.deepcopy(sheet)}

    def get_sheet(self, number: str) -> dict[str, Any] | None:
        sheet = self._sheet(number)
        if sheet is None:
            return None
        payload = copy.deepcopy(sheet)
        payload["supplements"] = self._supplements_for(number)
        payload["requests"] = [
            self._request_view(row) for row in self._requests()
            if row.get("sheet_number") == number
        ]
        payload["历史文件"] = True
        # 当前复核结果只作参考，放在独立字段里；顶层的 items / 金额 / 佐证
        # 永远是这份文件签发时的快照，补件不会改写它们。
        payload["当前复核结果"] = self._current_review(number)
        payload["补件说明"] = self._supplement_notes(number)
        return payload

    def list_sheets(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(row) for row in reversed(self._sheets())]

    @staticmethod
    def _csv_cell(value: Any) -> Any:
        text = str(value if value is not None else "")
        if text.startswith(("=", "+", "-", "@")):
            return "'" + text
        return text

    def export_sheet_csv(self, number: str) -> tuple[bool, str, str]:
        sheet = self._sheet(number)
        if sheet is None:
            return False, "", f"核对单 {number} 不存在"
        import csv
        import io

        output = io.StringIO()
        output.write("﻿")
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow([
            "核对单编号", "复核类型", "复核轮次", "经费登记编号", "支出项目", "金额",
            "已签金额", "可付款金额", "会签资格", "关联服务类型", "关联服务ID",
            "评价编号", "评价对象", "评分", "反馈建议", "佐证编号",
        ])
        for item in sheet["items"]:
            primary = item.get("评价") or {}
            writer.writerow([
                self._csv_cell(sheet["sheet_number"]),
                self._csv_cell(sheet["kind"]),
                self._csv_cell(sheet["round"]),
                self._csv_cell(item["登记编号"]),
                self._csv_cell(item["支出项目"]),
                _money_text(item["金额"]),
                _money_text(item["已签金额"]),
                _money_text(item["可付款金额"]),
                self._csv_cell(item["会签资格"]),
                self._csv_cell(item.get("关联服务类型", "")),
                self._csv_cell(item.get("关联服务ID", "")),
                self._csv_cell(primary.get("评价ID", "")),
                self._csv_cell(primary.get("评价对象", "")),
                self._csv_cell(primary.get("评分", "")),
                self._csv_cell(primary.get("反馈建议", "")),
                self._csv_cell("|".join(str(e.get("评价ID")) for e in item.get("佐证", []))),
            ])
        return True, output.getvalue(), f"{number}.csv"

    # ------------------------------------------------------------------
    # 服务评价补件
    # ------------------------------------------------------------------
    def _supplements_for(self, number: str, round_no: int | None = None) -> list[dict[str, Any]]:
        return [
            copy.deepcopy(row) for row in self._supplements()
            if row.get("sheet_number") == number
            and (round_no is None or _int(row.get("round")) == round_no)
        ]

    def _find_item(self, sheet: dict[str, Any], *, fund_id: int | None = None,
                   service_type: str = "", service_id: int | None = None) -> dict[str, Any] | None:
        for item in sheet["items"]:
            if fund_id is not None and _int(item.get("经费ID")) == fund_id:
                return item
            if service_type and service_id is not None \
                    and item.get("关联服务类型") == service_type \
                    and _int(item.get("关联服务ID")) == service_id:
                return item
        return None

    def add_supplement(
        self,
        sheet_number: str,
        *,
        eval_id: int | None = None,
        values: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        sheet = self._sheet(sheet_number)
        if sheet is None:
            return {"ok": False, "message": f"核对单 {sheet_number} 不存在"}

        values = values or {}
        evaluation: dict[str, Any] | None = None
        if eval_id is not None:
            evaluation = store.find("service_eval", int(eval_id))
            if evaluation is None:
                return {"ok": False, "message": f"评价 {eval_id} 不存在"}
        else:
            service_type = str(values.get("关联服务类型") or "")
            service_id = _int(values.get("关联服务ID"))
            item = self._find_item(sheet, service_type=service_type, service_id=service_id)
            if item is None:
                return {"ok": False, "message": "补交的评价与核对单中的经费没有对应的服务关联"}
            evaluation = self._create_evaluation(values, item)

        service_type, service_id = _service_link(evaluation)
        item = self._find_item(sheet, service_type=service_type, service_id=service_id)
        if item is None:
            return {
                "ok": False,
                "message": "该评价不属于本核对单关联的服务，不能作为本轮补件",
            }

        existing = next((
            row for row in self._supplements()
            if row.get("sheet_number") == sheet_number
            and _int(row.get("eval_id")) == _int(evaluation.get("id"))
        ), None)
        if existing is not None:
            credential = copy.deepcopy(existing)
        else:
            credential = {
                "credential_number": self._now_credential_number(),
                "sheet_number": sheet_number,
                "round": sheet["round"],
                "kind": sheet["kind"],
                "eval_id": evaluation.get("id"),
                "经费ID": item["经费ID"],
                "关联服务类型": service_type,
                "关联服务ID": service_id,
                "评价": self._eval_snapshot(evaluation),
                "delivered_at": _now(),
            }
            self._supplements().append(credential)

        return {
            "ok": True,
            "message": f"评价凭据已交到核对单 {sheet_number} 第 {sheet['round']} 轮",
            "credential": copy.deepcopy(credential),
            "next_handling": self._next_handling(sheet, item, credential),
        }

    def _create_evaluation(self, values: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        rows = store.rows("service_eval")
        new_id = max((_int(row.get("id")) or 0 for row in rows), default=0) + 1
        service_type = item.get("关联服务类型", "")
        service_id = _int(item.get("关联服务ID"))
        evaluation = {
            "id": new_id,
            "status": "已确认",
            "pending": False,
            "abnormal": _int(values.get("评分")) is not None and (_int(values.get("评分")) or 5) < 3,
            "评价对象": values.get("评价对象") or "补件评价",
            "服务项": values.get("服务项") or f"{service_type}({service_id})",
            "评分": str(values.get("评分") or ""),
            "反馈建议": values.get("反馈建议") or "",
            "登记编号": f"SERV-{new_id:04d}",
            "负责人": values.get("负责人") or "会计",
            "生效版本": "v1",
            "备注说明": "服务评价补件",
            "关联服务类型": service_type,
            "关联服务ID": service_id,
        }
        rows.append(evaluation)
        return evaluation

    def _next_handling(
        self, sheet: dict[str, Any], item: dict[str, Any], credential: dict[str, Any],
    ) -> dict[str, Any]:
        """补件后告诉会签人：从这份旧试算文件还能继续办哪一笔。"""
        formal = self._formal_sheet_for(_int(item.get("经费ID")))
        request = next((
            row for row in self._requests()
            if row.get("sheet_number") == sheet["sheet_number"]
            and any(_int(entry.get("经费ID")) == _int(item.get("经费ID"))
                    for entry in row.get("items", []))
        ), None)
        return {
            "sheet_number": sheet["sheet_number"],
            "round": sheet["round"],
            "经费ID": item["经费ID"],
            "支出项目": item["支出项目"],
            "原文件佐证": copy.deepcopy(item.get("佐证", [])),
            "补件佐证": copy.deepcopy(credential.get("评价")),
            "可付款金额": item["金额"],
            "可运行申请": request.get("request_number") if request else None,
            "承接文件": formal.get("sheet_number") if formal else None,
            "继续办理": (
                f"{_money_text(item['金额'])} 需在正式经费出账文件 {formal['sheet_number']} 上继续办理"
                if formal
                else "补件已收，需先出正式经费出账文件才能办理付款"
            ),
        }

    def _supplement_notes(self, number: str) -> list[dict[str, Any]]:
        """把补件凭据按轮次列清：每份凭据只对应它送达时的那一轮。"""
        notes = []
        for credential in self._supplements_for(number):
            item = self._find_item(
                self._sheet(number) or {"items": []},
                fund_id=_int(credential.get("经费ID")),
            )
            paid = self._payment_for_fund(_int(credential.get("经费ID")))
            formal = self._formal_sheet_for(_int(credential.get("经费ID")))
            notes.append({
                "credential_number": credential.get("credential_number"),
                "round": credential.get("round"),
                "经费ID": credential.get("经费ID"),
                "支出项目": item.get("支出项目") if item else "",
                "可付款金额": item.get("可付款金额") if item else 0.0,
                "原文件佐证": copy.deepcopy(item.get("佐证", [])) if item else [],
                "补件佐证": copy.deepcopy(credential.get("评价")),
                "承接文件": paid.get("sheet_number") if paid else (
                    formal.get("sheet_number") if formal else None),
                "继续办理": (
                    f"已由付款 {paid['payment_number']} 承接，不再重复付款" if paid
                    else (f"需在正式经费出账文件 {formal['sheet_number']} 上办理"
                          if formal else "需先出正式经费出账文件")
                ),
            })
        return notes

    def _formal_sheet_for(self, fund_id: int | None) -> dict[str, Any] | None:
        if fund_id is None:
            return None
        for sheet in reversed(self._sheets()):
            if sheet.get("kind") != "formal":
                continue
            if any(_int(item.get("经费ID")) == fund_id for item in sheet.get("items", [])):
                return sheet
        return None

    # ------------------------------------------------------------------
    # 会签申请
    # ------------------------------------------------------------------
    def submit_countersign(
        self,
        sheet_number: str,
        *,
        signer: str = "",
        fund_ids: list[int] | None = None,
        withhold_payment: bool = True,
    ) -> dict[str, Any]:
        sheet = self._sheet(sheet_number)
        if sheet is None:
            return {"ok": False, "message": f"核对单 {sheet_number} 不存在"}

        existing = next((
            row for row in self._requests() if row.get("sheet_number") == sheet_number
        ), None)
        if existing is not None:
            return {
                "ok": True,
                "message": f"核对单 {sheet_number} 已有会签申请 {existing['request_number']}",
                "request": self._request_view(existing),
            }

        selected = sheet["items"]
        if fund_ids:
            wanted = {_int(fid) for fid in fund_ids if _int(fid) is not None}
            selected = [item for item in selected if _int(item.get("经费ID")) in wanted]
            if not selected:
                return {"ok": False, "message": "所选经费不在该核对单内"}

        request = {
            "id": max((_int(row.get("id")) or 0 for row in self._requests()), default=0) + 1,
            "request_number": self._now_request_number(),
            "sheet_number": sheet_number,
            "sheet_kind": sheet["kind"],
            "round": sheet["round"],
            "signer": signer or sheet.get("signer") or "会签人",
            "status": REQUEST_PENDING,
            # 试算文件永远只能暂扣；正式文件可以按调用方要求直接进入待付款。
            "付款状态": WITHHELD if (withhold_payment or sheet["kind"] == "trial") else READY_TO_PAY,
            "created_at": _now(),
            "items": copy.deepcopy(selected),
            "可付款金额合计": round(sum(item["可付款金额"] for item in selected), 2),
            "已签金额合计": round(sum(item["已签金额"] for item in selected), 2),
            "付款回执": None,
            "last_run": None,
        }
        self._requests().append(request)
        sheet["status"] = "已提交会签"
        return {
            "ok": True,
            "message": f"已从核对单 {sheet_number} 提交会签申请 {request['request_number']}",
            "request": self._request_view(request),
        }

    def _request_view(self, request: dict[str, Any]) -> dict[str, Any]:
        payload = copy.deepcopy(request)
        allocation: list[dict[str, Any]] = []
        for item in request.get("items", []):
            paid = self._payment_for_fund(_int(item.get("经费ID")))
            allocation.append({
                "经费ID": item.get("经费ID"),
                "金额": item.get("金额"),
                "已签金额": item.get("已签金额"),
                "可付款金额": item.get("可付款金额"),
                "付款编号": paid.get("payment_number") if paid else None,
                "承接申请编号": paid.get("request_number") if paid else None,
            })
        payload["付款分配"] = allocation
        return payload

    def get_request(self, request_id: int) -> dict[str, Any] | None:
        request = self._request(request_id)
        return self._request_view(request) if request else None

    def list_requests(self) -> list[dict[str, Any]]:
        return [self._request_view(row) for row in reversed(self._requests())]

    # ------------------------------------------------------------------
    # 运行待签申请：补件后复核旧试算文件还能办什么
    # ------------------------------------------------------------------
    def run_request(self, request_id: int) -> dict[str, Any]:
        request = self._request(request_id)
        if request is None:
            return {"ok": False, "message": f"会签申请 {request_id} 不存在"}
        sheet = self._sheet(request.get("sheet_number", ""))
        if sheet is None:
            return {"ok": False, "message": "会签申请对应的核对单已不存在"}

        credentials = self._supplements_for(sheet["sheet_number"])
        results: list[dict[str, Any]] = []
        total_payable = 0.0
        total_executable = 0.0

        for item in request.get("items", []):
            fund_id = _int(item.get("经费ID"))
            supplement = next((
                row for row in credentials
                if _int(row.get("经费ID")) == fund_id
                and row.get("关联服务类型") == item.get("关联服务类型")
                and _int(row.get("关联服务ID")) == _int(item.get("关联服务ID"))
            ), None)
            fund = store.find("fund_use", fund_id) if fund_id is not None else None
            # 以经费主档的最新签发金额为准，同时保留文件当时的快照。
            signed = max(_money(item.get("已签金额")), _money(fund.get("已签金额")) if fund else 0.0)
            amount = _money(item.get("金额"))
            frozen_payable = _money(item.get("可付款金额"))
            eligible = item.get("会签资格") == ELIGIBLE or supplement is not None
            paid = self._payment_for_fund(fund_id)

            if paid is not None:
                payable = 0.0
                eligibility = PAID
            elif not eligible:
                payable = 0.0
                eligibility = item.get("会签资格", PENDING_SUPPLEMENT)
            else:
                # 资格成立后，这笔钱的应付额度按 金额 与 已签金额 的较小值；未签发时
                # 只显示应付金额、资格标为「待签发」，不能实际付款。
                if signed > 0:
                    payable = min(amount, signed)
                else:
                    payable = amount if supplement is not None else frozen_payable
                eligibility = ELIGIBLE if signed > 0 else WAITING_ISSUE

            executable = payable if request.get("sheet_kind") == "formal" else 0.0
            formal = self._formal_sheet_for(fund_id)
            # 试算文件上的申请不能自己拿钱：钱始终落在正式文件上。
            if request.get("sheet_kind") == "formal":
                continue_on = sheet["sheet_number"]
            else:
                continue_on = formal.get("sheet_number") if formal else None
            total_payable += payable
            total_executable += executable
            results.append({
                "经费ID": fund_id,
                "支出项目": item.get("支出项目"),
                "金额": amount,
                "已签金额": signed,
                "可付款金额": round(payable, 2),
                "本申请可执行付款": round(executable, 2),
                "会签资格": eligibility,
                "原文件保留的佐证": copy.deepcopy(item.get("佐证", [])),
                "补件佐证": copy.deepcopy(supplement.get("评价")) if supplement else None,
                "付款编号": paid.get("payment_number") if paid else None,
                "承接文件": continue_on,
                "继续办理": self._continue_hint(
                    item, signed, formal, paid, request.get("sheet_kind", ""),
                ),
            })

        if total_executable > 0:
            if request.get("付款状态") == WITHHELD:
                request["status"] = "待付款确认（暂扣）"
            else:
                request["status"] = "待付款"
        elif all(row["会签资格"] == PAID for row in results):
            request["status"] = REQUEST_SUPERSEDED
            request["付款状态"] = "无可用额度"
        else:
            request["status"] = "待补件/待签发"
            request["付款状态"] = "暂扣" if request.get("sheet_kind") != "formal" else "待签发"

        summary = {
            "request_number": request["request_number"],
            "sheet_number": sheet["sheet_number"],
            "sheet_kind": request.get("sheet_kind"),
            "signer": request.get("signer"),
            "付款状态": request.get("付款状态"),
            "可付款金额合计": round(total_payable, 2),
            "本申请可执行付款合计": round(total_executable, 2),
            "items": results,
        }
        request["last_run"] = copy.deepcopy(summary)
        return {"ok": True, "message": "已按最新补件复核该申请", **summary}

    def _continue_hint(
        self, item: dict[str, Any], signed: float,
        formal: dict[str, Any] | None, paid: dict[str, Any] | None,
        sheet_kind: str = "",
    ) -> str:
        if paid is not None:
            return f"已由付款 {paid['payment_number']} 承接，不再重复付款"
        if sheet_kind != "formal":
            if formal is not None:
                return f"试算文件暂扣付款确认，需在正式经费出账文件 {formal['sheet_number']} 上继续办理"
            return "试算文件暂扣付款确认，等待正式经费出账文件"
        if signed <= 0:
            return "本文件尚未签发该笔金额，不能付款"
        if item.get("暂缺补件"):
            return "补件已到，可在本正式文件继续办理"
        return "可在本正式文件继续办理"

    # ------------------------------------------------------------------
    # 付款
    # ------------------------------------------------------------------
    def _payment_for_fund(self, fund_id: int | None) -> dict[str, Any] | None:
        if fund_id is None:
            return None
        for payment in self._payments():
            if _int(payment.get("经费ID")) == fund_id and payment.get("status") != "已冲正":
                return payment
        return None

    def _payment_by_bank_ref(self, bank_ref: str, fund_id: int | None = None) -> dict[str, Any] | None:
        for payment in self._payments():
            if not bank_ref or payment.get("bank_ref") != bank_ref:
                continue
            if fund_id is not None and _int(payment.get("经费ID")) != fund_id:
                continue
            if payment.get("status") != "已冲正":
                return payment
        return None

    def pay_request(
        self,
        request_id: int,
        *,
        bank_ref: str,
        amount: float | None = None,
        sheet_number: str | None = None,
    ) -> dict[str, Any]:
        request = self._request(request_id)
        if request is None:
            return {"ok": False, "message": f"会签申请 {request_id} 不存在"}
        if not str(bank_ref or "").strip():
            return {"ok": False, "message": "付款必须提供银行回执号 bank_ref"}

        # 付款只能由正式经费出账文件上的申请办理；试算文件的签署请求
        # 即使补件已到，也只能拿到「暂扣」，钱要在正式申请上继续。
        if request.get("sheet_kind") != "formal":
            return {
                "ok": False,
                "message": "该申请来自试算文件，付款确认暂扣；请从正式经费出账文件办理付款",
                "付款状态": WITHHELD,
            }
        source = self._sheet(request.get("sheet_number", ""))
        if source is None:
            return {"ok": False, "message": "该申请对应的正式经费出账文件不存在"}
        if sheet_number and sheet_number != source.get("sheet_number"):
            return {
                "ok": False,
                "message": "付款文件与申请所在文件不一致，不能跨文件付款",
            }
        if source.get("kind") != "formal":
            return {"ok": False, "message": "付款确认必须来自正式经费出账文件，不能使用试算文件"}

        source_funds = {
            _int(item.get("经费ID")): item for item in source.get("items", [])
        }

        remaining = None if amount is None else _money(amount)
        if remaining is not None and remaining <= 0:
            return {"ok": False, "message": "付款金额必须大于 0"}

        new_payments: list[dict[str, Any]] = []
        duplicates: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        for item in request.get("items", []):
            fund_id = _int(item.get("经费ID"))
            # 银行重送：同一个回执号 + 同一笔经费只到账一次。
            resent = self._payment_by_bank_ref(bank_ref, fund_id)
            if resent is not None:
                resent["重送次数"] = int(resent.get("重送次数", 0)) + 1
                duplicates.append({
                    "经费ID": fund_id,
                    "付款编号": resent.get("payment_number"),
                    "重送次数": resent.get("重送次数"),
                })
                continue

            signed = _money(item.get("已签金额"))
            source_item = source_funds.get(fund_id)
            if source_item is not None:
                signed = max(signed, _money(source_item.get("已签金额")))
            if signed <= 0:
                skipped.append({"经费ID": fund_id, "原因": "尚未签发，不能付款"})
                continue
            already = self._payment_for_fund(fund_id)
            if already is not None:
                skipped.append({
                    "经费ID": fund_id,
                    "原因": f"已由 {already['payment_number']} 付款，单笔经费只有一个可付款额度",
                })
                continue
            payable = min(_money(item.get("金额")), signed, _money(item.get("可付款金额")) or signed)
            if remaining is not None:
                payable = min(payable, remaining)
            if payable <= 0:
                skipped.append({"经费ID": fund_id, "原因": "无可付款额度"})
                continue

            payment = {
                "payment_number": self._now_payment_number(),
                "bank_ref": bank_ref,
                "request_id": request["id"],
                "request_number": request["request_number"],
                "sheet_number": source["sheet_number"],
                "sheet_kind": source["kind"],
                "经费ID": fund_id,
                "金额": round(payable, 2),
                "status": "已到账",
                "paid_at": _now(),
                "重送次数": 0,
            }
            self._payments().append(payment)
            new_payments.append(payment)
            if remaining is not None:
                remaining = round(remaining - payable, 2)

            fund = store.find("fund_use", fund_id) if fund_id is not None else None
            if fund is not None:
                fund["已付款金额"] = round(_money(fund.get("已付款金额")) + payable, 2)
                fund["审批状态"] = "已付款"
                fund["付款回执"] = bank_ref

        total = round(sum(row["金额"] for row in new_payments), 2)
        if new_payments:
            request["付款状态"] = "已付款" if not skipped else "部分付款"
            request["付款回执"] = {
                "bank_ref": bank_ref,
                "金额": total,
                "payment_numbers": [row["payment_number"] for row in new_payments],
                "paid_at": _now(),
            }
            if not skipped:
                request["status"] = REQUEST_PAID
        elif duplicates:
            # 整批都是重送：到账仍是原来那一笔，申请保持原状态。
            request["付款状态"] = request.get("付款状态") or "已付款"
        elif skipped:
            # 只是暂时不具备付款条件（未签发等），不能把申请标成被别的申请承接。
            request["付款状态"] = "暂不可付"
        else:
            request["status"] = REQUEST_SUPERSEDED
            request["付款状态"] = "无可用额度"

        if new_payments:
            message = f"已办理付款 ¥{_money_text(total)}，到账一次"
        elif duplicates and not skipped:
            message = f"银行回执 {bank_ref} 已入账，重送不重复计款"
        elif any("可付款额度" in row.get("原因", "") for row in skipped):
            message = "没有可付款额度，未重复计款"
        else:
            message = "尚不具备付款条件，未办理付款"
        return {
            "ok": bool(new_payments) or bool(duplicates),
            "duplicate": bool(duplicates) and not new_payments,
            "message": message,
            "payments": copy.deepcopy(new_payments),
            "duplicates": duplicates,
            "skipped": skipped,
            "request": self._request_view(request),
        }

    def list_payments(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(row) for row in reversed(self._payments())]

    # ------------------------------------------------------------------
    # 重开文件复核
    # ------------------------------------------------------------------
    def _current_review(self, number: str) -> dict[str, Any]:
        sheet = self._sheet(number)
        if sheet is None:
            return {}
        credentials = self._supplements_for(number)
        items = []
        for item in sheet["items"]:
            fund_id = _int(item.get("经费ID"))
            supplement = next((
                row for row in credentials if _int(row.get("经费ID")) == fund_id), None)
            paid = self._payment_for_fund(fund_id)
            formal = self._formal_sheet_for(fund_id)
            eligible = item["会签资格"] == ELIGIBLE or supplement is not None
            # 承接文件始终指向「这份钱实际能付出去」的正式文件；
            # 试算文件不因为自己签发过就冒充承接文件。
            if paid is not None:
                holder = self._request(paid.get("request_id"))
                continue_on = paid.get("sheet_number") or (
                    holder.get("sheet_number") if holder else None)
            else:
                continue_on = formal["sheet_number"] if formal else None
            items.append({
                "经费ID": fund_id,
                "已签金额": item["已签金额"],
                "可付款金额": item["可付款金额"] if paid is None else 0.0,
                "当前资格": PAID if paid else (ELIGIBLE if eligible else item["会签资格"]),
                "补件凭据": supplement.get("credential_number") if supplement else None,
                "承接文件": continue_on,
            })
        return {"items": items}

    def reopen(self, sheet_numbers: list[str]) -> dict[str, Any]:
        sheets = []
        for number in sheet_numbers:
            sheet = self.get_sheet(number)
            if sheet is not None:
                sheets.append(sheet)
        if not sheets:
            return {"ok": False, "message": "没有找到要重开的核对单"}

        fund_ids: list[int] = []
        for sheet in sheets:
            for item in sheet["items"]:
                fund_id = _int(item.get("经费ID"))
                if fund_id is not None and fund_id not in fund_ids:
                    fund_ids.append(fund_id)

        allocations: list[dict[str, Any]] = []
        for fund_id in fund_ids:
            paid = self._payment_for_fund(fund_id)
            candidates = [
                request for request in self._requests()
                if any(_int(item.get("经费ID")) == fund_id for item in request.get("items", []))
            ]
            if paid is not None:
                holder = next((
                    request for request in candidates
                    if request["id"] == paid.get("request_id")), None)
                allocations.append({
                    "经费ID": fund_id,
                    "金额": self._fund_amount(fund_id),
                    "承接申请": paid.get("request_number"),
                    "承接签署人": holder.get("signer") if holder else None,
                    "承接文件": paid.get("sheet_number"),
                    "状态": PAID,
                    "已付款金额": paid.get("金额"),
                    "付款编号": paid.get("payment_number"),
                })
                continue

            # 尚未付款：正式文件的申请优先承接，其次才是旧试算文件。
            formal_candidates = [r for r in candidates if r.get("sheet_kind") == "formal"]
            chosen = formal_candidates[-1] if formal_candidates else (candidates[-1] if candidates else None)
            others = [r for r in candidates if r is not chosen]
            needs_formal = chosen is not None and chosen.get("sheet_kind") != "formal"
            allocations.append({
                "经费ID": fund_id,
                "金额": self._fund_amount(fund_id),
                "承接申请": chosen.get("request_number") if chosen else None,
                "承接签署人": chosen.get("signer") if chosen else None,
                # 试算文件上的申请不能作为付款承接文件，必须等正式出账文件。
                "承接文件": None if needs_formal else (chosen.get("sheet_number") if chosen else None),
                "状态": "待正式经费出账文件" if needs_formal
                else (chosen.get("status") if chosen else "无申请"),
                "已付款金额": 0.0,
                "付款编号": None,
                "其他申请": [r.get("request_number") for r in others],
            })

        signers: dict[str, dict[str, Any]] = {}
        for request in self._requests():
            if request.get("sheet_number") not in sheet_numbers:
                continue
            name = str(request.get("signer") or "会签人")
            entry = signers.setdefault(name, {"签署人": name, "继续业务": []})
            for item in request.get("items", []):
                fund_id = _int(item.get("经费ID"))
                allocation = next((row for row in allocations if row["经费ID"] == fund_id), None)
                if allocation is None:
                    continue
                if allocation.get("承接申请") != request.get("request_number"):
                    if not any(row["经费ID"] == fund_id for row in entry["继续业务"]):
                        entry["继续业务"].append({
                            "经费ID": fund_id,
                            "支出项目": item.get("支出项目"),
                            "金额": item.get("金额"),
                            "处理": f"由 {allocation.get('承接申请')} 承接，本申请不再重复办理",
                        })
                    continue
                if allocation.get("状态") == PAID:
                    handling = "已付款"
                elif allocation.get("承接文件"):
                    handling = f"待从 {allocation['承接文件']} 办理付款"
                else:
                    # 试算文件上的申请不能自己付款，必须先有正式经费出账文件。
                    handling = "等待正式经费出账文件后再办理付款"
                entry["继续业务"].append({
                    "经费ID": fund_id,
                    "支出项目": item.get("支出项目"),
                    "金额": item.get("金额"),
                    "可付款金额": allocation.get("已付款金额") or item.get("可付款金额"),
                    "处理": handling,
                })

        resent = [
            {
                "付款编号": row["payment_number"],
                "银行回执": row.get("bank_ref"),
                "重送次数": row.get("重送次数", 0),
                "计款金额": row.get("金额") if row.get("重送次数", 0) == 0 else 0,
            }
            for row in self._payments() if int(row.get("重送次数", 0) or 0) > 0
        ]

        return {
            "ok": True,
            "sheets": sheets,
            "allocations": allocations,
            "signers": list(signers.values()),
            "重复到账": resent,
            "message": "已重开核对单并按可付款额度复核承接关系",
        }

    def _fund_amount(self, fund_id: int) -> float:
        fund = store.find("fund_use", fund_id)
        return _money(fund.get("金额")) if fund else 0.0


fund_review_service = FundReviewService()
