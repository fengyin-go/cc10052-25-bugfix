"""统一资源接口：查询、导出、登记、动作、更正与凭证查询按模块 key 分派到领域服务。"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.schemas import ActionPayload, ActionResult, EntryPayload, PageResult
from app.services import service_for

router = APIRouter(prefix="/api", tags=["业务资源"])


def require_service(module: str):
    service = service_for(module)
    if service is None:
        raise HTTPException(status_code=404, detail=f"未知业务模块：{module}")
    return service


@router.get("/{module}", response_model=PageResult[dict])
def list_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> PageResult[dict]:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, total = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=page, size=size)
    return PageResult(items=items, total=total, page=page, size=size)


@router.get("/{module}/export")
def export_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> StreamingResponse:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, _ = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=1, size=1_000_000)
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["id", *service.LIST_FIELDS, "status"])
    for item in items:
        values = [item.get("id"), *(item.get(field, "") for field in service.LIST_FIELDS),
                  item.get("status", "")]
        writer.writerow([
            "'" + str(value) if str(value or "").startswith(("=", "+", "-", "@")) else value
            for value in values
        ])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{module}.csv"'},
    )


@router.get("/{module}/{entry_id}", response_model=dict)
def get_entry(module: str, entry_id: int) -> dict[str, Any]:
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return entry


@router.post("/{module}", response_model=ActionResult)
def create_entry(module: str, payload: EntryPayload) -> ActionResult:
    service = require_service(module)
    values = dict(payload.values or {})
    # 兼容直接平铺字段（未包 values）的登记请求
    for key, value in (payload.model_extra or {}).items():
        values.setdefault(key, value)
    result = service.handle_create(values, payload.remark)
    return ActionResult(**result)


async def _read_values(request: Request) -> dict[str, Any]:
    """同时兼容 {"values": {...}} 包裹体与裸字段字典的更正请求。"""
    try:
        body = await request.json()
    except Exception:
        return {}
    if not isinstance(body, dict):
        return {}
    values = body.get("values")
    if isinstance(values, dict):
        return values
    # 裸字段提交：去掉协议保留字段后整体作为 values
    return {k: v for k, v in body.items() if k not in {"remark"}}


@router.post("/{module}/validate")
def validate_values(module: str, payload: EntryPayload) -> dict[str, Any]:
    """录入实时校验：返回字段级错误与解析结果（不落库）。"""
    service = require_service(module)
    fn = getattr(service, "validate_values", None)
    values = dict(payload.values or {})
    for key, value in (payload.model_extra or {}).items():
        values.setdefault(key, value)
    if fn is None:
        return {"ok": True, "field_errors": {}, "errors": {}}
    return fn(values)


@router.patch("/{module}/{entry_id}", response_model=ActionResult)
@router.put("/{module}/{entry_id}", response_model=ActionResult)
async def update_entry(module: str, entry_id: int, request: Request) -> ActionResult:
    service = require_service(module)
    values = await _read_values(request)
    entry, _missing = service.update_entry(entry_id, values)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return ActionResult(ok=True, message="更正内容已保存，等待重新检验/确认", entry=entry)


@router.post("/{module}/{entry_id}/correct", response_model=ActionResult)
@router.post("/{module}/{entry_id}/revise", response_model=ActionResult)
@router.post("/{module}/{entry_id}/update", response_model=ActionResult)
async def correct_entry(module: str, entry_id: int, request: Request) -> ActionResult:
    """更正别名：保存修订值（不自动执行），随后可点重试检验。"""
    service = require_service(module)
    values = await _read_values(request)
    entry, _missing = service.update_entry(entry_id, values)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return ActionResult(ok=True, message="更正内容已保存，可使用修订后的记录重试检验", entry=entry)


@router.get("/{module}/{entry_id}/voucher")
@router.get("/{module}/{entry_id}/receipt")
@router.get("/{module}/{entry_id}/source")
@router.get("/{module}/{entry_id}/source-test")
@router.get("/{module}/{entry_id}/adopted-test")
def get_voucher(module: str, entry_id: int) -> dict[str, Any]:
    service = require_service(module)
    detail_fn = getattr(service, "voucher_detail", None)
    if detail_fn is None:
        raise HTTPException(status_code=400, detail=f"{module} 不支持受理凭证查询")
    detail = detail_fn(entry_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="受理凭证或来源记录不存在")
    return detail


@router.post("/{module}/claim-associated", response_model=ActionResult)
@router.post("/{module}/claim", response_model=ActionResult)
def claim_associated(module: str) -> ActionResult:
    """归因分析入口：统一领取关联批次，领取时按来源检验现状复核入账。"""
    service = require_service(module)
    claim_fn = getattr(service, "claim_associated", None)
    if claim_fn is None:
        raise HTTPException(status_code=400, detail=f"{module} 不支持批量领取")
    result = claim_fn()
    return ActionResult(
        ok=bool(result.get("ok", True)),
        message=str(result.get("message", "领取完成")),
        data={k: v for k, v in result.items() if k != "message"},
    )


@router.post("/{module}/{entry_id}/actions", response_model=ActionResult)
def run_action(module: str, entry_id: int, payload: ActionPayload) -> ActionResult:
    service = require_service(module)
    result = service.handle_action(entry_id, payload)
    return ActionResult(**result)
