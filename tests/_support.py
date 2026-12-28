"""测试辅助：可编程 LLM 桩、演示主体与 Demo 编排器工厂。"""
from __future__ import annotations

import json

from safe_orchestrator import Orchestrator, OrchestratorConfig
from safe_orchestrator.demo.notes import NoteStore, build_demo_registry
from safe_orchestrator.demo.offline_llm import RuleBasedLLM

BOSS = {"user_id": "u-boss", "role": "boss", "scopes": ["notes:read", "notes:write", "notes:delete"]}
STAFF = {"user_id": "u-staff", "role": "staff", "scopes": ["notes:read", "notes:write"]}


class FunctionLLM:
    """按 ``handler(system, user, purpose)`` 生成回复的可编程 LLM 桩。

    - handler 返回 str 直接使用；返回 dict 自动序列化为 JSON；返回 Exception 则抛出；
    - 记录所有调用到 ``self.calls``，便于断言调用顺序与纠错提示词内容。
    """

    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[dict] = []

    async def complete(self, *, system: str, user: str, purpose: str = "decide") -> str:
        self.calls.append({"system": system, "user": user, "purpose": purpose})
        result = self.handler(system=system, user=user, purpose=purpose)
        if isinstance(result, Exception):
            raise result
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False)


class DelegateLLM:
    """decide 走规则规划器，verify 走自定义行为（用于测试核验异常 / 失败放行）。"""

    def __init__(self, verify_handler) -> None:
        self._rule = RuleBasedLLM()
        self._verify_handler = verify_handler
        self.calls: list[dict] = []

    async def complete(self, *, system: str, user: str, purpose: str = "decide") -> str:
        self.calls.append({"system": system, "user": user, "purpose": purpose})
        if purpose == "verify":
            result = self._verify_handler(system=system, user=user, purpose=purpose)
            if isinstance(result, Exception):
                raise result
            if isinstance(result, str):
                return result
            return json.dumps(result, ensure_ascii=False)
        return await self._rule.complete(system=system, user=user, purpose=purpose)


def make_orchestrator(
    llm=None,
    config: OrchestratorConfig | None = None,
    *,
    seed: bool = True,
) -> tuple[Orchestrator, NoteStore]:
    registry, store = build_demo_registry(NoteStore(seed=seed))
    orch = Orchestrator(registry=registry, llm=llm or RuleBasedLLM(), config=config)
    return orch, store


def decision_tool(group: str, args: dict | None = None, *, confidence: float = 0.95, ambiguity: str = "none") -> dict:
    return {
        "version": 1,
        "action": "tool",
        "tool": {"group": group, "args": args or {}},
        "confidence": confidence,
        "ambiguity": ambiguity,
        "reason": "test",
    }


VERIFY_OK = {"consistent": True, "drift_type": "none", "reason": "用户原话就是指令。"}
