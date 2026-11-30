"""经费使用模块下的复核入口别名。

通用经费表原来只有「导出清单」；这里补上「导出复核单」这一入口：
会计按本轮勾选的经费生成/重取经费核对单，交给会签人继续办理。

保留别名是为了让会计在经费使用模块内直接操作，不必记内部路由；
真正的快照与资格判定仍然由 app/services/fund_review.py 负责。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse

from app.services.fund_review import fund_review_service

router = APIRouter(prefix="/api", tags=["经费核对单"])


def _parse_ids(raw: list[str] | None) -> list[int]:
    ids: list[int] = []
    for chunk in raw or []:
        for piece in str(chunk).replace("，", ",").split(","):
            piece = piece.strip()
            if not piece:
                continue
            try:
                value = int(piece)
            except ValueError:
                continue
            if value not in ids:
                ids.append(value)
    return ids


def _sheet_response(sheet_number: str) -> Any:
    ok, content, filename = fund_review_service.export_sheet_csv(sheet_number)
    if not ok:
        return {"ok": False, "message": filename}
    return StreamingResponse(
        iter([content]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            # 回传核对单编号，历史文件可以凭它原样重取。
            "X-Review-Sheet": sheet_number,
        },
    )


@router.get("/fund_use/export-review")
def export_review(
    ids: list[str] | None = Query(default=None, description="本轮所选经费 ID，可重复或逗号分隔"),
    fund_ids: list[str] | None = Query(default=None, description="兼容写法，等同 ids"),
    selected: list[str] | None = Query(default=None, description="兼容写法，等同 ids"),
    kind: str = Query(default="trial", description="trial 试算 / formal 正式出账"),
    signer: str = Query(default="", description="会签人"),
    sheet_number: str | None = Query(default=None, description="凭原编号重取历史文件"),
    number: str | None = Query(default=None, description="兼容写法，等同 sheet_number"),
) -> Any:
    """导出经费核对单，或凭原编号重取已经用于会签的历史文件。"""
    existing = sheet_number or number
    if existing:
        return _sheet_response(existing)

    chosen = _parse_ids(ids) or _parse_ids(fund_ids) or _parse_ids(selected)
    result = fund_review_service.create_sheet(chosen, kind=kind, signer=signer)
    if not result.get("ok"):
        return result
    return _sheet_response(result["sheet"]["sheet_number"])


@router.post("/fund_use/export-review")
def export_review_post(payload: dict[str, Any]) -> Any:
    """POST 版本：{"fund_ids": [6, 7], "kind": "trial", "signer": "..."}。"""
    existing = payload.get("sheet_number") or payload.get("number")
    if existing:
        return _sheet_response(str(existing))
    chosen: list[int] = []
    for key in ("fund_ids", "ids", "selected"):
        raw = payload.get(key)
        if isinstance(raw, str):
            raw = [raw]
        if raw:
            chosen = _parse_ids([str(item) for item in raw])
            break
    result = fund_review_service.create_sheet(
        chosen, kind=str(payload.get("kind") or "trial"), signer=str(payload.get("signer") or ""))
    if not result.get("ok"):
        return result
    return _sheet_response(result["sheet"]["sheet_number"])


@router.get("/fund_use/review/{sheet_number}")
def get_review_sheet(sheet_number: str) -> dict[str, Any]:
    """凭原编号读取核对单快照（含补件记录与当前复核结果）。"""
    sheet = fund_review_service.get_sheet(sheet_number)
    if sheet is None:
        return {"ok": False, "message": f"核对单 {sheet_number} 不存在"}
    return {"ok": True, "sheet": sheet}


@router.post("/service_eval/{entry_id}/supplement")
def supplement_service_eval(entry_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """服务评价的补件入口：把这份评价凭据交给指定核对单的对应轮次。"""
    sheet_number = str(payload.get("sheet_number") or payload.get("number") or "")
    if not sheet_number:
        return {"ok": False, "message": "补件必须指定要交到哪份核对单 sheet_number"}
    return fund_review_service.add_supplement(sheet_number, eval_id=entry_id)
