"""decide 节点：LLM-First 决策 + 契约校验 + 纠错重试 + 服务端缺槽重算 + 置信度门控。

流程：

1. 把「用户原话 + 身份 + 上一轮未完成事项（pending） + 工具目录」组成 JSON 交给模型，
   要求输出一个 Decision JSON；
2. ``contract.decision.parse_decision`` / ``validate_decision`` 做确定性校验；
   不合法就带错误清单让模型纠正（``config.max_corrections``），仍不合法则降级为诚实回复；
3. **服务端重算**：把 pending 槽位合并进本轮 args，按注册表重算真正缺失的必填槽——
   模型说「齐了」不算数；缺槽强制转追问，并保留 pending 供下一轮续接；
4. **置信度门控**：融合模型自报置信度、歧义声明、可选分类器信号、读写归属与缺槽数；
   - 只读：high / medium 放行（后面仍有权限、核验）；
   - 写操作：只有 high 放行（后面还有权限、核验、HITL、幂等）；medium 转确认式追问；
   - low 或求方法 / 闲聊类歧义：转诚实回复，不执行工具。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from ..contract.confidence import allows_tool, compute_effective_confidence
from ..contract.decision import (
    DECISION_VERSION,
    error_entry,
    parse_decision,
    validate_decision,
)
from ..runtime import Runtime
from ..state import GraphState

logger = logging.getLogger("safe_orchestrator.decide")

DECIDE_SYSTEM_PROMPT = """你是任务型 Agent 的决策器。根据用户输入和上下文，只输出一个 JSON 对象（Decision），不要解释、不要 markdown 代码块。

Decision 结构：
{"version": 1,
 "action": "tool | ask | reply | none",
 "confidence": 0.0~1.0,
 "ambiguity": "none | howto_question | identity_or_chat | missing_target | multi_candidate | unclear_intent",
 "tool": {"group": "工具名（必须来自目录）", "args": {}},
 "ask": {"missing": [{"name": "槽位名", "reason": "缺什么"}], "question": "要问的一句话"},
 "reply": "action=reply 时的直接回答",
 "claims": [{"type": "write_done | delete_done | value_submitted"}],
 "reason": "不超过 40 字的判断依据"}

规则：
1. 只能选目录里存在的工具；args 的键必须是该工具的槽位名，值用结构化值（整数用数字、布尔用 true/false、枚举取目录列出的值）。没有给的参数不要放键。
2. 缺必填参数（目录里 required=true）时用 action=ask，并用 tool.group（或把 intent 填成该工具名）指明属于哪个工具；ask.missing 只列真正缺的槽位，不许问已经知道的信息。
3. 直接回答问题、闲聊、解释方法用 action=reply（必须给 reply 文本）；拿不准用 action=none，不要猜。
4. 不得输出 skip_hitl / skip_verify / skip_snapshot / skip_idempotency / force_write 之类的字段——权限、确认卡、核验、幂等都由服务端判定，你跳不过去。
5. claims 只在本轮工具已经返回成功回执时才声明；本轮没有执行任何工具时不要声明写完成。
6. 上一轮未完成的事项见 pending：如果用户是在补充它缺的参数或明确确认继续，选择同一个工具并给出合并后的 args；如果用户换了话题就忽略 pending。
7. ambiguity 声明这句话的性质：语义明确填 none；求方法/规则填 howto_question（并 action=reply）；身份问句/闲聊填 identity_or_chat（并 action=reply）；没说清操作对象填 missing_target；多个候选填 multi_candidate；表达含糊填 unclear_intent。
8. confidence 是给你的把握（0~1）。服务端会融合缺槽事实与歧义类型重新分级：写操作只有 high 才可能被放行，medium/low 会被追问或拒绝。
9. 绝不编造不透明 ID（如笔记编号）；用户没给且上下文没有时留空，交给服务端追问。"""


async def _call_llm(
    llm: Any, *, system: str, user: str, purpose: str, timeout: float
) -> tuple[str | None, str]:
    """统一对外调用：超时 / 异常不抛出，返回 ``(raw | None, 错误类型)``。"""
    try:
        raw = await asyncio.wait_for(llm.complete(system=system, user=user, purpose=purpose), timeout=timeout)
        return str(raw or ""), ""
    except asyncio.TimeoutError:
        return None, "timeout"
    except Exception as exc:  # noqa: BLE001 - 任何模型异常都不许打断对话
        logger.warning("decide LLM call failed: %s", exc)
        return None, f"error:{type(exc).__name__}"


def _group_of(decision: dict, registry) -> str:
    """决策指向的工具名：``tool.group`` 优先，追问场景退回顶层 ``intent``。"""
    tool = decision.get("tool") if isinstance(decision.get("tool"), dict) else {}
    group = str(tool.get("group") or "").strip()
    if not group:
        intent = str(decision.get("intent") or "").strip()
        group = intent if intent in registry else ""
    return group


def _fmt_value(value: Any) -> str:
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _format_args_cn(tool, args: dict) -> str:
    if not args:
        return "无参数"
    slot_map = tool.slot_map()
    parts = []
    for key, value in args.items():
        slot = slot_map.get(key)
        label = slot.description if slot else key
        parts.append(f"{label}={_fmt_value(value)}")
    return "，".join(parts)


def _missing_question(tool, missing: list[str]) -> str:
    slot_map = tool.slot_map()
    labels = []
    for name in missing:
        slot = slot_map.get(name)
        labels.append(f"「{slot.description if slot else name}」")
    return f"执行「{tool.label}」还缺少：{'、'.join(labels)}。请补充后再试。"


def _confirm_question(tool, args: dict) -> str:
    return (
        f"我理解你是想「{tool.label}」（{_format_args_cn(tool, args)}），但把握不足，"
        "为避免误操作，请先确认：回复「确认」继续，或补充说明。"
    )


async def decide_node(state: GraphState, *, rt: Runtime) -> dict:
    started = time.perf_counter()
    cfg = rt.config
    text = str(state.get("user_text") or "").strip()
    principal = state.get("principal") or {}
    base_audit = {
        "trace_id": str(state.get("trace_id") or ""),
        "thread_id": str(state.get("thread_id") or ""),
        "user_id": str(principal.get("user_id") or ""),
    }
    pending_group = str(state.get("pending_group") or "")
    pending_slots = dict(state.get("pending_slots") or {})
    payload = {
        "user_text": text,
        "principal": {"user_id": principal.get("user_id", ""), "role": principal.get("role", "")},
        "pending": {"group": pending_group, "slots": pending_slots} if pending_group else None,
        "catalog": rt.registry.catalog(),
    }
    user_prompt = json.dumps(payload, ensure_ascii=False, indent=2)

    # ---- 1. 调模型 + 契约校验 + 纠错重试 ----
    raw, llm_err = await _call_llm(
        rt.llm, system=DECIDE_SYSTEM_PROMPT, user=user_prompt, purpose="decide", timeout=cfg.decide_timeout_s
    )
    corrections = 0
    errors: list[dict] = []
    normalized: dict | None = None
    while True:
        if raw is None:
            errors = [error_entry("LLM_ERROR", "$", f"模型调用失败：{llm_err}")]
            break
        obj, parse_err = parse_decision(raw)
        if obj is None:
            errors = [
                error_entry("INVALID_JSON", "$", f"输出不是合法 JSON 对象：{parse_err}", "只输出一个 JSON 对象")
            ]
        else:
            result = validate_decision(obj, registry=rt.registry)
            if result["ok"] and result["normalized"].get("action") == "ask":
                ask_group = _group_of(result["normalized"], rt.registry)
                ask_tool = rt.registry.get(ask_group) if ask_group else None
                ask_args = dict((result["normalized"].get("tool") or {}).get("args") or {})
                missing_set = set(ask_tool.missing_required(ask_args)) if ask_tool else set()
                result = validate_decision(obj, registry=rt.registry, missing_slots=missing_set)
            if result["ok"]:
                normalized = result["normalized"]
                errors = []
                break
            errors = result["errors"]
        if corrections >= cfg.max_corrections:
            break
        corrections += 1
        correction_prompt = (
            f"{user_prompt}\n\n"
            f"--- 上一次输出 ---\n{raw}\n\n"
            f"--- 校验错误（请全部修正）---\n{json.dumps(errors, ensure_ascii=False, indent=2)}\n\n"
            "请只输出修正后的一个 JSON 对象，不要 markdown 代码块或解释。"
        )
        raw, llm_err = await _call_llm(
            rt.llm,
            system=DECIDE_SYSTEM_PROMPT,
            user=correction_prompt,
            purpose="decide",
            timeout=cfg.decide_timeout_s,
        )

    # ---- 2. 始终拿不到合法 Decision：诚实兜底（不信任、不执行） ----
    if normalized is None:
        meta = {
            "status": "invalid_decision",
            "corrections": corrections,
            "errors": errors[:8],
            "effective": {},
            "llm_error": llm_err,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        }
        rt.audit.append(
            "decision_invalid",
            detail={"errors": errors[:5], "corrections": corrections},
            **base_audit,
        )
        return {
            "decision": {
                "version": DECISION_VERSION,
                "action": "none",
                "confidence": 0.0,
                "ambiguity": "unclear_intent",
                "claims": [],
                "reason": "invalid_decision",
            },
            "decision_meta": meta,
            "effective": {},
            "effective_action": "reply",
            "args": {},
            "clarify_question": "",
            "pending_group": "",
            "pending_slots": {},
            "status": "invalid_decision",
        }

    # ---- 3. 服务端重算缺槽 + 置信度门控 ----
    decision = normalized
    action = str(decision.get("action") or "none")
    effective_action = "reply"
    effective: dict = {}
    clarify_question = ""
    out_args: dict = {}
    group = ""
    status_tag = action if action in ("reply", "none") else "tool"
    next_pending_group = ""
    next_pending_slots: dict = {}

    if action in ("tool", "ask"):
        group = _group_of(decision, rt.registry)
        tool = rt.registry.get(group)
        raw_args = dict((decision.get("tool") or {}).get("args") or {})
        if pending_group and pending_group == group:
            merged = {**pending_slots, **raw_args}  # 新参数覆盖旧 pending，旧槽位保留
        else:
            merged = raw_args
        if tool is None:
            effective_action = "reply"
            status_tag = "invalid_decision"
        else:
            missing = tool.missing_required(merged)
            is_write = tool.is_write
            effective = compute_effective_confidence(
                llm_conf=float(decision.get("confidence") or 0.0),
                ambiguity=str(decision.get("ambiguity") or "none"),
                cls_label=str(state.get("cls_label") or "unknown"),
                cls_conf=float(state.get("cls_conf") or 0.0),
                cls_margin=float(state.get("cls_margin") or 0.0),
                target_group=group,
                missing_required_count=len(missing),
                is_write=is_write,
                cfg=cfg.confidence,
            )
            tier = str(effective.get("tier") or "low")
            if missing:
                # 闸门只认工具事实：服务端重算缺槽 → 强制追问（话术优先用模型的，但缺哪些槽由服务端定）
                model_question = ""
                if action == "ask":
                    model_question = str((decision.get("ask") or {}).get("question") or "").strip()
                effective_action = "clarify"
                clarify_question = model_question or _missing_question(tool, missing)
                next_pending_group, next_pending_slots = group, merged
                out_args = merged
                status_tag = "ask"
            elif allows_tool(tier, is_write=is_write):
                effective_action = "tool"
                out_args = merged
                next_pending_group, next_pending_slots = group, merged
                status_tag = "tool"
            elif is_write and tier == "medium":
                # 写操作 medium：不静默执行，转确认式追问，保留 pending 等用户确认
                effective_action = "clarify"
                clarify_question = _confirm_question(tool, merged)
                next_pending_group, next_pending_slots = group, merged
                out_args = merged
                status_tag = "medium_write_clarify"
            else:
                effective_action = "reply"
                next_pending_group, next_pending_slots = group, merged
                out_args = merged
                status_tag = "low_confidence"
    elif action == "reply":
        effective_action = "reply"
        status_tag = "reply"
    else:
        effective_action = "reply"
        status_tag = "none"

    meta = {
        "status": status_tag,
        "corrections": corrections,
        "errors": [],
        "effective": effective,
        "llm_error": llm_err,
        "latency_ms": round((time.perf_counter() - started) * 1000, 1),
    }
    rt.audit.append(
        "decision",
        tool=group,
        detail={
            "action": effective_action,
            "status": status_tag,
            "tier": effective.get("tier", ""),
            "score": effective.get("score"),
            "ambiguity": decision.get("ambiguity", "none"),
            "llm_conf": decision.get("confidence"),
            "corrections": corrections,
            "args": out_args,
        },
        **base_audit,
    )
    return {
        "decision": decision,
        "decision_meta": meta,
        "effective": effective,
        "effective_action": effective_action,
        "args": out_args,
        "clarify_question": clarify_question,
        "pending_group": next_pending_group,
        "pending_slots": next_pending_slots,
        "status": status_tag,
    }
