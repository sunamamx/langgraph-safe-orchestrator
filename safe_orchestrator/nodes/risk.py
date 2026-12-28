"""risk 节点：按工具声明（单一事实源）判定风险属性。

- ``is_write``：是否写操作；
- ``hitl_required``：是否需要人工确认卡（interrupt / resume）；
- ``snapshot_required``：是否需要保存撤销快照（声明了 snapshot 且提供 undo_fn）；
- ``audit_required``：所有执行都写只增审计（这里固定 True，保留开关位便于按工具关闭）。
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
