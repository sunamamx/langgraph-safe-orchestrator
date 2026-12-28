"""节点共享的运行时依赖（工具注册表 / LLM / 配置 / 三类存储）。"""
from __future__ import annotations

from dataclasses import dataclass, field

from .config import OrchestratorConfig
from .llm import LLM
from .registry import ToolRegistry
from .stores import AuditStore, IdempotencyStore, SnapshotStore


@dataclass
class Runtime:
    registry: ToolRegistry
    llm: LLM
    config: OrchestratorConfig = field(default_factory=OrchestratorConfig)
    audit: AuditStore = field(default_factory=AuditStore)
    idempotency: IdempotencyStore = field(default_factory=IdempotencyStore)
    snapshots: SnapshotStore = field(default_factory=SnapshotStore)
