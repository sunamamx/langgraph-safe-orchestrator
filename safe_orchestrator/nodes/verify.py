"""verify 节点：执行前意图-动作对齐核验。

调用一次很短模型请求核对「用户原话」与「即将执行的动作 + 参数」是否一致，并做服务端
schema 复核（重算缺槽）。行为：

- ``config.verify_mode == "off"``：跳过；
- 只读工具且 ``verify_writes_only=True``：跳过；
- 超时 / 异常 / 输出不可解析：**放行**（fail-open，记日志）；
- 不一致且 ``verify_mode == "enforce"``：``blocked=True`` → 条件边转 clarify
  （保留 pending，不执行；用户确认后可继续）；
- ``verify_mode == "shadow"``：只记录不拦截。
"""
from __future__ import annotations

import asyncio
import json
import time

from ..guards.verify import VERIFY_SYSTEM_PROMPT, parse_verdict
from ..runtime import Runtime
from ..state import GraphState


def _decision_tool(state: GraphState, rt: Runtime):
    decision = state.get("decision") or {}
    tool_obj = decision.get("tool") if isinstance(decision.get("tool"), dict) else {}
    group = str(tool_obj.get("group") or "").strip()
    return group, rt.registry.get(group)


async def verify_node(state: GraphState, *, rt: Runtime) -> dict:
    started = time.perf_counter()
    cfg = rt.config
    group, tool = _decision_tool(state, rt)
    principal = state.get("principal") or {}
    base_audit = {
        "trace_id": str(state.get("trace_id") or ""),
        "thread_id": str(state.get("thread_id") or ""),
        "user_id": str(principal.get("user_id") or ""),
    }
    if cfg.verify_mode == "off" or tool is None:
        return {"verify_result": {"status": "off", "consistent": True, "blocked": False, "reason": ""}}
    if cfg.verify_writes_only and not tool.is_write:
        return {"verify_result": {"status": "skipped", "consistent": True, "blocked": False, "reason": "read_tool"}}

    args = dict(state.get("args") or {})
    user_payload = json.dumps(
        {
            "user_text": str(state.get("user_text") or ""),
            "pending": {
                "group": str(state.get("pending_group") or ""),
                "slots": dict(state.get("pending_slots") or {}),
            },
            "proposed_action": {
                "tool": group,
                "description": tool.description,
                "write": tool.is_write,
                "args": args,
            },
        },
        ensure_ascii=False,
        indent=2,
    )
    try:
        raw = await asyncio.wait_for(
            rt.llm.complete(system=VERIFY_SYSTEM_PROMPT, user=user_payload, purpose="verify"),
            timeout=cfg.verify_timeout_s,
        )
    except asyncio.TimeoutError:
        verdict = {"status": "timeout", "consistent": True, "blocked": False, "reason": "核验超时，按放行处理"}
    except Exception as exc:  # noqa: BLE001 - fail-open：核验异常不阻断主链路
        verdict = {
            "status": "error",
            "consistent": True,
            "blocked": False,
            "reason": f"核验异常，按放行处理（{type(exc).__name__}）",
        }
    else:
        parsed = parse_verdict(raw or "")
        if parsed is None:
            verdict = {"status": "unparsed", "consistent": True, "blocked": False, "reason": "核验输出不可解析，按放行处理"}
        else:
            verdict = {
                **parsed,
                "status": "ok" if parsed["consistent"] else "mismatch",
                "blocked": False,
            }
            if not parsed["consistent"] and cfg.verify_mode == "enforce":
                verdict["blocked"] = True

    # 服务端复核：模型说一致，但工具事实缺必填槽 → 仍然拦截（只认工具事实）
    missing = tool.missing_required(args)
    if missing:
        verdict["blocked"] = True
        verdict["consistent"] = False
        verdict["status"] = "missing_slots"
        verdict["reason"] = f"缺少必填参数：{', '.join(missing)}"

    verdict["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
    rt.audit.append(
        "verify",
        tool=group,
        detail={
            "status": verdict.get("status"),
            "consistent": verdict.get("consistent"),
            "blocked": verdict.get("blocked"),
            "drift_type": verdict.get("drift_type", ""),
            "reason": verdict.get("reason", ""),
            "mode": cfg.verify_mode,
        },
        **base_audit,
    )
    patch: dict = {"verify_result": verdict}
    if verdict.get("blocked"):
        reason = str(verdict.get("reason") or "参数与用户原话可能不一致")
        patch["clarify_question"] = (
            f"执行前核验未通过：{reason} "
            f"如果你确实要「{tool.label}」，请直接回复确认或补充说明；如果只是询问方法，可以忽略这条。"
        )
        patch["status"] = "verify_blocked"
    return patch


def route_after_verify(state: GraphState) -> str:
    return "clarify" if (state.get("verify_result") or {}).get("blocked") else "hitl"
