"""写断言守卫测试。"""
from __future__ import annotations

import unittest

from safe_orchestrator.write_guard import (
    completed_write_claim,
    looks_like_write_command,
    promised_write,
)


class WriteGuardTest(unittest.TestCase):
    def test_write_command_detection(self) -> None:
        self.assertTrue(looks_like_write_command("删除笔记 n1"))
        self.assertTrue(looks_like_write_command("修改一下标题"))
        self.assertTrue(looks_like_write_command("please update the note"))
        self.assertFalse(looks_like_write_command("列出笔记"))
        self.assertFalse(looks_like_write_command("你好"))

    def test_completed_claims_detected(self) -> None:
        samples = [
            "好的，已为你删除笔记 n1。",
            "已修改成功，标题现在是「周报」。",
            "已经把它改成新标题了。",
            "操作成功！",
            "已为您更新了正文。",
            "I've deleted the note.",
            "Updated successfully.",
        ]
        for text in samples:
            self.assertTrue(completed_write_claim(text), text)

    def test_completed_claims_not_false_positive(self) -> None:
        samples = [
            "你可以删除笔记 n1。",
            "如果要删除，请先告诉我编号。",
            "操作失败，未修改任何内容。",
            "没有删除成功。",
            "未更新。",
            "列表里暂时没有笔记。",
            "This will delete the note.",
        ]
        for text in samples:
            self.assertFalse(completed_write_claim(text), text)

    def test_promised_writes_detected(self) -> None:
        samples = [
            "好的，我来帮你修改标题。",
            "马上帮你删除这条笔记。",
            "这就帮你处理。",
            "I'll update it for you.",
        ]
        for text in samples:
            self.assertTrue(promised_write(text), text)

    def test_promised_writes_not_false_positive(self) -> None:
        self.assertFalse(promised_write("好的，请告诉我编号。"))
        self.assertFalse(promised_write("删除后会弹出确认卡。"))


if __name__ == "__main__":
    unittest.main()
