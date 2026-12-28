"""多维置信度融合：服务端有效置信度（Effective Confidence）+ 分级。

**为什么不直接使用模型自报的浮点分**：不同模型的口头置信度普遍过度自信且不可
标定。这里由 4 类**可观测信号**在服务端融合成有效置信度：

1. ``llm_conf``：Decision 里的 ``confidence``（裁剪到 [0, 1]）；
2. ``ambiguity``：Decision 声明的歧义类型（只作声明，不拥有裁决权）；
3. ``cls_label / cls_conf / cls_margin``：可选的外部意图分类器召回结果
   （未接入或不可用时权重自动归零，不惩罚）；
4. ``missing_required_count`` + ``is_write``：服务端按工具注册表重算的真实缺槽数
   与读写归属（不认模型自述）。

纯函数、零外部依赖、零 IO：便于离线单测与黄金集回放。

硬规则（宁严勿松）：
- 求方法 / 身份闲聊 → 强制 ``low``（只能走普通回复，不能进工具）；
- ``missing_target / multi_candidate / unclear_intent`` → 最高 ``medium``；
- 写操作有缺槽 → 最高 ``medium``（只能追问，不许直接判 high 执行）；
- 写操作阈值高于只读（默认 0.85 vs 0.75），且 ``allows_tool`` 要求写操作必须 high。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

# 直接判普通回复的歧义类型（求方法 / 身份闲聊）
_REPLY_AMBIGUITY: tuple[str, ...] = ("howto_question", "identity_or_chat")
# 语义含糊：最高只能到 medium
_VAGUE_AMBIGUITY: tuple[str, ...] = ("missing_target", "multi_candidate", "unclear_intent")


@dataclass(frozen=True)
class ConfidenceConfig:
    """读写分离的分级阈值与融合权重（安全缺省）。"""

    read_high: float = 0.75
    read_medium: float = 0.45
    write_high: float = 0.85
    write_medium: float = 0.55
    cls_weight: float = 0.30
    cls_conflict_penalty: float = 0.15
    cls_conflict_min_conf: float = 0.80
    cls_margin_min: float = 0.15


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _number(value: object, default: float = 0.0) -> float:
    """把任意输入洗成有限浮点（NaN/inf/字符串一律退默认值）。"""
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if num != num or num in (float("inf"), float("-inf")):
        return default
    return num


def _merged_cfg(cfg: ConfidenceConfig | dict | None) -> dict:
    merged = asdict(ConfidenceConfig())
    if isinstance(cfg, ConfidenceConfig):
        merged.update(asdict(cfg))
    elif isinstance(cfg, dict):
        merged.update({k: v for k, v in cfg.items() if v is not None and k in merged})
    return merged


def thresholds(*, is_write: bool, cfg: ConfidenceConfig | dict | None = None) -> dict:
    """读写分离的分级阈值（配置缺项按安全缺省补齐）。"""
    merged = _merged_cfg(cfg)
    if is_write:
        return {
            "high": _number(merged.get("write_high"), ConfidenceConfig.write_high),
            "medium": _number(merged.get("write_medium"), ConfidenceConfig.write_medium),
        }
    return {
        "high": _number(merged.get("read_high"), ConfidenceConfig.read_high),
        "medium": _number(merged.get("read_medium"), ConfidenceConfig.read_medium),
    }


def compute_effective_confidence(
    *,
    llm_conf: float,
    ambiguity: str = "none",
    cls_label: str = "unknown",
    cls_conf: float = 0.0,
    cls_margin: float = 0.0,
    target_group: str = "",
    missing_required_count: int = 0,
    is_write: bool = False,
    cfg: ConfidenceConfig | dict | None = None,
) -> dict:
    """融合有效置信度 → ``{score, tier, reasons, thresholds, ...}``。

    确定性、可解释、可离线标定：同样的输入永远得到同样的分级与理由列表。
    """
    merged = _merged_cfg(cfg)

    reasons: list[str] = []
    base = _clamp(_number(llm_conf, 0.0))
    score = base
    amb = str(ambiguity or "none").strip()
    if amb not in ("none",) + _REPLY_AMBIGUITY + _VAGUE_AMBIGUITY:
        amb = "unclear_intent"

    # ---- 1. 基础分：外部意图分类器有效才参与融合，未就绪时权重自动归零 ----
    label = str(cls_label or "unknown").strip()
    conf = _clamp(cls_conf)
    cls_ready = label not in ("", "unknown", "oos") and conf > 0
    target = str(target_group or "").strip()
    weight = _clamp(merged.get("cls_weight", ConfidenceConfig.cls_weight))
    margin = _number(cls_margin, 0.0)

    if cls_ready and margin < _number(merged.get("cls_margin_min"), ConfidenceConfig.cls_margin_min):
        # 分类器自己都分不清（top1-top2 很近）：不加分不扣分，以 llm_conf 为准。
        # 必须先于同向/冲突判定——边界模糊的「一致」只是巧合。
        reasons.append("cls_borderline")
    elif cls_ready and target and label == target:
        score = (1.0 - weight) * base + weight * conf
        reasons.append("cls_agree")
    elif (
        cls_ready
        and target
        and label != target
        and not is_write
        and conf >= _number(merged.get("cls_conflict_min_conf"), ConfidenceConfig.cls_conflict_min_conf)
    ):
        score = base - _number(merged.get("cls_conflict_penalty"), ConfidenceConfig.cls_conflict_penalty)
        reasons.append("cls_conflict")
    elif cls_ready and is_write and target:
        # 分类器标签空间通常只覆盖读意图：写操作与标签不一致是常态，不扣分
        # （写操作安全由更高阈值 + HITL + 幂等 + 确认卡兜底）。
        reasons.append("cls_write_unmapped")
    elif not cls_ready:
        reasons.append("cls_unavailable")
    score = _clamp(score)

    # ---- 2. 分级（读写分离阈值） ----
    th = thresholds(is_write=is_write, cfg=merged)
    if amb in _REPLY_AMBIGUITY:
        tier = "low"
        reasons.append(f"ambiguity:{amb}")
    elif score >= th["high"]:
        tier = "high"
    elif score >= th["medium"]:
        tier = "medium"
    else:
        tier = "low"

    # ---- 3. 硬降级修正 ----
    if amb in _VAGUE_AMBIGUITY and tier == "high":
        tier = "medium"
        reasons.append(f"ambiguity_cap:{amb}")
    if is_write and int(missing_required_count or 0) > 0 and tier == "high":
        tier = "medium"
        reasons.append("missing_required")

    return {
        "score": round(score, 4),
        "tier": tier,
        "reasons": reasons,
        "thresholds": {"high": th["high"], "medium": th["medium"]},
        "is_write": bool(is_write),
        "ambiguity": amb,
        "missing_required": int(missing_required_count or 0),
    }


def allows_tool(tier: str, *, is_write: bool) -> bool:
    """二维决策矩阵：这个 tier 是否允许进入执行链路。

    - 只读：high 直通；medium 进核验后执行；low 只能追问 / 诚实回复；
    - 写：只有 high 才允许进入执行（且后面仍有权限、核验、HITL、幂等）；
      medium / low 一律不许静默发写请求。
    """
    level = str(tier or "low")
    if is_write:
        return level == "high"
    return level in ("high", "medium")
