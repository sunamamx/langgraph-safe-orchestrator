"""clarify 节点：输出追问话术（缺槽 / 低置信确认 / 核验不通过）。

追问不改写 pending：``decide`` / ``verify`` 节点已经把 ``pending_group / pending_slots``
放进 state，下一轮 ``decide`` 会自动合并它们。
"""
from __future__ import annotations

from ..runtime import Runtime
from ..state import GraphState

DEFAULT_CLARIFY = "请补充一下必要的信息，我再继续。"


async def clarify_node(state: GraphState, *, rt: Runtime | None = None) -> dict:
    question = str(state.get("clarify_question") or "").strip() or DEFAULT_CLARIFY
    status = str(state.get("status") or "clarified")
    return {"reply": question, "status": status}
