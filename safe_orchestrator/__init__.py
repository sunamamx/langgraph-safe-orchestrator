"""langgraph-safe-orchestrator：安全优先的 LangGraph Agent 编排模板。

核心设计一句话：**识别可以错，闸门不能错；闸门只认工具事实，不认模型说法。**

主链路（见 graph.py）：

    START → decide →（clarify | reply | auth）→ auth →（reply | risk）→ risk
          → verify →（clarify | hitl）→ hitl →（reply | execute）→ execute → reply → END

快速开始：

    from safe_orchestrator import Orchestrator, OrchestratorConfig, Slot, Tool, ToolRegistry, ToolResult

    registry = ToolRegistry([
        Tool(name="list_notes", description="列出笔记", func=list_notes, scope="notes:read"),
    ])
    orch = Orchestrator(registry=registry, llm=your_llm)
    result = await orch.chat(principal={"user_id": "u1", "role": "boss", "scopes": ["*"]},
                             thread_id="t1", text="列出笔记")
    print(result.texts[0], result.status)
"""
from __future__ import annotations

from .config import OrchestratorConfig
from .graph import Orchestrator, TurnResult
from .registry import Slot, Tool, ToolRegistry, ToolResult, tool_group
from .runtime import Runtime
from .stores import AuditStore, IdempotencyStore, SnapshotStore

__version__ = "0.1.0"

__all__ = [
    "AuditStore",
    "IdempotencyStore",
    "Orchestrator",
    "OrchestratorConfig",
    "Runtime",
    "Slot",
    "SnapshotStore",
    "Tool",
    "ToolRegistry",
    "ToolResult",
    "TurnResult",
    "tool_group",
    "__version__",
]
