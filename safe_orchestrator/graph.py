"""图装配与对外门面（Orchestrator）。

主链路：

    START → decide ──(tool)──→ auth ──(放行)──→ risk → verify ──(通过)──→ hitl ──(确认)──→ execute → reply → END
              │                   │                     │                    │
              ├─(clarify)──────→ clarify → END         │                    └─(取消)──→ reply → END
              └─(reply)────────→ reply → END           └─(核验不通过)──→ clarify → END
    auth ──(越权)──→ reply → END

对外门面 ``Orchestrator`` 负责：线程隔离、确认卡应答（确认/取消/新指令）、每轮状态重置、
撤销（``/undo``）与审计查询。checkpointer 默认使用内存实现（``InMemorySaver``），
换成 ``AsyncSqliteSaver`` / ``PostgresSaver`` 只需在构造时传入。
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from .config import OrchestratorConfig
from .llm import LLM
from .nodes.auth import auth_node, route_after_auth
from .nodes.clarify import clarify_node
from .nodes.decide import decide_node
from .nodes.execute import execute_node
from .nodes.hitl import hitl_node, render_confirm_prompt, route_after_hitl
from .nodes.reply import reply_node
from .nodes.risk import risk_node
from .nodes.verify import route_after_verify, verify_node
from .registry import ToolRegistry, ToolResult
from .runtime import Runtime
from .state import GraphState
from .stores import AuditStore, IdempotencyStore, SnapshotStore


def _reset_fields() -> dict[str, Any]:
    """每轮必须重置的瞬态字段（checkpointer 会把上一轮的值带到下一轮）。"""
    return {
        "decision": {},
        "decision_meta": {},
        "effective": {},
        "effective_action": "",
        "args": {},
        "clarify_question": "",
        "permission_denied": False,
        "risk": {},
        "verify_result": {},
        "hitl_payload": {},
        "hitl_choice": "",
        "tool_result": {},
        "reply": "",
        "status": "",
    }


def route_after_decide(state: GraphState) -> str:
    action = state.get("effective_action") or "reply"
    if action == "tool":
        return "auth"
    if action == "clarify":
        return "clarify"
    return "reply"


_ZH_NEGATION_CHARS = "不没未别勿非甭莫非无"
_ZH_NEGATION_WORDS = ("不要", "不用", "不必", "不能", "不会", "不行", "暂不", "先不", "还没", "没有", "不想")
_EN_NEGATION_RE = re.compile(
    r"(?:\b(?:not|no|never|don'?t|doesn'?t|won'?t|can'?t|cannot|without|isn'?t|aren'?t)\s+)$",
    re.I,
)


def _negated_before(text: str, start: int) -> bool:
    """命中词前面是否紧跟否定词（「不确认」「不确定」「先不确认」「not confirm」）。"""
    prefix = text[max(0, start - 8) : start]
    if not prefix:
        return False
    if prefix[-1] in _ZH_NEGATION_CHARS or prefix.endswith(_ZH_NEGATION_WORDS):
        return True
    return bool(_EN_NEGATION_RE.search(prefix))


def _matches_choice(text: str, words: frozenset[str]) -> bool:
    """确认卡应答匹配：先精确匹配，再容忍「确认，删吧」这类包含写法（英文按词边界）。

    否定式（「不确认」「不确定」「我没确认」「not confirm」）一律不算命中——
    宁可退回「取消待确认 + 当作新指令」的 fail-safe 路径，也不能把否定当成同意。
    """
    stripped = str(text or "").strip().lower()
    if not stripped:
        return False
    if stripped in words:
        return True
    for word in words:
        if len(word) < 2:
            continue
        if word.isascii():
            for match in re.finditer(rf"(?<![a-z]){re.escape(word)}(?![a-z])", stripped):
                if not _negated_before(stripped, match.start()):
                    return True
        else:
            start = stripped.find(word)
            while start != -1:
                if not _negated_before(stripped, start):
                    return True
                start = stripped.find(word, start + 1)
    return False


def _bind_node(fn, rt: Runtime):
    """把共享运行时 ``rt`` 绑定成单参数异步节点。

    用闭包包一层而不是 ``functools.partial``：保证在所有支持版本上都是货真价实的
    ``async def``（LangGraph 需要按协程函数调度节点，``interrupt()`` 才拿得到上下文）。
    """

    async def node(state: GraphState) -> dict:
        return await fn(state, rt=rt)

    node.__name__ = getattr(fn, "__name__", "node")
    return node


def build_graph(rt: Runtime, *, checkpointer=None):
    """装配并编译 LangGraph 状态图。节点通过 ``_bind_node`` 注入共享运行时 ``rt``。"""
    graph = StateGraph(GraphState)
    graph.add_node("decide", _bind_node(decide_node, rt))
    graph.add_node("auth", _bind_node(auth_node, rt))
    graph.add_node("risk", _bind_node(risk_node, rt))
    graph.add_node("verify", _bind_node(verify_node, rt))
    graph.add_node("hitl", _bind_node(hitl_node, rt))
    graph.add_node("execute", _bind_node(execute_node, rt))
    graph.add_node("clarify", _bind_node(clarify_node, rt))
    graph.add_node("reply", _bind_node(reply_node, rt))

    graph.add_edge(START, "decide")
    graph.add_conditional_edges(
        "decide", route_after_decide, {"auth": "auth", "clarify": "clarify", "reply": "reply"}
    )
    graph.add_conditional_edges("auth", route_after_auth, {"risk": "risk", "reply": "reply"})
    graph.add_edge("risk", "verify")
    graph.add_conditional_edges("verify", route_after_verify, {"hitl": "hitl", "clarify": "clarify"})
    graph.add_conditional_edges("hitl", route_after_hitl, {"execute": "execute", "reply": "reply"})
    graph.add_edge("execute", "reply")
    graph.add_edge("clarify", END)
    graph.add_edge("reply", END)
    return graph.compile(checkpointer=checkpointer or InMemorySaver())


@dataclass
class TurnResult:
    """一轮对话（或一次 /undo）的结果。

    Attributes:
        texts: 需要展示给用户的文本列表（通常一条；「取消待确认 + 新指令」场景会是两条）。
        status: 终态（ok / denied / ask / medium_write_clarify / verify_blocked /
            cancelled / low_confidence / tool_error / invalid_decision / awaiting_confirmation ...）。
        state: 本轮结束时的图状态。
        pending_confirmation: 若停在确认卡上，为确认卡 payload（否则 None）。
    """

    texts: list[str]
    status: str
    state: dict[str, Any] = field(default_factory=dict)
    pending_confirmation: dict[str, Any] | None = None


class Orchestrator:
    """编排器门面：组装运行时、驱动图、处理确认卡应答与撤销。"""

    def __init__(
        self,
        *,
        registry: ToolRegistry,
        llm: LLM,
        config: OrchestratorConfig | None = None,
        checkpointer=None,
        audit: AuditStore | None = None,
        idempotency: IdempotencyStore | None = None,
        snapshots: SnapshotStore | None = None,
    ) -> None:
        self.runtime = Runtime(
            registry=registry,
            llm=llm,
            config=config or OrchestratorConfig(),
            audit=audit or AuditStore(),
            idempotency=idempotency or IdempotencyStore(),
            snapshots=snapshots or SnapshotStore(),
        )
        self.checkpointer = checkpointer or InMemorySaver()
        self.graph = build_graph(self.runtime, checkpointer=self.checkpointer)

    # ------------------------------------------------------------------ 对话
    @staticmethod
    def _thread_config(thread_id: str) -> dict:
        return {"configurable": {"thread_id": thread_id}}

    @staticmethod
    def _pending_payload(snapshot) -> dict | None:
        interrupts = getattr(snapshot, "interrupts", None) or ()
        if not interrupts:
            return None
        value = getattr(interrupts[0], "value", None)
        return value if isinstance(value, dict) else None

    def _result_from_output(self, out: dict, *, extra_texts: list[str] | None = None) -> TurnResult:
        texts = list(extra_texts or [])
        state_values = {key: value for key, value in out.items() if key != "__interrupt__"}
        interrupts = out.get("__interrupt__") or ()
        if interrupts:
            value = getattr(interrupts[0], "value", None)
            if isinstance(value, dict):
                texts.append(render_confirm_prompt(value))
                return TurnResult(
                    texts=texts,
                    status="awaiting_confirmation",
                    state=state_values,
                    pending_confirmation=value,
                )
            return TurnResult(texts=texts, status="awaiting_confirmation", state=state_values)
        reply = str(out.get("reply") or "").strip()
        if reply:
            texts.append(reply)
        return TurnResult(texts=texts, status=str(out.get("status") or ""), state=state_values)

    async def _deny_resume_if_out_of_scope(
        self, *, principal: dict, thread_id: str, prior_values: dict, conf: dict
    ) -> TurnResult | None:
        """确认卡恢复前按**当前主体**复核权限：挂起期间权限被收回就不能再确认执行。"""
        decision = prior_values.get("decision") if isinstance(prior_values.get("decision"), dict) else {}
        tool_obj = decision.get("tool") if isinstance(decision.get("tool"), dict) else {}
        group = str(tool_obj.get("group") or "").strip()
        tool = self.runtime.registry.get(group) if group else None
        scopes = set((principal or {}).get("scopes") or [])
        if tool is None or not tool.scope or tool.scope in scopes or "*" in scopes:
            return None
        cancel_out = await self.graph.ainvoke(Command(resume={"choice": "cancel"}), conf)
        cancelled = self._result_from_output(cancel_out)
        self.runtime.audit.append(
            "permission_denied",
            tool=tool.name,
            trace_id=str(prior_values.get("trace_id") or ""),
            thread_id=thread_id,
            user_id=str((principal or {}).get("user_id") or ""),
            detail={
                "required_scope": tool.scope,
                "scopes": sorted(scopes),
                "reason": "confirm_without_scope",
            },
        )
        return TurnResult(
            texts=[
                f"抱歉，你没有执行「{tool.label}」的权限（缺少权限：{tool.scope}）。本次没有执行任何操作。"
            ],
            status="denied",
            state=cancelled.state,
        )

    async def chat(
        self,
        *,
        principal: dict,
        thread_id: str,
        text: str,
        signals: dict | None = None,
    ) -> TurnResult:
        """处理一条用户消息。

        Args:
            principal: 当前主体 ``{"user_id": ..., "role": ..., "scopes": [...]}``。
            thread_id: 会话 id（会话隔离 + 确认卡恢复的硬前提）。
            text: 用户输入。
            signals: 可选的外部意图分类器信号
                ``{"cls_label": str, "cls_conf": float, "cls_margin": float}``，
                参与置信度融合；不传时权重自动归零、不惩罚。
        """
        conf = self._thread_config(thread_id)
        cfg = self.runtime.config
        prior = await self.graph.aget_state(conf)
        prior_values = dict(getattr(prior, "values", None) or {})
        pending = self._pending_payload(prior)
        extra_texts: list[str] = []
        stripped = str(text or "").strip()

        if pending is not None:
            if _matches_choice(stripped, cfg.cancel_words):
                out = await self.graph.ainvoke(Command(resume={"choice": "cancel"}), conf)
                return self._result_from_output(out)
            if _matches_choice(stripped, cfg.confirm_words):
                denied = await self._deny_resume_if_out_of_scope(
                    principal=principal, thread_id=thread_id, prior_values=prior_values, conf=conf
                )
                if denied is not None:
                    return denied
                out = await self.graph.ainvoke(Command(resume={"choice": "confirm"}), conf)
                return self._result_from_output(out)
            # 既不是确认也不是取消：先取消待确认操作，再把这句话当成新的一轮输入
            cancel_out = await self.graph.ainvoke(Command(resume={"choice": "cancel"}), conf)
            extra_texts.extend(self._result_from_output(cancel_out).texts)
            refreshed = await self.graph.aget_state(conf)
            prior_values = dict(getattr(refreshed, "values", None) or {})

        turn = int(prior_values.get("turn") or 0) + 1
        trace_id = uuid.uuid4().hex[:16]
        signals = dict(signals or {})
        input_state = {
            **_reset_fields(),
            "thread_id": thread_id,
            "principal": dict(principal or {}),
            "user_text": str(text or ""),
            "turn": turn,
            "trace_id": trace_id,
            "cls_label": str(signals.get("cls_label") or "unknown"),
            "cls_conf": float(signals.get("cls_conf") or 0.0),
            "cls_margin": float(signals.get("cls_margin") or 0.0),
        }
        out = await self.graph.ainvoke(input_state, conf)
        return self._result_from_output(out, extra_texts=extra_texts)

    # ------------------------------------------------------------------ 撤销
    async def undo(self, *, principal: dict, thread_id: str) -> TurnResult:
        """撤销该会话最近一次未撤销的写操作（走工具声明的 undo_fn）。"""
        rt = self.runtime
        snapshot = rt.snapshots.latest_for_thread(thread_id)
        if snapshot is None:
            return TurnResult(texts=["没有可撤销的操作。"], status="nothing_to_undo")
        tool = rt.registry.get(snapshot["tool"])
        if tool is None or tool.undo_fn is None:
            return TurnResult(texts=["这次操作不支持撤销。"], status="undo_unsupported")
        scopes = set((principal or {}).get("scopes") or [])
        if tool.scope and tool.scope not in scopes and "*" not in scopes:
            return TurnResult(
                texts=[f"抱歉，你没有撤销「{tool.label}」的权限（缺少权限：{tool.scope}）。"],
                status="denied",
            )
        base_audit = {
            "trace_id": snapshot["trace_id"],
            "thread_id": thread_id,
            "user_id": str((principal or {}).get("user_id") or ""),
        }
        try:
            result = tool.undo_fn(dict(snapshot.get("undo_token") or {}))
            if not isinstance(result, ToolResult):
                result = ToolResult(ok=False, error="撤销返回值不是 ToolResult")
        except Exception as exc:  # noqa: BLE001
            result = ToolResult(ok=False, error=f"撤销异常（{type(exc).__name__}）")
        if result.ok:
            rt.snapshots.mark_undone(thread_id, snapshot["trace_id"])
            rt.audit.append(
                "undo_success",
                tool=tool.name,
                detail={"args": snapshot.get("args") or {}, "message": result.message},
                **base_audit,
            )
            text = f"↩️ {result.message or ('已撤销「' + tool.label + '」。')}"
            return TurnResult(texts=[text], status="undone")
        rt.audit.append("undo_error", tool=tool.name, detail={"error": result.error}, **base_audit)
        return TurnResult(texts=[f"❌ 撤销失败：{result.error or '未知错误'}"], status="undo_error")

    # ------------------------------------------------------------------ 其他
    def audit_entries(self, *, thread_id: str | None = None, trace_id: str | None = None) -> list[dict]:
        """只增审计日志查询（返回深拷贝）。"""
        return self.runtime.audit.entries(thread_id=thread_id, trace_id=trace_id)

    async def aclose(self) -> None:
        closer = getattr(self.runtime.llm, "aclose", None)
        if callable(closer):
            await closer()
