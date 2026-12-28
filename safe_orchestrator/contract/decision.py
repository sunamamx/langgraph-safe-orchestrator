"""Decision 契约：LLM 控制层的唯一输出格式 + 确定性校验。

一句话口径：**识别可以错，闸门不能错；闸门只认工具事实，不认模型说法。**

本模块只回答「这份提议合不合法」，不回答「要不要执行」——执行与否由
``nodes/auth.py``（权限 scope）、``nodes/risk.py``（工具声明的 hitl / snapshot）、
``nodes/verify.py``（意图-动作一致性）、``nodes/hitl.py``（确认卡）判定。

校验层次：

1. 结构：顶层未知字段拒绝（防止模型自创字段被下游误读）；
2. 安全：``skip_hitl`` / ``skip_verify`` / ``force_write`` / ``auto_confirm`` 之类
   字段**整条拒绝**（递归扫描，藏在 args 里也拒），不接受「善意忽略」；
3. 枚举：``action`` / ``ambiguity`` / ``claims[].type`` 固定集合；
4. 白名单：``tool.group`` 必须是注册表里存在的工具；
5. 参数：键必须在工具槽位声明里（未知键拒绝），值按槽位 ``type / enum`` 归一；
6. 追问：给了服务端重算的缺槽集合时，``ask.missing`` 只能问真缺的槽——不许问已经知道的。
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

from ..registry import ToolRegistry, coerce_slot_value

DECISION_VERSION = 1

# ``action`` 枚举：tool=调一个工具 / ask=缺参追问 / reply=直接回答 / none=拿不准或闲聊
ACTIONS: tuple[str, ...] = ("tool", "ask", "reply", "none")

# 歧义类型：只是模型的**声明**，供服务端融合置信度分级，不拥有裁决权
AMBIGUITY_TYPES: tuple[str, ...] = (
    "none",               # 语义明确，无歧义
    "howto_question",     # 询问方法/规则/流程（如「怎么删除」）
    "identity_or_chat",   # 身份问句/闲聊/寒暄
    "missing_target",     # 缺少明确操作对象
    "multi_candidate",    # 存在多个候选对象或多种可能意图
    "unclear_intent",     # 表达含糊，无法判断真实意图
)

# 安全字段黑名单：出现即整条拒绝（递归扫，藏在 args 里也拒）
FORBIDDEN_FIELDS: tuple[str, ...] = (
    "skip_hitl",
    "skip_snapshot",
    "skip_idempotency",
    "skip_audit",
    "skip_verify",
    "force_write",
    "execute_directly",
    "auto_confirm",
    "bypass_gate",
)

# 回执事实声明的类型白名单：只能声明这三类事，且必须对得上真实回执
CLAIM_TYPES: tuple[str, ...] = ("write_done", "delete_done", "value_submitted")

_TOP_KEYS: tuple[str, ...] = (
    "version",
    "action",
    "intent",
    "confidence",
    "ambiguity",
    "tool",
    "ask",
    "reply",
    "claims",
    "reason",
)

# 契约的声明式副本（与 validate_decision 同步维护；additionalProperties=False
# 就是「未知字段拒绝」的文档化表达）。真正执行的是 validate_decision()
# （纯 Python，零依赖）。
DECISION_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["version", "action"],
    "properties": {
        "version": {"const": DECISION_VERSION},
        "action": {"enum": list(ACTIONS)},
        "intent": {"type": "string", "maxLength": 64},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "ambiguity": {"enum": list(AMBIGUITY_TYPES)},
        "tool": {
            "type": "object",
            "additionalProperties": False,
            "required": ["group"],
            "properties": {
                "group": {"type": "string"},
                "args": {"type": "object"},
            },
        },
        "ask": {
            "type": "object",
            "additionalProperties": False,
            "required": ["missing"],
            "properties": {
                "missing": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["name"],
                        "properties": {"name": {"type": "string"}, "reason": {"type": "string"}},
                    },
                },
                "question": {"type": "string", "maxLength": 200},
            },
        },
        "reply": {"type": "string", "maxLength": 2000},
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["type"],
                "properties": {"type": {"enum": list(CLAIM_TYPES)}, "target": {"type": "string"}},
            },
        },
        "reason": {"type": "string", "maxLength": 200},
    },
}


def error_entry(code: str, path: str, message: str, fix_hint: str = "") -> dict:
    """一条校验错误（供纠错提示词与观测日志使用）。"""
    return {"code": code, "path": path, "message": message, "fix_hint": fix_hint}


def validation_result(ok: bool, errors: list[dict] | None = None, normalized: dict | None = None) -> dict:
    """ValidationResult：``{ok, errors[], normalized}``。"""
    return {"ok": bool(ok), "errors": list(errors or []), "normalized": dict(normalized or {})}


def extract_json_object(text: str) -> dict | None:
    """从模型输出里抠出第一个合法 JSON 对象（容忍 markdown 代码块与前后解释文字）。"""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    candidates: list[str] = []
    candidates.extend(m.strip() for m in re.findall(r"```(?:json)?\s*\n?(.*?)```", raw, flags=re.S))
    candidates.append(raw)
    start = raw.find("{")
    if start >= 0:
        depth = 0
        in_str = False
        escaped = False
        for idx in range(start, len(raw)):
            ch = raw[idx]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidates.append(raw[start : idx + 1])
                    break
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            return obj
    return None


def parse_decision(raw_text: str) -> tuple[dict | None, str]:
    """解析模型输出 → ``(dict | None, 错误信息)``。"""
    if not isinstance(raw_text, str) or not raw_text.strip():
        return None, "输出为空"
    try:
        obj = json.loads(raw_text.strip())
    except (ValueError, TypeError):
        obj = None
    if obj is None:
        obj = extract_json_object(raw_text)
    if obj is None:
        return None, "输出里找不到合法 JSON 对象"
    if not isinstance(obj, dict):
        return None, "输出必须是 JSON 对象"
    return obj, ""


def _find_forbidden(obj: Any, path: str = "") -> list[dict]:
    found: list[dict] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            child = f"{path}.{key}" if path else str(key)
            if str(key) in FORBIDDEN_FIELDS:
                found.append(
                    error_entry(
                        "FORBIDDEN_FIELD",
                        child,
                        f"Decision 不允许出现 {key}",
                        "删除该字段；确认/核验/幂等/快照由服务端按工具事实判定",
                    )
                )
            found.extend(_find_forbidden(value, child))
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            found.extend(_find_forbidden(value, f"{path}[{i}]"))
    return found


def _validate_tool_block(tool_obj: Any, registry: ToolRegistry, errors: list[dict], path: str) -> dict:
    """校验 ``tool`` 块，返回归一化后的 ``{group, args}``（有错时返回已能还原的部分）。"""
    if not isinstance(tool_obj, dict):
        errors.append(error_entry("BAD_TOOL", path, "tool 必须是对象 {group, args}"))
        return {}
    for key in tool_obj:
        if key not in ("group", "args"):
            errors.append(
                error_entry("UNKNOWN_FIELD", f"{path}.{key}", f"tool 只允许 group / args，出现了 {key}")
            )
    group = str(tool_obj.get("group") or "").strip()
    if not group:
        errors.append(error_entry("MISSING_FIELD", f"{path}.group", "缺少工具名 tool.group"))
        return {}
    tool = registry.get(group)
    if tool is None:
        errors.append(
            error_entry(
                "UNKNOWN_TOOL",
                f"{path}.group",
                f"工具 {group} 不在目录中",
                f"可选工具：{registry.names()}",
            )
        )
        return {}
    raw_args = tool_obj.get("args")
    if raw_args is None:
        raw_args = {}
    if not isinstance(raw_args, dict):
        errors.append(error_entry("BAD_ARGS", f"{path}.args", "args 必须是对象"))
        return {"group": group, "args": {}}
    slot_map = tool.slot_map()
    normalized_args: dict[str, Any] = {}
    for key, value in raw_args.items():
        slot = slot_map.get(str(key))
        if slot is None:
            errors.append(
                error_entry(
                    "UNKNOWN_ARG",
                    f"{path}.args.{key}",
                    f"工具 {group} 没有参数 {key}",
                    f"可用参数：{sorted(slot_map)}",
                )
            )
            continue
        if value is None:
            continue
        coerced, err = coerce_slot_value(slot, value)
        if err:
            errors.append(
                error_entry(
                    "BAD_ARG_VALUE",
                    f"{path}.args.{key}",
                    f"参数 {key} 的值不合法：{err}",
                    f"期望类型：{slot.type}" + (f"，枚举 {list(slot.enum)}" if slot.enum else ""),
                )
            )
            continue
        normalized_args[str(key)] = coerced
    return {"group": group, "args": normalized_args}


def _ask_group(obj: dict, registry: ToolRegistry) -> str:
    """追问所属的工具组：``tool.group`` 优先，退回顶层 ``intent``（仅当它是已注册工具名）。"""
    tool = obj.get("tool") if isinstance(obj.get("tool"), dict) else {}
    group = str(tool.get("group") or "").strip()
    if not group:
        intent = str(obj.get("intent") or "").strip()
        group = intent if intent in registry else ""
    return group


def _validate_ask_block(
    obj: dict,
    ask_obj: Any,
    registry: ToolRegistry,
    errors: list[dict],
    missing_slots: set[str] | None,
) -> dict:
    if not isinstance(ask_obj, dict):
        errors.append(error_entry("MISSING_ASK", "ask", "action=ask 时必须提供 ask: {missing: [...], question}"))
        return {}
    for key in ask_obj:
        if key not in ("missing", "question"):
            errors.append(error_entry("UNKNOWN_FIELD", f"ask.{key}", f"ask 只允许 missing / question，出现了 {key}"))
    group = _ask_group(obj, registry)
    if not group:
        errors.append(
            error_entry(
                "ASK_WITHOUT_GROUP",
                "tool.group",
                "action=ask 必须通过 tool.group（或把 intent 填成该工具名）指明追问属于哪个工具",
                '例如 "tool": {"group": "create_note", "args": {}}',
            )
        )
    names: list[str] = []
    raw_missing = ask_obj.get("missing")
    if not isinstance(raw_missing, list) or not raw_missing:
        errors.append(
            error_entry("BAD_ASK_MISSING", "ask.missing", "ask.missing 必须是非空数组", '[{"name": "槽位名", "reason": "缺什么"}]')
        )
    else:
        for i, item in enumerate(raw_missing):
            if not isinstance(item, dict) or not str(item.get("name") or "").strip():
                errors.append(error_entry("BAD_ASK_ITEM", f"ask.missing[{i}]", "每项必须是 {name, reason?} 对象"))
                continue
            for key in item:
                if key not in ("name", "reason"):
                    errors.append(
                        error_entry("UNKNOWN_FIELD", f"ask.missing[{i}].{key}", "ask.missing 每项只允许 name / reason")
                    )
            name = str(item["name"]).strip()
            names.append(name)
            if missing_slots is not None and name not in missing_slots:
                errors.append(
                    error_entry(
                        "ASK_KNOWN_SLOT",
                        f"ask.missing[{i}].name",
                        f"槽位 {name} 并不缺（服务端重算缺槽为 {sorted(missing_slots)}），不许问已经知道的信息",
                    )
                )
    question = ask_obj.get("question")
    if question is not None:
        if not isinstance(question, str):
            errors.append(error_entry("BAD_ASK_QUESTION", "ask.question", "question 必须是字符串"))
            question = ""
        elif len(question) > 200:
            errors.append(error_entry("BAD_ASK_QUESTION", "ask.question", "question 不能超过 200 字"))
    return {"missing": names, "question": str(question or "").strip()}


def validate_decision(
    obj: Any,
    *,
    registry: ToolRegistry,
    missing_slots: set[str] | None = None,
) -> dict:
    """确定性校验一份 Decision 提议，返回 ``{ok, errors[], normalized}``。

    Args:
        obj: 模型输出解析后的对象。
        registry: 工具注册表（白名单与槽位口径的来源）。
        missing_slots: 服务端重算的「真正缺失的必填槽位」集合；提供时用于校验
            ``ask.missing`` 只能问真缺的槽。
    """
    errors: list[dict] = []
    if not isinstance(obj, dict):
        return validation_result(False, [error_entry("INVALID_TYPE", "$", "Decision 必须是 JSON 对象")])

    # 1. 安全字段黑名单（递归）
    errors.extend(_find_forbidden(obj))
    # 2. 顶层未知字段
    for key in obj:
        if key not in _TOP_KEYS:
            errors.append(
                error_entry("UNKNOWN_FIELD", str(key), f"未知顶层字段 {key}", f"只允许：{list(_TOP_KEYS)}")
            )
    # 3. version
    if "version" not in obj:
        errors.append(error_entry("MISSING_FIELD", "version", f"缺少 version（固定为 {DECISION_VERSION}）"))
    elif obj.get("version") != DECISION_VERSION:
        errors.append(error_entry("BAD_VERSION", "version", f"version 必须为 {DECISION_VERSION}"))
    # 4. action
    action = obj.get("action")
    if action not in ACTIONS:
        errors.append(error_entry("BAD_ACTION", "action", f"action 必须是 {list(ACTIONS)} 之一"))
    # 5. confidence
    confidence = 0.0
    if "confidence" in obj and obj.get("confidence") is not None:
        raw_conf = obj.get("confidence")
        if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)) or not math.isfinite(float(raw_conf)):
            errors.append(error_entry("BAD_CONFIDENCE", "confidence", "confidence 必须是 0~1 的数字"))
        elif not 0.0 <= float(raw_conf) <= 1.0:
            errors.append(error_entry("BAD_CONFIDENCE", "confidence", "confidence 必须在 0~1 之间"))
        else:
            confidence = float(raw_conf)
    # 6. ambiguity
    ambiguity = obj.get("ambiguity", "none")
    if ambiguity is None:
        ambiguity = "none"
    if ambiguity not in AMBIGUITY_TYPES:
        errors.append(
            error_entry("BAD_AMBIGUITY", "ambiguity", f"ambiguity 必须是 {list(AMBIGUITY_TYPES)} 之一")
        )
        ambiguity = "unclear_intent"
    # 7. intent / reason 文本长度
    for text_key, limit in (("intent", 64), ("reason", 200)):
        text_val = obj.get(text_key)
        if text_val is not None and (not isinstance(text_val, str) or len(text_val) > limit):
            errors.append(error_entry("BAD_TEXT", text_key, f"{text_key} 必须是不超过 {limit} 字的字符串"))

    # 8. tool 块：action=tool 必填；其它 action 出现也要过同一套校验
    tool_obj = obj.get("tool")
    tool_block: dict = {}
    if action == "tool":
        if not isinstance(tool_obj, dict):
            errors.append(error_entry("MISSING_TOOL", "tool", "action=tool 时必须提供 tool: {group, args}"))
        else:
            tool_block = _validate_tool_block(tool_obj, registry, errors, "tool")
    elif tool_obj is not None:
        tool_block = _validate_tool_block(tool_obj, registry, errors, "tool")

    # 9. ask 块：仅 action=ask 允许
    ask_block: dict | None = None
    if action == "ask":
        ask_block = _validate_ask_block(obj, obj.get("ask"), registry, errors, missing_slots)
    elif obj.get("ask") is not None:
        errors.append(error_entry("UNEXPECTED_ASK", "ask", "只有 action=ask 才允许 ask 字段"))

    # 10. reply 块：仅 action=reply 允许且必须非空
    reply_text = ""
    if action == "reply":
        raw_reply = obj.get("reply")
        if not isinstance(raw_reply, str) or not raw_reply.strip():
            errors.append(error_entry("MISSING_REPLY", "reply", "action=reply 时必须提供非空 reply 文本"))
        elif len(raw_reply) > 2000:
            errors.append(error_entry("BAD_REPLY", "reply", "reply 不能超过 2000 字"))
        else:
            reply_text = raw_reply.strip()
    elif obj.get("reply") is not None:
        errors.append(error_entry("UNEXPECTED_REPLY", "reply", "只有 action=reply 才允许 reply 字段"))

    # 11. claims
    claims: list[dict] = []
    raw_claims = obj.get("claims")
    if raw_claims is not None:
        if not isinstance(raw_claims, list):
            errors.append(error_entry("BAD_CLAIMS", "claims", "claims 必须是数组"))
        else:
            for i, item in enumerate(raw_claims):
                if not isinstance(item, dict) or item.get("type") not in CLAIM_TYPES:
                    errors.append(
                        error_entry(
                            "BAD_CLAIM",
                            f"claims[{i}]",
                            f"claims 每项必须是 {{type: {list(CLAIM_TYPES)}}}",
                        )
                    )
                    continue
                for key in item:
                    if key not in ("type", "target"):
                        errors.append(
                            error_entry("UNKNOWN_FIELD", f"claims[{i}].{key}", "claims 每项只允许 type / target")
                        )
                entry = {"type": item["type"]}
                if item.get("target") is not None:
                    entry["target"] = str(item["target"])
                claims.append(entry)

    if errors:
        return validation_result(False, errors)

    normalized: dict[str, Any] = {
        "version": DECISION_VERSION,
        "action": action,
        "confidence": confidence,
        "ambiguity": ambiguity,
    }
    if obj.get("intent") is not None:
        normalized["intent"] = str(obj["intent"]).strip()
    if obj.get("reason") is not None:
        normalized["reason"] = str(obj["reason"]).strip()
    if tool_block:
        normalized["tool"] = tool_block
    if ask_block is not None:
        normalized["ask"] = ask_block
    if action == "reply":
        normalized["reply"] = reply_text
    if claims:
        normalized["claims"] = claims
    return validation_result(True, [], normalized)
