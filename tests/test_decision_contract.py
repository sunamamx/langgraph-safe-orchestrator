"""Decision 契约校验测试。"""
from __future__ import annotations

import unittest

from safe_orchestrator.contract.decision import (
    DECISION_VERSION,
    error_entry,
    extract_json_object,
    parse_decision,
    validate_decision,
)
from safe_orchestrator.registry import Slot, Tool, ToolRegistry, ToolResult


def _noop(**kwargs) -> ToolResult:
    return ToolResult(ok=True)


def make_registry() -> ToolRegistry:
    return ToolRegistry(
        [
            Tool(
                name="get_note",
                description="查看笔记",
                func=_noop,
                slots=(Slot("id", "笔记编号", required=True),),
                read=True,
            ),
            Tool(
                name="set_config",
                description="修改配置",
                func=_noop,
                slots=(
                    Slot("limit", "数量上限", required=False, type="integer"),
                    Slot("ratio", "比例", required=False, type="number"),
                    Slot("active", "是否启用", required=False, type="boolean"),
                    Slot("mode", "模式", required=False, enum=("fast", "safe")),
                ),
                read=False,
            ),
        ]
    )


def _tool_decision(group: str, args: dict | None = None, **extra) -> dict:
    obj = {"version": 1, "action": "tool", "tool": {"group": group, "args": args or {}}}
    obj.update(extra)
    return obj


class ParseDecisionTest(unittest.TestCase):
    def test_parse_plain_json(self) -> None:
        obj, err = parse_decision('{"version": 1, "action": "none"}')
        self.assertEqual(err, "")
        self.assertEqual(obj["action"], "none")

    def test_parse_fenced_json(self) -> None:
        raw = '好的，结果如下：\n```json\n{"version": 1, "action": "none"}\n```\n以上。'
        obj, err = parse_decision(raw)
        self.assertEqual(err, "")
        self.assertIsNotNone(obj)

    def test_parse_prose_wrapped_json(self) -> None:
        raw = '我的判断是 {"version": 1, "action": "none"} 完毕'
        obj, _ = parse_decision(raw)
        self.assertEqual(obj, {"version": 1, "action": "none"})

    def test_parse_invalid_returns_none(self) -> None:
        obj, err = parse_decision("这不是 JSON")
        self.assertIsNone(obj)
        self.assertTrue(err)

    def test_extract_json_object_handles_braces_in_strings(self) -> None:
        raw = 'prefix {"a": "brace } inside", "b": {"c": 1}} suffix'
        self.assertEqual(extract_json_object(raw), {"a": "brace } inside", "b": {"c": 1}})


class ValidateDecisionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = make_registry()

    def _validate(self, obj: dict, **kwargs) -> dict:
        return validate_decision(obj, registry=self.registry, **kwargs)

    def test_valid_tool_decision_normalized(self) -> None:
        res = self._validate(_tool_decision("get_note", {"id": "n1"}, confidence=0.9))
        self.assertTrue(res["ok"], res["errors"])
        norm = res["normalized"]
        self.assertEqual(norm["version"], DECISION_VERSION)
        self.assertEqual(norm["action"], "tool")
        self.assertEqual(norm["tool"], {"group": "get_note", "args": {"id": "n1"}})
        self.assertAlmostEqual(norm["confidence"], 0.9)
        self.assertEqual(norm["ambiguity"], "none")

    def test_missing_confidence_defaults_to_zero(self) -> None:
        res = self._validate(_tool_decision("get_note", {"id": "n1"}))
        self.assertTrue(res["ok"])
        self.assertEqual(res["normalized"]["confidence"], 0.0)

    def test_unknown_top_level_field_rejected(self) -> None:
        res = self._validate(_tool_decision("get_note", {"id": "n1"}, surprise="x"))
        self.assertFalse(res["ok"])
        self.assertEqual([e["code"] for e in res["errors"]], ["UNKNOWN_FIELD"])

    def test_forbidden_field_rejected_recursively(self) -> None:
        obj = _tool_decision("get_note", {"id": "n1"})
        obj["tool"]["args"]["deep"] = {"skip_hitl": True}
        res = self._validate(obj)
        self.assertFalse(res["ok"])
        codes = {e["code"] for e in res["errors"]}
        self.assertIn("FORBIDDEN_FIELD", codes)

    def test_bad_action_rejected(self) -> None:
        res = self._validate({"version": 1, "action": "execute"})
        self.assertFalse(res["ok"])
        self.assertIn("BAD_ACTION", {e["code"] for e in res["errors"]})

    def test_unknown_tool_rejected(self) -> None:
        res = self._validate(_tool_decision("drop_database", {}))
        self.assertEqual({e["code"] for e in res["errors"]}, {"UNKNOWN_TOOL"})

    def test_unknown_arg_rejected(self) -> None:
        res = self._validate(_tool_decision("get_note", {"id": "n1", "extra": "x"}))
        self.assertEqual({e["code"] for e in res["errors"]}, {"UNKNOWN_ARG"})

    def test_arg_type_coercion(self) -> None:
        res = self._validate(
            _tool_decision(
                "set_config",
                {"limit": "3", "ratio": "0.5", "active": "是", "mode": "FAST"},
            )
        )
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(
            res["normalized"]["tool"]["args"],
            {"limit": 3, "ratio": 0.5, "active": True, "mode": "fast"},
        )

    def test_arg_bad_value_rejected(self) -> None:
        res = self._validate(_tool_decision("set_config", {"limit": "很多", "mode": "turbo"}))
        codes = [e["code"] for e in res["errors"]]
        self.assertEqual(codes.count("BAD_ARG_VALUE"), 2)

    def test_boolean_does_not_accept_as_integer(self) -> None:
        res = self._validate(_tool_decision("set_config", {"limit": True}))
        self.assertIn("BAD_ARG_VALUE", {e["code"] for e in res["errors"]})

    def test_confidence_out_of_range_rejected(self) -> None:
        res = self._validate(_tool_decision("get_note", {"id": "n1"}, confidence=1.5))
        self.assertIn("BAD_CONFIDENCE", {e["code"] for e in res["errors"]})

    def test_bad_ambiguity_rejected(self) -> None:
        res = self._validate(_tool_decision("get_note", {"id": "n1"}, ambiguity="maybe"))
        self.assertIn("BAD_AMBIGUITY", {e["code"] for e in res["errors"]})

    def test_ask_valid_when_only_missing_slots(self) -> None:
        obj = {
            "version": 1,
            "action": "ask",
            "tool": {"group": "get_note", "args": {}},
            "ask": {"missing": [{"name": "id", "reason": "没说编号"}], "question": "请问是哪条笔记？"},
        }
        res = self._validate(obj, missing_slots={"id"})
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["normalized"]["ask"]["missing"], ["id"])

    def test_ask_known_slot_rejected(self) -> None:
        obj = {
            "version": 1,
            "action": "ask",
            "tool": {"group": "get_note", "args": {}},
            "ask": {"missing": [{"name": "title"}]},
        }
        res = self._validate(obj, missing_slots={"id"})
        self.assertEqual({e["code"] for e in res["errors"]}, {"ASK_KNOWN_SLOT"})

    def test_ask_without_group_rejected(self) -> None:
        obj = {"version": 1, "action": "ask", "ask": {"missing": [{"name": "id"}]}}
        res = self._validate(obj)
        self.assertIn("ASK_WITHOUT_GROUP", {e["code"] for e in res["errors"]})

    def test_ask_can_reference_group_via_intent(self) -> None:
        obj = {
            "version": 1,
            "action": "ask",
            "intent": "get_note",
            "ask": {"missing": [{"name": "id"}]},
        }
        res = self._validate(obj, missing_slots={"id"})
        self.assertTrue(res["ok"], res["errors"])

    def test_reply_requires_text(self) -> None:
        res = self._validate({"version": 1, "action": "reply", "reply": "   "})
        self.assertIn("MISSING_REPLY", {e["code"] for e in res["errors"]})

    def test_reply_valid(self) -> None:
        res = self._validate({"version": 1, "action": "reply", "reply": "你好，我是笔记助手。"})
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["normalized"]["reply"], "你好，我是笔记助手。")

    def test_claims_validated(self) -> None:
        bad = self._validate(
            {"version": 1, "action": "reply", "reply": "ok", "claims": [{"type": "everything_done"}]}
        )
        self.assertIn("BAD_CLAIM", {e["code"] for e in bad["errors"]})
        good = self._validate(
            {"version": 1, "action": "reply", "reply": "ok", "claims": [{"type": "write_done", "target": "n1"}]}
        )
        self.assertTrue(good["ok"], good["errors"])
        self.assertEqual(good["normalized"]["claims"], [{"type": "write_done", "target": "n1"}])

    def test_version_required(self) -> None:
        res = self._validate({"action": "none"})
        self.assertIn("MISSING_FIELD", {e["code"] for e in res["errors"]})

    def test_error_entry_shape(self) -> None:
        entry = error_entry("X", "p", "msg", "hint")
        self.assertEqual(set(entry), {"code", "path", "message", "fix_hint"})


if __name__ == "__main__":
    unittest.main()
