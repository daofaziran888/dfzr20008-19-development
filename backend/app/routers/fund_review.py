"""经费核对单复核接口：导出、补件、会签、付款和重开复核。

路由层只做参数整理，复核快照、资格判定和付款去重都在
app/services/fund_review.py 里完成。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.services.fund_review import fund_review_service

router = APIRouter(prefix="/api/business/fund-review", tags=["经费核对单"])


class SheetPayload(BaseModel):
    fund_ids: list[int] = Field(default_factory=list)
    kind: str = "trial"
    signer: str = ""
    round: int | None = None
    batch: str = ""
    remark: str = ""


class SupplementPayload(BaseModel):
    eval_id: int | None = None
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class CounterSignPayload(BaseModel):
    signer: str = ""
    fund_ids: list[int] | None = None
    withhold_payment: bool = True
    remark: str | None = None


class PayPayload(BaseModel):
    bank_ref: str
    amount: float | None = None
    sheet_number: str | None = None
    remark: str | None = None


class ReopenPayload(BaseModel):
    sheet_numbers: list[str] = Field(default_factory=list)


@router.post("/sheets")
def create_sheet(payload: SheetPayload) -> dict[str, Any]:
    """按本轮所选经费生成复核快照（缺省为试算文件）。"""
    return fund_review_service.create_sheet(
        payload.fund_ids,
        kind=payload.kind,
        signer=payload.signer,
        round_no=payload.round,
        batch=payload.batch,
        remark=payload.remark or "",
    )


@router.get("/sheets")
def list_sheets() -> dict[str, Any]:
    return {"items": fund_review_service.list_sheets()}


@router.get("/sheets/{sheet_number}")
def get_sheet(sheet_number: str) -> dict[str, Any]:
    """凭原编号重取历史文件；返回的内容保持建单时的金额与佐证。"""
    sheet = fund_review_service.get_sheet(sheet_number)
    if sheet is None:
        return {"ok": False, "message": f"核对单 {sheet_number} 不存在"}
    return {"ok": True, "sheet": sheet}


@router.get("/sheets/{sheet_number}/export")
def export_sheet(sheet_number: str, format: str = Query(default="csv")) -> Any:
    """导出复核文件：只包含本单所选经费及其严格匹配的服务评价。"""
    ok, content, filename = fund_review_service.export_sheet_csv(sheet_number)
    if not ok:
        return {"ok": False, "message": filename}
    return StreamingResponse(
        iter([content]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/sheets/{sheet_number}/supplements")
def add_supplement(sheet_number: str, payload: SupplementPayload) -> dict[str, Any]:
    """服务评价补件：凭据交给对应轮次，并指出下一步该办什么。"""
    return fund_review_service.add_supplement(
        sheet_number, eval_id=payload.eval_id, values=payload.values)


@router.post("/sheets/{sheet_number}/countersign")
def submit_countersign(sheet_number: str, payload: CounterSignPayload) -> dict[str, Any]:
    """从核对单提交会签申请；试算文件的付款确认默认暂扣。"""
    return fund_review_service.submit_countersign(
        sheet_number,
        signer=payload.signer,
        fund_ids=payload.fund_ids,
        withhold_payment=payload.withhold_payment,
    )


@router.get("/requests")
def list_requests() -> dict[str, Any]:
    return {"items": fund_review_service.list_requests()}


@router.get("/requests/{request_id}")
def get_request(request_id: int) -> dict[str, Any]:
    request = fund_review_service.get_request(request_id)
    if request is None:
        return {"ok": False, "message": f"会签申请 {request_id} 不存在"}
    return {"ok": True, "request": request}


@router.post("/requests/{request_id}/run")
def run_request(request_id: int) -> dict[str, Any]:
    """补件到达后运行旧试算文件上的待签申请。"""
    return fund_review_service.run_request(request_id)


@router.post("/requests/{request_id}/pay")
def pay_request(request_id: int, payload: PayPayload) -> dict[str, Any]:
    """按正式经费出账文件办理付款；同一笔经费只付一次，银行重送只计一笔。"""
    return fund_review_service.pay_request(
        request_id,
        bank_ref=payload.bank_ref,
        amount=payload.amount,
        sheet_number=payload.sheet_number,
    )


@router.get("/payments")
def list_payments() -> dict[str, Any]:
    return {"items": fund_review_service.list_payments()}


@router.post("/reopen")
def reopen_sheets(payload: ReopenPayload) -> dict[str, Any]:
    """重开两份文件，复核 30 元由哪个申请承接、各位签署人该继续哪笔业务。"""
    return fund_review_service.reopen(payload.sheet_numbers)
