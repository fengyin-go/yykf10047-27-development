"""交接补录专用路由：凭证登记、补录申请、清单同步、实际接收回执、调位与空态说明。

路径统一在 /api/handover 下；通用资源路由（/api/{module}）仍负责凭证的
列表 / 导出 / 登记 / 动作契约。本路由在 ROUTERS 中先于 resource 注册，
确保 /api/handover/<字面量> 不会被 /api/{module}/{entry_id} 抢占。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Request

from app.services.handover import handover_service

router = APIRouter(prefix="/api/handover", tags=["交接补录"])


def _idem_header(request: Request) -> str | None:
    return request.headers.get("idempotency-key") or request.headers.get("x-idempotency-key")


@router.get("/overview")
def overview() -> dict[str, Any]:
    """交接台总览：统计、位置占用板、各标本当班可办理性与全部台账。"""
    return handover_service.overview()


@router.get("/vouchers")
def list_vouchers(keyword: str | None = None, status: str | None = None) -> dict[str, Any]:
    return handover_service.list_vouchers(keyword=keyword, status=status)


@router.post("/vouchers")
def create_voucher(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """登记交接补录凭证：先登记待补位置的标本，留存原标本号与来源样本。"""
    return handover_service.create_voucher(body)


@router.get("/requests")
def list_requests(specimen: str | None = None, status: str | None = None) -> dict[str, Any]:
    return handover_service.list_requests(specimen=specimen, status=status)


@router.post("/requests")
def submit_request(request: Request, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """提交一份补录申请（位置分配 + 并发互斥 + 幂等重试）。

    幂等键可取请求体 ``幂等键/idempotency_key/request_id`` 或
    ``Idempotency-Key`` 请求头；丢失回包后原样重试会读取第一次处理结果。
    """
    return handover_service.submit_request(body, idempotency_key=_idem_header(request))


@router.post("/requests/{request_ref}/continue")
def continue_request(request_ref: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """失败项从原单继续办理（申请编号与原单据保持不变）。"""
    return handover_service.continue_request(request_ref, body)


@router.get("/list")
def handover_list(
    specimen: str | None = None,
    sample: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """样本交接清单（补录结果同步而成）；无事项时返回 empty_reason 据原单说明。"""
    return handover_service.handover_list(specimen=specimen, sample=sample, status=status)


@router.post("/list/{item_ref}/receive")
def receive_item(
    item_ref: str,
    body: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """交接员按实际接收位置办理接收，生成不可变交接回执。"""
    return handover_service.receive_item(item_ref, body)


@router.get("/receipts")
def list_receipts(specimen: str | None = None) -> dict[str, Any]:
    """交接回执历史：每条都固定记录当时实际接收地。"""
    return handover_service.list_receipts(specimen=specimen)


@router.get("/adjustments")
def list_adjustments(specimen: str | None = None) -> dict[str, Any]:
    return handover_service.list_adjustments(specimen=specimen)


@router.post("/specimens/{specimen_code}/relocate")
def relocate(specimen_code: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """交接后再调位置：更新当前占用，旧回执中的实际接收地保持不变。"""
    return handover_service.relocate(specimen_code, body)


@router.get("/by-sample/{sample_code}")
def handover_by_sample(sample_code: str) -> dict[str, Any]:
    """样本页面查看交接：按样本号聚合，无有效位置时返回空态原因。"""
    return handover_service.handover_by_sample(sample_code)


@router.get("/specimens/{specimen_code}/history")
def specimen_history(specimen_code: str) -> dict[str, Any]:
    """标本维度的交接历史（回执 + 调位记录 + 补录申请）。"""
    return handover_service.specimen_history(specimen_code)


@router.post("/scenario/load")
def load_scenario() -> dict[str, Any]:
    """幂等载入 S14/S15 交叠场景的初始状态（供演示与验收）。"""
    return handover_service.load_scenario()


# ---- 命名别名：兼容不同验收脚本的路径习惯 -------------------------------

@router.get("/summary")
def summary() -> dict[str, Any]:
    """总览别名。"""
    return handover_service.overview()


@router.post("/supplement")
def supplement_alias(request: Request, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """补录申请提交别名（等价于 POST /requests）。"""
    return handover_service.submit_request(body, idempotency_key=_idem_header(request))


@router.post("/receive")
def receive_alias(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """按清单 id 或标本编号办理接收的别名（等价于 /list/{id}/receive）。"""
    item_ref = body.get("item_id") or body.get("清单id") or body.get("清单编号")
    if item_ref is not None:
        return handover_service.receive_item(item_ref, body)
    code = body.get("标本编号") or body.get("原标本号") or body.get("specimen_code")
    if code is not None:
        return handover_service.receive_specimen(str(code), body)
    return {"ok": False, "message": "接收请求须提供清单 id 或标本编号。", "entry": None}


@router.post("/continue")
def continue_alias(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """失败项继续办理别名：可传申请 id / 编号，或标本编号继续其最近失败项。"""
    ref = body.get("request_id") or body.get("申请id") or body.get("申请编号")
    if ref is not None:
        return handover_service.continue_request(ref, body)
    code = body.get("标本编号") or body.get("原标本号")
    if code is not None:
        return handover_service.continue_specimen_failed(str(code), body)
    return {"ok": False, "message": "继续办理须提供补录申请 id 或标本编号。", "entry": None}
