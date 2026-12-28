"""GraphState：LangGraph 状态通道的唯一定义。

注意：LangGraph 只持久化在 schema 里声明过的 channel，节点返回未声明的键会被
**静默丢弃**。新增节点输出字段时必须先在这里声明。
"""
from __future__ import annotations

from typing import Any, TypedDict


class GraphState(TypedDict, total=False):
    # ---- 本轮输入（Orchestrator.chat 每轮写入） ----
    user_text: str
    principal: dict[str, Any]          # {"user_id","role","scopes": [...]}
    thread_id: str
    turn: int
    trace_id: str
    # ---- 可选外部意图分类器信号（不接分类器时保持缺省：unknown/0/0） ----
    cls_label: str
    cls_conf: float
    cls_margin: float

    # ---- 决策层（decide 节点） ----
    decision: dict[str, Any]           # 校验并归一化后的 Decision
    decision_meta: dict[str, Any]      # status / corrections / errors / effective / latency_ms
    effective_action: str              # tool | reply | clarify
    effective: dict[str, Any]          # 有效置信度融合结果 {score, tier, reasons, ...}
    args: dict[str, Any]               # 合并 pending 后的最终参数（已按槽位口径归一）
    pending_group: str                 # 跨轮追问：上一轮未完成事项的工具名
    pending_slots: dict[str, Any]      # 跨轮追问：已拿到的槽位
    clarify_question: str              # 追问话术（缺槽 / 低置信确认 / 核验不通过）

    # ---- 闸门层（auth / risk / verify / hitl 节点） ----
    permission_denied: bool
    risk: dict[str, Any]               # {is_write, hitl_required, snapshot_required, audit_required}
    verify_result: dict[str, Any]      # {status, consistent, drift_type, reason, blocked}
    hitl_payload: dict[str, Any]       # 确认卡 payload（interrupt 传给调用方）
    hitl_choice: str                   # not_required | confirm | cancel

    # ---- 执行与回复（execute / reply / clarify 节点） ----
    tool_result: dict[str, Any]        # {ok, message, error, data, idempotent_replay?}
    reply: str                         # 本轮最终回复文本
    status: str                        # 终态：ok / denied / ask / medium_write_clarify /
                                       # verify_blocked / cancelled / low_confidence /
                                       # tool_error / invalid_decision / reply / none
