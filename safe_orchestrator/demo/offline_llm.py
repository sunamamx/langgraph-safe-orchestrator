"""离线规则规划器：不联网、无密钥即可跑通演示与测试。

它实现与真实大模型相同的 ``LLM`` 接口（``decide`` / ``verify`` 两种 purpose）：

- ``decide``：解析节点给的 JSON 输入（user_text + principal + pending + catalog），
  按示例笔记域的简单语法生成合法的 Decision JSON；
- ``verify``：模拟短核验器——对「求方法句」判不一致，用来演示执行前核验。

⚠️ 两处**刻意的模拟**（为了在离线演示里复现真实模型会犯的错，让护栏可见）：

1. 「怎么删除笔记 n1」会被规划器选成 ``delete_note`` 工具且 ambiguity=none——
   模拟一个漏判求方法句的模型；执行前核验会把这类错误拦在确认卡之前；
2. 追问 / 确认上下文（pending）里的补槽只做单必填槽直填，模拟最小可用的多轮续接。

换成真实模型时把 ``RuleBasedLLM`` 换成 ``OpenAICompatibleLLM`` 即可，编排层完全不变。
"""
from __future__ import annotations

import json
import re

from ..config import DEFAULT_CONFIRM_WORDS
from ..guards.verify import howto_like

_HELP_TEXT = (
    "我是示例笔记助手。你可以说：列出笔记 / 查看笔记 n1 / 新建笔记 标题 内容 / "
    "修改笔记 n1 标题为 新标题 / 删除笔记 n1。写操作会先请你确认，执行后可用 /undo 撤销。"
)


class RuleBasedLLM:
    """示例域规则规划器（离线演示与单测用）。"""

    async def complete(self, *, system: str, user: str, purpose: str = "decide") -> str:
        if purpose == "verify":
            return json.dumps(self._verify(user), ensure_ascii=False)
        return json.dumps(self._decide(user), ensure_ascii=False)

    @staticmethod
    def _load(user: str) -> dict:
        try:
            data = json.loads(user)
        except (ValueError, TypeError):
            return {}
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------------ decide
    def _decide(self, user: str) -> dict:
        ctx = self._load(user)
        text = str(ctx.get("user_text") or "").strip()
        pending = ctx.get("pending") if isinstance(ctx.get("pending"), dict) else None
        catalog = {str(t.get("name")): t for t in (ctx.get("catalog") or []) if isinstance(t, dict)}

        def tool(
            group: str,
            args: dict | None = None,
            *,
            conf: float = 0.95,
            ambiguity: str = "none",
            reason: str = "",
        ) -> dict:
            return {
                "version": 1,
                "action": "tool",
                "tool": {"group": group, "args": args or {}},
                "confidence": conf,
                "ambiguity": ambiguity,
                "reason": reason or f"调用 {group}",
            }

        def reply(body: str, *, ambiguity: str = "none", conf: float = 0.9) -> dict:
            return {
                "version": 1,
                "action": "reply",
                "reply": body,
                "confidence": conf,
                "ambiguity": ambiguity,
                "reason": "直接回答",
            }

        # ---- 1) 显式指令（只覆盖示例笔记域的简单语法） ----
        if (
            re.search(r"(列出|所有|全部|看看|查看).*笔记", text)
            and not re.search(r"笔记\s*[A-Za-z0-9_-]+", text)
            and not re.search(r"(搜索|查找)", text)
        ):
            return tool("list_notes", {}, reason="列出笔记")

        m = re.match(r"^(?:搜索|查找|找)\s*笔记\s*(.+)$", text)
        if m:
            return tool("list_notes", {"keyword": m.group(1).strip().rstrip("。")}, reason="搜索笔记")

        m = re.match(r"^(?:查看|打开|看看|显示)\s*笔记\s*([A-Za-z0-9_-]+)\s*[。.!！]?$", text)
        if m:
            return tool("get_note", {"id": m.group(1)}, reason="查看笔记")

        m = re.match(r"^(?:新建|创建|记个?|记一条)\s*笔记(?:\s+(.+))?$", text)
        if m:
            rest = (m.group(1) or "").strip()
            if not rest:
                # 缺必填参数：故意用 action=tool 空参数，交给服务端重算缺槽并追问
                return tool("create_note", {}, reason="新建笔记（缺标题，由服务端追问）")
            parts = rest.split(None, 1)
            args: dict = {"title": parts[0].rstrip("。")}
            if len(parts) == 2 and parts[1].strip():
                args["body"] = parts[1].strip()
            return tool("create_note", args, reason="新建笔记")

        m = re.match(r"^把\s*笔记\s*([A-Za-z0-9_-]+)\s*(?:删除|删掉|删了|删)\s*掉?\s*[。.!！?？]*$", text)
        if m:
            return tool("delete_note", {"id": m.group(1)}, reason="删除笔记")

        m = re.match(r"^把\s*笔记\s*([A-Za-z0-9_-]+)\s*的?标题(?:改为|改成|设为|记为|修改为)\s*(.+?)[。.!！]?$", text)
        if m:
            return tool("update_note", {"id": m.group(1), "title": m.group(2).strip()}, reason="修改标题")

        m = re.match(
            r"^把\s*笔记\s*([A-Za-z0-9_-]+)\s*的?(?:正文|内容)(?:改为|改成|设为|记为|修改为)\s*(.+?)[。.!！]?$",
            text,
        )
        if m:
            return tool("update_note", {"id": m.group(1), "body": m.group(2).strip()}, reason="修改正文")

        # 通用「删除/修改 笔记 <id>」：用 search 前缀匹配，使「怎么删除笔记 n1」也会被选成工具动作
        # （刻意模拟漏判求方法句的模型，交给执行前核验拦截）
        m = re.search(r"(?:删除|删掉|删了)\s*笔记\s*([A-Za-z0-9_-]+)", text)
        if m:
            return tool("delete_note", {"id": m.group(1)}, conf=0.9, reason="删除笔记")
        if re.match(r"^(?:删除|删掉|删了)\s*笔记\s*[。.!！?？]*$", text):
            return tool("delete_note", {}, reason="删除笔记（缺编号，由服务端追问）")

        m = re.search(r"(?:修改|更新)\s*笔记\s*([A-Za-z0-9_-]+)?\s*(.*)$", text)
        if m:
            args = {}
            note_id = (m.group(1) or "").strip()
            if note_id:
                args["id"] = note_id
            rest = m.group(2) or ""
            title_match = re.search(r"标题(?:改为|改成|设为|记为|为|是)?[:：]?\s*(.+?)(?:\s*(?:正文|内容)|$)", rest)
            body_match = re.search(r"(?:正文|内容)(?:改为|改成|设为|记为|为|是)?[:：]?\s*(.+)$", rest)
            if title_match and title_match.group(1).strip():
                args["title"] = title_match.group(1).strip().rstrip("。")
            if body_match and body_match.group(1).strip():
                args["body"] = body_match.group(1).strip().rstrip("。")
            return tool("update_note", args, reason="修改笔记")

        # ---- 2) 追问 / 确认上下文：继续未完成事项或补齐缺失槽位 ----
        if pending is not None:
            group = str(pending.get("group") or "")
            slots = dict(pending.get("slots") or {})
            spec = catalog.get(group)
            if group and spec is not None:
                if text in DEFAULT_CONFIRM_WORDS or text.lower() in DEFAULT_CONFIRM_WORDS:
                    return tool(group, slots, conf=0.96, reason="确认继续上一轮操作")
                missing = [
                    str(slot.get("name"))
                    for slot in (spec.get("slots") or [])
                    if slot.get("required") and not slots.get(slot.get("name"))
                ]
                if len(missing) == 1 and text and len(text) <= 40:
                    return tool(group, {**slots, missing[0]: text}, conf=0.95, reason="补充上一轮缺少的参数")

        # ---- 3) 寒暄 / 能力说明 ----
        if re.search(r"(你好|您好|你是谁|你能做什么|你能干什么|帮助|help)", text, re.I):
            return reply(_HELP_TEXT, ambiguity="identity_or_chat")

        return {
            "version": 1,
            "action": "none",
            "confidence": 0.2,
            "ambiguity": "unclear_intent",
            "reason": "未命中示例域规则",
        }

    # ------------------------------------------------------------------ verify
    @staticmethod
    def _verify(user: str) -> dict:
        ctx = RuleBasedLLM._load(user)
        text = str(ctx.get("user_text") or "")
        if howto_like(text):
            return {
                "consistent": False,
                "drift_type": "just_asking_howto",
                "reason": "用户是在询问方法，并没有明确要求执行这个操作。",
            }
        return {"consistent": True, "drift_type": "none", "reason": "用户原话就是这个操作的指令或确认。"}
