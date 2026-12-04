"""标本制作领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

保存位置缺失的标本通过「交接补录」流程处理：登记补录凭证、提交位置申请、
同步样本交接清单并由交接员实际接收。跨模块的并发分配与回执逻辑在
``app.services.handover`` 中，本服务只把标本行上的富动作委派过去。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


def resolve_handover_action(action: str) -> str | None:
    """把各种中文 / 英文动作名归一到交接补录操作，未命中返回 None。"""
    text = (action or "").strip()
    if not text:
        return None
    low = text.lower()
    # 英文别名优先判定
    if low in ("register_voucher", "create_voucher", "handover_register", "补录登记", "登记补录凭证", "新增补录凭证"):
        return "登记补录凭证"
    if low in ("submit_supplement", "supplement", "submit_handover", "补录", "提交补录", "补录申请", "提交补录申请"):
        return "提交补录"
    if low in ("receive", "handover_receive", "accept", "receive_handover",
               "办理交接", "实际接收", "交接接收", "接收交接", "确认接收", "交接确认"):
        return "办理交接"
    if low in ("continue", "retry", "continue_supplement", "继续办理", "继续补录", "重试补录", "失败继续", "从原单继续"):
        return "继续办理"
    if low in ("relocate", "move_location", "adjust_location", "调整位置", "调位置", "交接后调位", "变更位置"):
        return "调整位置"
    # 中文包含式兜底（通用确认动作不含这些关键词，不会误伤）
    if "凭证" in text and ("登记" in text or "新增" in text or "创建" in text):
        return "登记补录凭证"
    if "补录" in text and ("提交" in text or "申请" in text or "上报" in text):
        return "提交补录"
    if ("交接" in text or "接收" in text or "回执" in text) and "继续" not in text:
        return "办理交接"
    if "继续" in text or "重试" in text or "续办" in text:
        return "继续办理"
    if "调位" in text or "调整位置" in text or "移位" in text or "变更保存位置" in text:
        return "调整位置"
    return None


class SpecimenService(BaseModuleService):
    MODULE = "specimen"
    ENTITY = "标本制作"
    OPERATION_TERM = "标本确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["标本编号", "来源样本", "制作方法", "保存位置", "位置状态", "负责人", "附注"]
    REQUIRED_FIELDS = ["标本编号", "来源样本", "制作方法"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"标本确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str, payload: Any = None):
        canonical = resolve_handover_action(action)
        if canonical is None:
            return super().run_action(entry_id, action, payload)

        # 延迟导入，避免服务注册表与交接服务之间的循环导入。
        from app.services.handover import handover_service

        row = self.get_entry(entry_id)
        if row is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", None
        code = str(row.get("标本编号", "") or "").strip()
        values = dict(getattr(payload, "values", None) or {})
        key = getattr(payload, "idempotency_key", None) or values.get("幂等键")
        actor = getattr(payload, "actor", None) or row.get("负责人")

        if canonical == "登记补录凭证":
            values.setdefault("标本编号", code)
            values.setdefault("原标本号", code)
            values.setdefault("来源样本", row.get("来源样本", ""))
            values.setdefault("经办人", actor)
            result = handover_service.create_voucher(values)
        elif canonical == "提交补录":
            values.setdefault("标本编号", code)
            values.setdefault("原标本号", code)
            values.setdefault("来源样本", row.get("来源样本", ""))
            values.setdefault("经办人", actor)
            result = handover_service.submit_request(values, idempotency_key=key)
        elif canonical == "办理交接":
            values.setdefault("标本编号", code)
            result = handover_service.receive_specimen(code, values)
        elif canonical == "继续办理":
            result = handover_service.continue_specimen_failed(code, values)
        else:  # 调整位置
            result = handover_service.relocate(code, values)

        if not result.get("ok"):
            return None, result.get("message", "交接补录操作未完成"), result
        updated = self.get_entry(entry_id) or row
        return updated, result.get("message", f"{self.ENTITY}已{action}"), result
