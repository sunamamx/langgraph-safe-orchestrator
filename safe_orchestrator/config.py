"""编排器配置。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from .contract.confidence import ConfidenceConfig

# 确认 / 取消词表（命中后才把用户输入当作确认卡应答；大小写不敏感）
DEFAULT_CONFIRM_WORDS: frozenset[str] = frozenset(
    {"确认", "确定", "是", "是的", "好", "好的", "可以", "继续", "执行", "confirm", "yes", "y", "ok"}
)
DEFAULT_CANCEL_WORDS: frozenset[str] = frozenset(
    {"取消", "不", "不用", "算了", "不要", "否", "cancel", "no", "n", "abort"}
)


@dataclass
class OrchestratorConfig:
    """编排器行为配置。

    Attributes:
        confidence: 置信度融合阈值与权重。
        max_corrections: Decision 校验不通过时，带错误清单要求模型纠正的最大轮数。
        verify_mode: 执行前核验模式：off（关闭）/ shadow（只记录不拦截）/ enforce（不通过转追问）。
        verify_writes_only: 是否只对写操作做执行前核验。
        verify_timeout_s: 核验模型调用超时（超时 = 放行，fail-open）。
        decide_timeout_s: 决策模型调用超时（超时 = 降级为诚实回复，fail-closed）。
        confirm_words / cancel_words: 确认卡应答词表。
        undo_hint: 可撤销写操作回执末尾附带的提示。
    """

    confidence: ConfidenceConfig = field(default_factory=ConfidenceConfig)
    max_corrections: int = 1
    verify_mode: Literal["off", "shadow", "enforce"] = "enforce"
    verify_writes_only: bool = True
    verify_timeout_s: float = 8.0
    decide_timeout_s: float = 30.0
    confirm_words: frozenset[str] = DEFAULT_CONFIRM_WORDS
    cancel_words: frozenset[str] = DEFAULT_CANCEL_WORDS
    undo_hint: str = "输入 /undo 可撤销本次操作。"
