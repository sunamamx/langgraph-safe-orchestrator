"""risk 节点：按工具声明判定风险属性。

输出 is_write / hitl_required / snapshot_required / audit_required，全部取自注册表声明。
audit_required 固定为 True，留一个按工具关闭的开关位。
"""
from __future__ import annotations

from ..runtime import Runtime
from ..state import GraphState


async def risk_node(state: GraphState, *, rt: Runtime) -> dict:
    decision = state.get("decision") or {}
    tool_obj = decision.get("tool") if isinstance(decision.get("tool"), dict) else {}
    group = str(tool_obj.get("group") or "").strip()
    tool = rt.registry.get(group)
    if tool is None:
        risk = {"is_write": False, "hitl_required": False, "snapshot_required": False, "audit_required": True}
    else:
        risk = {
            "is_write": bool(tool.is_write),
            "hitl_required": bool(tool.hitl and tool.is_write),
            "snapshot_required": bool(tool.snapshot and tool.undo_fn is not None and tool.is_write),
            "audit_required": True,
        }
    return {"risk": risk}
