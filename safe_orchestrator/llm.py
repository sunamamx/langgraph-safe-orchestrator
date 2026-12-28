"""LLM 抽象：一个极简的 ``complete(system, user, purpose)`` 协议 + OpenAI 兼容实现。

``purpose`` 取值：
- ``decide``：决策器调用（输出 Decision JSON）；
- ``verify``：执行前核验器调用（输出核验 JSON）。

测试与离线演示可以注入任意实现（见 ``demo/offline_llm.py`` 的规则规划器）。
"""
from __future__ import annotations

import os
from typing import Protocol, runtime_checkable


@runtime_checkable
class LLM(Protocol):
    async def complete(self, *, system: str, user: str, purpose: str) -> str:  # pragma: no cover - 协议
        ...


class OpenAICompatibleLLM:
    """任何 OpenAI Chat Completions 兼容端点（OpenAI / DeepSeek / 通义 / vLLM / Ollama ...）。

    环境变量：``ORCH_LLM_MODEL``（必填）、``ORCH_LLM_API_KEY``、``ORCH_LLM_BASE_URL``。
    """

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        base_url: str | None = None,
        temperature: float = 0.0,
        timeout: float = 30.0,
    ) -> None:
        try:
            import openai
        except ImportError as exc:  # pragma: no cover - 取决于可选依赖
            raise RuntimeError(
                "使用真实模型需要安装可选依赖：pip install 'langgraph-safe-orchestrator[openai]'"
            ) from exc
        resolved_key = api_key or os.getenv("ORCH_LLM_API_KEY") or "EMPTY"
        resolved_base = base_url or os.getenv("ORCH_LLM_BASE_URL") or None
        self._client = openai.AsyncOpenAI(api_key=resolved_key, base_url=resolved_base)
        self._model = model
        self._temperature = temperature
        self._timeout = timeout

    async def complete(self, *, system: str, user: str, purpose: str = "decide") -> str:
        response = await self._client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=self._temperature,
            timeout=self._timeout,
        )
        return response.choices[0].message.content or ""

    async def aclose(self) -> None:  # pragma: no cover - 依赖网络客户端
        await self._client.close()


def llm_from_env() -> OpenAICompatibleLLM:
    """按环境变量构造 OpenAI 兼容客户端。"""
    model = os.getenv("ORCH_LLM_MODEL")
    if not model:
        raise RuntimeError("缺少环境变量 ORCH_LLM_MODEL（例如 deepseek-chat / gpt-4o-mini）")
    return OpenAICompatibleLLM(
        model=model,
        api_key=os.getenv("ORCH_LLM_API_KEY"),
        base_url=os.getenv("ORCH_LLM_BASE_URL"),
    )
