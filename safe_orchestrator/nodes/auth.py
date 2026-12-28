"""auth 节点：确定性权限闸门（RBAC scope）。

模型提案再「合理」也不能越过权限：工具声明的 ``scope`` 不在当前主体的
scopes 里（且没有 ``*`` 通配）→ 拒绝并落审计。拒绝后清空 pending，避免旧指令被反复重试。
"""
from __future__ import annotations

from ..runtime import Runtime
from ..state import GraphState


def _decision_group(state: GraphState) -> str:
    decision = state.get("decision") or {}
    tool = decision.get("tool") if isinstance(decision.get("tool"), dict) else {}
    return str(tool.get("group") or "").strip()


async def auth_node(state: GraphState, *, rt: Runtime) -> dict:
    principal = state.get("principal") or {}
    self_scopes = set(principal.get("scopes") or [])
    group = _decision_group(state)
    tool = rt.registry.get(group)
    base_audit = {
        "trace_id": str(state.get("trace_id") or ""),
        "thread_id": str(state.get("thread_id") or ""),
        "user_id": str(principal.get("user_id") or ""),
    }
    if tool is None:
        rt.audit.append("permission_denied", tool=group, detail={"reason": "unknown_tool"}, **base_audit)
        return {"permission_denied": True, "status": "denied", "pending_group": "", "pending_slots": {}}
    required = tool.scope
    if required and required not in self_scopes and "*" not in self_scopes:
        rt.audit.append(
            "permission_denied",
            tool=group,
            detail={"required_scope": required, "scopes": sorted(self_scopes)},
            **base_audit,
        )
        return {"permission_denied": True, "status": "denied", "pending_group": "", "pending_slots": {}}
    return {"permission_denied": False}


def route_after_auth(state: GraphState) -> str:
    return "reply" if state.get("permission_denied") else "risk"
