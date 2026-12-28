"""execute 节点：幂等 + 撤销快照 + 只增审计 + 工具执行。

写操作的三道数据层保障：

1. **幂等**：幂等键 = 会话 + 轮次 + 工具 + 参数快照的 SHA-256；重复触发（重放、双击确认）
   直接回放第一次的结果，不会二次写入；
2. **撤销快照**：写成功且工具声明了 ``snapshot`` + ``undo_fn`` 时，把工具返回的
   ``undo_token`` 存入 ``SnapshotStore``，供 ``/undo`` 回滚；
3. **只增审计**：无论成功失败都写审计条目（参数、结果、异常类型），失败绝不伪装成功。
"""
from __future__ import annotations

import hashlib
import json
import logging

from ..registry import ToolResult
from ..runtime import Runtime
from ..state import GraphState

logger = logging.getLogger("safe_orchestrator.execute")


def make_idempotency_key(thread_id: str, turn: int, group: str, args: dict) -> str:
    blob = json.dumps(
        {"thread": thread_id, "turn": turn, "tool": group, "args": args},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


async def execute_node(state: GraphState, *, rt: Runtime) -> dict:
    decision = state.get("decision") or {}
    tool_obj = decision.get("tool") if isinstance(decision.get("tool"), dict) else {}
    group = str(tool_obj.get("group") or "").strip()
    tool = rt.registry.get(group)
    principal = state.get("principal") or {}
    base_audit = {
        "trace_id": str(state.get("trace_id") or ""),
        "thread_id": str(state.get("thread_id") or ""),
        "user_id": str(principal.get("user_id") or ""),
    }
    args = dict(state.get("args") or {})
    if tool is None:
        return {
            "tool_result": {"ok": False, "error": "找不到工具定义", "message": "", "data": None},
            "status": "tool_error",
            "pending_group": "",
            "pending_slots": {},
        }

    idem_key = make_idempotency_key(
        str(state.get("thread_id") or ""), int(state.get("turn") or 0), group, args
    )
    cached = rt.idempotency.get(idem_key)
    if cached is not None:
        rt.audit.append("tool_idempotent_replay", tool=group, detail={"args": args}, **base_audit)
        payload = {**cached, "idempotent_replay": True}
        return {
            "tool_result": payload,
            "status": "ok" if cached.get("ok") else "tool_error",
            "pending_group": "",
            "pending_slots": {},
        }

    exception_text = ""
    try:
        result = tool.invoke(args)
        if not isinstance(result, ToolResult):
            result = ToolResult(ok=False, error="工具返回值不是 ToolResult")
    except Exception as exc:  # noqa: BLE001 - 工具异常收敛成失败回执，不伪装成功
        logger.exception("tool %s failed", group)
        exception_text = f"{type(exc).__name__}: {exc}"
        result = ToolResult(ok=False, error=f"工具执行异常（{type(exc).__name__}）")

    payload = {
        "ok": bool(result.ok),
        "message": result.message,
        "error": result.error,
        "data": result.data,
    }
    if tool.is_write and result.ok:
        rt.idempotency.put(idem_key, payload)
        risk = state.get("risk") or {}
        if risk.get("snapshot_required") and result.undo_token is not None:
            rt.snapshots.save(
                trace_id=base_audit["trace_id"],
                thread_id=base_audit["thread_id"],
                user_id=base_audit["user_id"],
                tool=group,
                args=args,
                undo_token=result.undo_token,
            )

    event = "tool_success" if result.ok else "tool_error"
    rt.audit.append(
        event,
        tool=group,
        detail={
            "args": args,
            "ok": result.ok,
            "message": result.message,
            "error": result.error,
            "exception": exception_text,
        },
        **base_audit,
    )
    return {
        "tool_result": payload,
        "status": "ok" if result.ok else "tool_error",
        "pending_group": "",
        "pending_slots": {},
    }
