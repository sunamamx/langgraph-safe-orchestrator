"""交互式 CLI 演示。

用法::

    python -m safe_orchestrator.cli --role boss           # 交互模式（离线规则规划器）
    python -m safe_orchestrator.cli --role staff          # 员工角色（无删除权限，可观察越权拒绝）
    python -m safe_orchestrator.cli --demo                # 跑内置演示脚本
    python -m safe_orchestrator.cli --llm openai          # 接真实模型（需 ORCH_LLM_* 环境变量）

对话中的特殊命令：``/undo`` 撤销上一次写操作，``/audit`` 查看最近审计，``/quit`` 退出。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from .demo.notes import build_demo_registry
from .demo.offline_llm import RuleBasedLLM
from .graph import Orchestrator, TurnResult
from .llm import llm_from_env

# 演示权限：boss 拥有全部笔记权限；staff 没有 notes:delete（删除会被权限闸门拒绝）
ROLE_SCOPES: dict[str, set[str]] = {
    "boss": {"notes:read", "notes:write", "notes:delete"},
    "staff": {"notes:read", "notes:write"},
}

# 内置演示脚本：覆盖只读、写回执、执行前核验拦截、HITL 确认/取消、撤销、缺槽追问、续接全流程
DEMO_SCRIPT: list[str] = [
    "列出笔记",
    "新建笔记 买菜 牛奶、鸡蛋",
    "怎么删除笔记 n1",
    "确认",
    "确认",
    "/undo",
    "新建笔记",
    "读书计划",
    "修改笔记 n2 标题为 周会纪要（修订）",
    "取消",
    "/audit",
]


def principal_for(role: str) -> dict:
    return {"user_id": f"demo-{role}", "role": role, "scopes": sorted(ROLE_SCOPES.get(role, set()))}


def _print_result(result: TurnResult) -> None:
    for text in result.texts:
        print(f"\n助手> {text}")
    if result.status:
        print(f"（状态：{result.status}）")


def _print_audit(entries: list[dict]) -> None:
    if not entries:
        print("（暂无审计记录）")
        return
    for entry in entries[-20:]:
        detail = json.dumps(entry.get("detail") or {}, ensure_ascii=False)
        if len(detail) > 160:
            detail = detail[:160] + "…"
        print(f"  - {entry.get('event')} | tool={entry.get('tool') or '-'} | {detail}")


async def _handle_line(orch: Orchestrator, principal: dict, thread_id: str, line: str) -> None:
    if line == "/undo":
        _print_result(await orch.undo(principal=principal, thread_id=thread_id))
        return
    if line == "/audit":
        _print_audit(orch.audit_entries(thread_id=thread_id))
        return
    _print_result(await orch.chat(principal=principal, thread_id=thread_id, text=line))


async def _run(args: argparse.Namespace) -> int:
    registry, _store = build_demo_registry()
    llm = llm_from_env() if args.llm == "openai" else RuleBasedLLM()
    orch = Orchestrator(registry=registry, llm=llm)
    principal = principal_for(args.role)
    thread_id = f"cli-{args.role}"
    try:
        if args.demo:
            print(f"=== 演示脚本（角色：{args.role}）===")
            for line in DEMO_SCRIPT:
                print(f"\n用户> {line}")
                await _handle_line(orch, principal, thread_id, line)
            return 0
        print("langgraph-safe-orchestrator 演示（离线规则规划器 + 示例笔记域）")
        print(f"角色：{args.role}（权限：{', '.join(sorted(principal['scopes']))}）")
        print("输入指令开始对话；/undo 撤销上一次写操作，/audit 查看审计日志，/quit 退出。")
        while True:
            try:
                line = (await asyncio.to_thread(input, "\n用户> ")).strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line:
                continue
            if line in ("/quit", "/exit", "exit", "quit"):
                break
            await _handle_line(orch, principal, thread_id, line)
        return 0
    finally:
        await orch.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="safe-orchestrator",
        description="langgraph-safe-orchestrator 演示 CLI（示例笔记域）",
    )
    parser.add_argument("--role", choices=sorted(ROLE_SCOPES), default="boss", help="演示角色（默认 boss）")
    parser.add_argument(
        "--llm",
        choices=["offline", "openai"],
        default="offline",
        help="offline=离线规则规划器（默认，无需密钥）；openai=OpenAI 兼容真实模型（需 ORCH_LLM_* 环境变量）",
    )
    parser.add_argument("--demo", action="store_true", help="运行内置演示脚本")
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
