"""经费核对单（导出复核 → 补件 → 会签 → 付款）流程测试。"""
from __future__ import annotations

import pytest

BASE = "/api/business/fund-review"
TRIAL_FUNDS = [6, 7]          # 70 元已签 + 30 元待补件
SIGNED_FUND = 6
PENDING_FUND = 7
SERVICE_TYPE = "house_clean"
SERVICE_ID = 5                # 同编号的助餐配送(5) 是诱饵


@pytest.fixture
def flow(client, seed_store):
    return FundReviewFlow(client)


class FundReviewFlow:
    def __init__(self, client):
        self.client = client

    def trial(self, signer="会签人-甲", funds=None):
        resp = self.client.post(f"{BASE}/sheets", json={
            "fund_ids": funds or TRIAL_FUNDS, "kind": "trial", "signer": signer,
        })
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["ok"] is True
        return payload["sheet"]

    def formal(self, funds=None, signer="夜班-乙"):
        resp = self.client.post(f"{BASE}/sheets", json={
            "fund_ids": funds or [PENDING_FUND], "kind": "formal", "signer": signer,
        })
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["ok"] is True
        return payload["sheet"]

    def supplement(self, number, service_id=SERVICE_ID, service_type=SERVICE_TYPE, score="4"):
        return self.client.post(f"{BASE}/sheets/{number}/supplements", json={
            "values": {
                "关联服务类型": service_type,
                "关联服务ID": service_id,
                "评价对象": "补件对象",
                "评分": score,
                "反馈建议": "补交评价",
            },
        }).json()

    def countersign(self, number, signer="会签人-甲", withhold=True):
        return self.client.post(f"{BASE}/sheets/{number}/countersign", json={
            "signer": signer, "withhold_payment": withhold,
        }).json()

    def run(self, request_id):
        return self.client.post(f"{BASE}/requests/{request_id}/run").json()

    def pay(self, request_id, bank_ref, sheet_number=None):
        body = {"bank_ref": bank_ref}
        if sheet_number:
            body["sheet_number"] = sheet_number
        return self.client.post(f"{BASE}/requests/{request_id}/pay", json=body).json()

    def reopen(self, numbers):
        return self.client.post(f"{BASE}/reopen", json={"sheet_numbers": numbers}).json()


class TestSheetExport:
    def test_sheet_only_contains_selected_funds(self, flow):
        sheet = flow.trial()
        ids = {item["经费ID"] for item in sheet["items"]}
        assert ids == set(TRIAL_FUNDS)

    def test_other_service_same_number_not_exported(self, flow):
        """70 元关联居家清洁(2)，不得把同编号的助餐配送(2)评价带进文件。"""
        sheet = flow.trial()
        item = next(i for i in sheet["items"] if i["经费ID"] == SIGNED_FUND)
        assert item["关联服务类型"] == SERVICE_TYPE
        assert item["关联服务ID"] == 2
        assert all(ev["关联服务类型"] == SERVICE_TYPE for ev in item["佐证"])
        assert all(ev["关联服务ID"] == 2 for ev in item["佐证"])

    def test_pending_fund_has_no_borrowed_evidence(self, flow):
        sheet = flow.trial()
        item = next(i for i in sheet["items"] if i["经费ID"] == PENDING_FUND)
        assert item["会签资格"] == "待补件"
        assert item["佐证"] == []
        assert item["可付款金额"] == 0.0

    def test_export_csv_contains_only_this_sheet(self, flow):
        sheet = flow.trial()
        resp = flow.client.get(f"{BASE}/sheets/{sheet['sheet_number']}/export")
        assert resp.status_code == 200
        assert "text/csv" in resp.headers["content-type"]
        lines = [line for line in resp.text.splitlines() if line.strip()]
        assert len(lines) == 1 + len(TRIAL_FUNDS)
        assert "FUND-0006" in resp.text and "FUND-0007" in resp.text
        assert "FUND-0001" not in resp.text

    def test_amount_eval_eligibility_same_snapshot(self, flow):
        sheet = flow.trial()
        item = next(i for i in sheet["items"] if i["经费ID"] == PENDING_FUND)
        # 建单时 30 元没评价、没资格、可付款金额为 0，三者来自同一次复核。
        assert item["金额"] == 30.0
        assert item["评价"] is None
        assert item["会签资格"] == "待补件"
        assert item["可付款金额"] == 0.0


class TestSupplement:
    def test_supplement_binds_to_round_and_sheet(self, flow):
        sheet = flow.trial()
        result = flow.supplement(sheet["sheet_number"])
        assert result["ok"] is True
        assert result["credential"]["sheet_number"] == sheet["sheet_number"]
        assert result["credential"]["round"] == sheet["round"]
        assert result["credential"]["关联服务ID"] == SERVICE_ID

    def test_wrong_service_same_number_rejected(self, flow):
        sheet = flow.trial()
        # service_eval#6 是助餐配送(5)，编号同为 5，但不是这笔经费关联的服务。
        result = flow.client.post(
            f"{BASE}/sheets/{sheet['sheet_number']}/supplements", json={"eval_id": 6},
        ).json()
        assert result["ok"] is False

    def test_supplement_does_not_mutate_history(self, flow):
        sheet = flow.trial()
        number = sheet["sheet_number"]
        flow.supplement(number)
        again = flow.client.get(f"{BASE}/sheets/{number}").json()["sheet"]
        original = next(i for i in again["items"] if i["经费ID"] == PENDING_FUND)
        assert original["金额"] == 30.0
        assert original["评价"] is None
        assert original["佐证"] == []
        assert original["会签资格"] == "待补件"
        # 补件只出现在补件记录与当前复核里。
        assert again["补件说明"][0]["补件佐证"]["关联服务ID"] == SERVICE_ID
        current = next(i for i in again["当前复核结果"]["items"] if i["经费ID"] == PENDING_FUND)
        assert current["当前资格"] == "可会签"


class TestCountersignAndRun:
    def test_trial_request_withholds_payment(self, flow):
        sheet = flow.trial()
        result = flow.countersign(sheet["sheet_number"], signer="会签人-甲")
        assert result["ok"] is True
        assert result["request"]["付款状态"] == "暂扣"
        # 同一份文件重复提交返回同一个申请，不重复开单。
        again = flow.countersign(sheet["sheet_number"], signer="会签人-甲")
        assert again["request"]["request_number"] == result["request"]["request_number"]

    def test_run_old_trial_request_after_supplement(self, flow):
        sheet = flow.trial()
        number = sheet["sheet_number"]
        request = flow.countersign(number, signer="会签人-甲")["request"]
        flow.supplement(number)
        formal = flow.formal()

        run = flow.run(request["id"])
        assert run["ok"] is True
        assert run["本申请可执行付款合计"] == 0.0
        thirty = next(i for i in run["items"] if i["经费ID"] == PENDING_FUND)
        assert thirty["可付款金额"] == 30.0
        assert thirty["补件佐证"]["关联服务ID"] == SERVICE_ID
        assert thirty["原文件保留的佐证"] == []
        assert thirty["承接文件"] == formal["sheet_number"]
        assert "正式经费出账文件" in thirty["继续办理"]

        seventy = next(i for i in run["items"] if i["经费ID"] == SIGNED_FUND)
        assert seventy["可付款金额"] == 70.0
        assert seventy["会签资格"] == "可会签"

    def test_trial_request_cannot_pay_even_with_formal_file(self, flow):
        sheet = flow.trial()
        request = flow.countersign(sheet["sheet_number"])["request"]
        flow.supplement(sheet["sheet_number"])
        formal = flow.formal()
        result = flow.pay(request["id"], "BANK-1", sheet_number=formal["sheet_number"])
        assert result["ok"] is False
        assert result["付款状态"] == "暂扣"


class TestPayment:
    def test_formal_request_pays_and_is_idempotent(self, flow):
        trial = flow.trial()
        flow.supplement(trial["sheet_number"])
        formal = flow.formal()
        request = flow.countersign(
            formal["sheet_number"], signer="夜班-乙", withhold=False)["request"]
        assert request["付款状态"] == "待付款"

        first = flow.pay(request["id"], "BANK-X", formal["sheet_number"])
        assert first["ok"] is True
        assert sum(p["金额"] for p in first["payments"]) == 30.0

        resent = flow.pay(request["id"], "BANK-X", formal["sheet_number"])
        assert resent["duplicate"] is True
        assert resent["payments"] == []
        assert resent["duplicates"][0]["重送次数"] == 1

        # 换一个回执号再送，也只有一个可付款额度。
        again = flow.pay(request["id"], "BANK-Y", formal["sheet_number"])
        assert again["ok"] is False
        assert again["payments"] == []

        payments = flow.client.get(f"{BASE}/payments").json()["items"]
        assert len(payments) == 1
        assert payments[0]["金额"] == 30.0

    def test_two_requests_only_one_gets_the_30(self, flow):
        trial = flow.trial()
        flow.supplement(trial["sheet_number"])
        trial_request = flow.countersign(trial["sheet_number"], signer="会签人-甲")["request"]

        formal_a = flow.formal(signer="夜班-乙")
        formal_b = flow.formal(signer="夜班-丙")
        req_a = flow.countersign(
            formal_a["sheet_number"], signer="夜班-乙", withhold=False)["request"]
        req_b = flow.countersign(
            formal_b["sheet_number"], signer="夜班-丙", withhold=False)["request"]

        assert flow.pay(req_a["id"], "BANK-A", formal_a["sheet_number"])["ok"] is True
        second = flow.pay(req_b["id"], "BANK-B", formal_b["sheet_number"])
        assert second["ok"] is False
        assert second["payments"] == []

        # 旧试算申请依然不能付款，并且能看出 30 元已被承接。
        run = flow.run(trial_request["id"])
        thirty = next(i for i in run["items"] if i["经费ID"] == PENDING_FUND)
        assert thirty["会签资格"] == "已付讫"
        assert thirty["可付款金额"] == 0.0

    def test_reopen_reports_allocation_and_signers(self, flow):
        trial = flow.trial()
        flow.supplement(trial["sheet_number"])
        flow.countersign(trial["sheet_number"], signer="会签人-甲")
        formal = flow.formal(signer="夜班-乙")
        req = flow.countersign(
            formal["sheet_number"], signer="夜班-乙", withhold=False)["request"]
        flow.pay(req["id"], "BANK-X", formal["sheet_number"])
        flow.pay(req["id"], "BANK-X", formal["sheet_number"])   # 银行重送

        reopened = flow.reopen([trial["sheet_number"], formal["sheet_number"]])
        assert reopened["ok"] is True
        alloc = {row["经费ID"]: row for row in reopened["allocations"]}
        assert alloc[PENDING_FUND]["承接签署人"] == "夜班-乙"
        assert alloc[PENDING_FUND]["已付款金额"] == 30.0
        assert alloc[SIGNED_FUND]["承接签署人"] == "会签人-甲"

        signer_map = {row["签署人"]: row for row in reopened["signers"]}
        assert signer_map["夜班-乙"]["继续业务"][0]["处理"] == "已付款"
        assert any("30" in (row.get("处理") or "") or row["经费ID"] == PENDING_FUND
                   for row in signer_map["会签人-甲"]["继续业务"])

        resent = reopened["重复到账"]
        assert len(resent) == 1
        assert resent[0]["计款金额"] == 0
        payments = flow.client.get(f"{BASE}/payments").json()["items"]
        assert len(payments) == 1


class TestFundUseReviewEntry:
    """经费使用模块内的复核入口别名校验。"""

    def test_export_review_from_fund_use(self, client, seed_store):
        resp = client.get(
            "/api/fund_use/export-review?ids=6,7&signer=会计-周&kind=trial")
        assert resp.status_code == 200
        assert "text/csv" in resp.headers["content-type"]
        number = resp.headers["x-review-sheet"]
        assert number.startswith("RECON-")

        # 只含本轮所选经费，70 和 30 都在，其他经费和同编号评价都不在。
        assert "FUND-0006" in resp.text and "FUND-0007" in resp.text
        assert "FUND-0001" not in resp.text
        assert "助餐配送(5)" not in resp.text
        assert "SERV-0006" not in resp.text

        again = client.get(f"/api/fund_use/export-review?sheet_number={number}")
        assert again.status_code == 200
        assert again.text == resp.text

    def test_export_review_rejects_unknown_fund(self, client, seed_store):
        resp = client.get("/api/fund_use/export-review?ids=99999")
        assert resp.status_code == 200
        assert resp.json()["ok"] is False

    def test_review_get_by_number_keeps_snapshot(self, client, seed_store):
        resp = client.get("/api/fund_use/export-review?ids=7")
        number = resp.headers["x-review-sheet"]
        before = client.get(f"/api/fund_use/review/{number}").json()["sheet"]

        # 补件不改历史文件的金额和当时佐证。
        client.post(f"/api/business/fund-review/sheets/{number}/supplements", json={
            "values": {"关联服务类型": "house_clean", "关联服务ID": 5, "评分": "5"},
        })
        after = client.get(f"/api/fund_use/review/{number}").json()["sheet"]
        assert before["items"] == after["items"]

    def test_service_eval_supplement_alias(self, client, seed_store):
        resp = client.get("/api/fund_use/export-review?ids=7")
        number = resp.headers["x-review-sheet"]
        # 评价 6 是助餐配送(5)，与经费关联的居家清洁(5) 同编号但不是同一服务。
        rejected = client.post(
            f"/api/service_eval/6/supplement", json={"sheet_number": number}).json()
        assert rejected["ok"] is False
        accepted = client.post(
            f"/api/service_eval/1/supplement", json={"sheet_number": number}).json()
        assert accepted["ok"] is False  # 居家清洁(1) 也不是本单服务

    def test_legacy_fund_use_list_still_works(self, client, seed_store):
        assert client.get("/api/fund_use/1").json()["登记编号"] == "FUND-0001"
        assert client.get("/api/fund_use?size=2").json()["total"] == 7


class TestFormalSigning:
    def test_formal_sheet_without_supplement_does_not_sign(self, flow):
        formal = flow.formal()
        item = formal["items"][0]
        assert item["会签资格"] == "待补件"
        assert item["已签金额"] == 0.0
        assert item["可付款金额"] == 0.0

        request = flow.countersign(
            formal["sheet_number"], signer="夜班-乙", withhold=False)["request"]
        result = flow.pay(request["id"], "BANK-Z", formal["sheet_number"])
        assert result["ok"] is False
        assert result["payments"] == []
        assert result["request"]["付款状态"] == "暂不可付"
        assert result["request"]["status"] != "已由其他申请承接"

    def test_formal_after_supplement_signs_and_pays(self, flow):
        trial = flow.trial()
        flow.supplement(trial["sheet_number"])
        formal = flow.formal()
        item = formal["items"][0]
        assert item["已签金额"] == 30.0
        assert item["可付款金额"] == 30.0
        assert item["会签资格"] == "可会签"

        request = flow.countersign(
            formal["sheet_number"], signer="夜班-乙", withhold=False)["request"]
        result = flow.pay(request["id"], "BANK-Z", formal["sheet_number"])
        assert result["ok"] is True
        assert result["payments"][0]["金额"] == 30.0
