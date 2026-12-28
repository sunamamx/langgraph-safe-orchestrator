"""reply 节点：确定性回复拼装 + 写断言守卫。

优先级：

1. 权限拒绝 → 确定性拒绝话术；
2. 确认卡取消 → 确定性取消话术；
3. 工具结果 → **确定性回执**（不经过 LLM，物理上不可能被润色成「假成功」）：
   写成功回执附撤销提示；读成功直接渲染工具给出的确定性 message/data；
   失败给出「本次操作未生效」；
4. 其余（LLM 直接回答 / 低置信兜底 / 无效决策兜底）：
   若 Decision 声明了写类 claims 但本轮并没有成功的写工具结果，或用户在写指令轮
   却收到了「已完成写操作 / 马上帮你改」的自由文本 → 写断言守卫拦截，替换为诚实话术。
"""
from __future__ import annotations

import json

from ..runtime import Runtime
from ..state import GraphState
from ..write_guard import completed_write_claim, looks_like_write_command, promised_write

DENIED_TMPL = "抱歉，你没有执行「{label}」的权限（缺少权限：{scope}）。本次没有执行任何操作。"
CANCELLED_TEXT = "已取消本次操作，没有执行任何写入。"
TOOL_ERROR_TMPL = "❌ 「{label}」执行失败：{err} 本次操作未生效。"
INVALID_TEXT = "抱歉，我没能可靠理解这条指令。请换个说法，或说得更具体一些。"
NONE_TEXT = "我不太确定该怎么处理这条消息。你可以说得更具体些，或告诉我你想操作哪个对象。"
LOW_CONF_TEXT = "我还没太理解你想具体做什么。请补充要操作的对象或目标，我再继续。"
FABRICATED_TEXT = "抱歉，我没有执行任何写操作，也不会对未执行的操作给出成功回执。请确认指令后重试。"


def _decision_tool(state: GraphState, rt: Runtime):
    decision = state.get("decision") or {}
    tool_obj = decision.get("tool") if isinstance(decision.get("tool"), dict) else {}
    group = str(tool_obj.get("group") or "").strip()
    tool = rt.registry.get(group) if group else None
    return decision, group, tool


async def reply_node(state: GraphState, *, rt: Runtime) -> dict:
    principal = state.get("principal") or {}
    base_audit = {
        "trace_id": str(state.get("trace_id") or ""),
        "thread_id": str(state.get("thread_id") or ""),
        "user_id": str(principal.get("user_id") or ""),
    }
    decision, group, tool = _decision_tool(state, rt)

    # 1. 权限拒绝
    if state.get("permission_denied"):
        label = tool.label if tool is not None else (group or "该操作")
        scope = (tool.scope if tool is not None and tool.scope else "-")
        return {"reply": DENIED_TMPL.format(label=label, scope=scope), "status": "denied"}

    # 2. 确认卡取消
    if state.get("status") == "cancelled":
        return {"reply": CANCELLED_TEXT, "status": "cancelled"}

    # 3. 工具结果 → 确定性回执
    tool_result = state.get("tool_result") or None
    if tool_result is not None and tool is not None:
        if tool_result.get("ok"):
            if tool.is_write:
                message = str(tool_result.get("message") or f"已完成「{tool.label}」。")
                risk = state.get("risk") or {}
                hint = ""
                if risk.get("snapshot_required") and tool.undo_fn is not None and rt.config.undo_hint:
                    hint = "\n" + rt.config.undo_hint
                return {"reply": f"✅ {message}{hint}", "status": "ok"}
            message = str(tool_result.get("message") or "").strip()
            if not message:
                message = json.dumps(tool_result.get("data"), ensure_ascii=False, indent=2)
            return {"reply": message, "status": "ok"}
        error = str(tool_result.get("error") or tool_result.get("message") or "未知错误")
        return {"reply": TOOL_ERROR_TMPL.format(label=tool.label, err=error), "status": "tool_error"}

    # 4. LLM 回复 / 确定性兜底 + 写断言守卫
    action = str(decision.get("action") or "none")
    status = str(state.get("status") or "")
    if action == "reply":
        text = str(decision.get("reply") or "").strip() or NONE_TEXT
    elif status == "invalid_decision":
        text = INVALID_TEXT
    elif status == "low_confidence":
        text = LOW_CONF_TEXT
    else:
        text = NONE_TEXT

    claims = decision.get("claims") or []
    write_claims = [c for c in claims if c.get("type") in ("write_done", "delete_done", "value_submitted")]
    fabricated = False
    if write_claims:
        # 走到这里说明本轮没有任何成功的写工具结果 → 任何写声明都不成立
        fabricated = True
    elif looks_like_write_command(str(state.get("user_text") or "")) and (
        completed_write_claim(text) or promised_write(text)
    ):
        fabricated = True

    if fabricated:
        rt.audit.append(
            "write_claim_blocked",
            tool=group,
            detail={"claims": write_claims, "text": text[:300]},
            **base_audit,
        )
        return {"reply": FABRICATED_TEXT, "status": "write_claim_blocked"}

    final_status = status or ("reply" if action == "reply" else "none")
    return {"reply": text, "status": final_status}
