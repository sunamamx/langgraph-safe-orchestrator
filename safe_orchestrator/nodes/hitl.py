"""hitl 节点：人工确认卡（LangGraph ``interrupt`` / ``Command(resume=...)``）。

契约：
- 确认卡 payload 必须写清「将执行什么、参数是什么、能不能撤销」；
- 中断与恢复必须在同一 ``thread_id``（checkpointer 硬前提）；
- 恢复值可以是 ``"确认"`` / ``"取消"``，也可以是 ``{"choice": "confirm"|"cancel"}``；
  拿不准的恢复值一律按「取消」处理（fail-safe）；
- 取消 → 清空 pending，不执行任何写。
"""
from __future__ import annotations

import json

from langgraph.types import interrupt

from ..runtime import Runtime
from ..state import GraphState

RESUME_CONFIRM = "confirm"
RESUME_CANCEL = "cancel"

_CONFIRM_VALUES = {"confirm", "yes", "y", "ok", "确认", "确定", "是", "好的", "好"}
_CANCEL_VALUES = {"cancel", "no", "n", "取消", "不", "算了", "不用"}


def _fmt_value(value) -> str:
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def build_confirm_payload(state: GraphState, tool) -> dict:
    """构造确认卡 payload（给调用方渲染与程序化消费）。"""
    args = dict(state.get("args") or {})
    slot_map = tool.slot_map()
    items = []
    for key, value in args.items():
        slot = slot_map.get(key)
        items.append(
            {
                "name": key,
                "label": slot.description if slot else key,
                "value": _fmt_value(value),
            }
        )
    risk = state.get("risk") or {}
    undoable = bool(risk.get("snapshot_required") and tool.undo_fn is not None)
    warning = "确认后将实际执行该写操作，执行后可在本次会话中用 /undo 撤销。" if undoable else "确认后将实际执行该写操作，且无法撤销。"
    return {
        "type": "hitl_confirm",
        "tool": tool.name,
        "title": f"请确认：{tool.label}",
        "args": items,
        "undoable": undoable,
        "warnings": [warning],
        "prompt": "回复「确认」执行，或「取消」放弃。",
    }


def render_confirm_prompt(payload: dict) -> str:
    """把确认卡 payload 渲染成终端/聊天文本。"""
    lines = [f"🔒 {payload.get('title') or '请确认'}"]
    items = payload.get("args") or []
    if items:
        lines.append("参数：" + "；".join(f"{item['label']}={item['value']}" for item in items))
    for warning in payload.get("warnings") or []:
        lines.append(str(warning))
    lines.append(str(payload.get("prompt") or "回复「确认」执行，或「取消」放弃。"))
    return "\n".join(lines)


def normalize_resume_choice(answer) -> str:
    """把恢复值归一为 confirm / cancel（未知值按 cancel 处理，fail-safe）。"""
    if isinstance(answer, bool):
        return RESUME_CONFIRM if answer else RESUME_CANCEL
    if isinstance(answer, dict):
        raw = answer.get("choice", answer.get("decision", ""))
        text = str(raw).strip().lower()
    else:
        text = str(answer or "").strip().lower()
    if text in _CONFIRM_VALUES:
        return RESUME_CONFIRM
    if text in _CANCEL_VALUES:
        return RESUME_CANCEL
    return RESUME_CANCEL


async def hitl_node(state: GraphState, *, rt: Runtime) -> dict:
    risk = state.get("risk") or {}
    if not risk.get("hitl_required"):
        return {"hitl_choice": "not_required"}
    decision = state.get("decision") or {}
    tool_obj = decision.get("tool") if isinstance(decision.get("tool"), dict) else {}
    group = str(tool_obj.get("group") or "").strip()
    tool = rt.registry.get(group)
    if tool is None:
        return {"hitl_choice": "cancel", "status": "cancelled", "pending_group": "", "pending_slots": {}}
    principal = state.get("principal") or {}
    base_audit = {
        "trace_id": str(state.get("trace_id") or ""),
        "thread_id": str(state.get("thread_id") or ""),
        "user_id": str(principal.get("user_id") or ""),
    }
    payload = build_confirm_payload(state, tool)
    # 暂停执行，等待 Orchestrator 用 Command(resume=...) 恢复（同一 thread_id）
    answer = interrupt(payload)
    choice = normalize_resume_choice(answer)
    rt.audit.append(
        "hitl_decision",
        tool=group,
        detail={"choice": choice, "args": dict(state.get("args") or {})},
        **base_audit,
    )
    if choice == RESUME_CONFIRM:
        return {"hitl_choice": "confirm", "hitl_payload": payload}
    return {
        "hitl_choice": "cancel",
        "hitl_payload": payload,
        "status": "cancelled",
        "pending_group": "",
        "pending_slots": {},
    }


def route_after_hitl(state: GraphState) -> str:
    return "reply" if state.get("hitl_choice") == "cancel" else "execute"
