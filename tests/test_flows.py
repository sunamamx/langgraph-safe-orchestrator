"""端到端编排流程测试（Orchestrator + 规则规划器 / 可编程 LLM 桩）。"""
from __future__ import annotations

import unittest

from safe_orchestrator import OrchestratorConfig
from safe_orchestrator.demo.notes import NoteStore, build_demo_registry
from safe_orchestrator.demo.offline_llm import RuleBasedLLM
from safe_orchestrator.nodes.execute import execute_node
from safe_orchestrator.runtime import Runtime
from tests._support import (
    BOSS,
    STAFF,
    VERIFY_OK,
    DelegateLLM,
    FunctionLLM,
    decision_tool,
    make_orchestrator,
)


class ReadWriteFlowTest(unittest.IsolatedAsyncioTestCase):
    async def test_read_tool_returns_deterministic_listing(self) -> None:
        orch, _store = make_orchestrator()
        result = await orch.chat(principal=BOSS, thread_id="t-read", text="列出笔记")
        self.assertEqual(result.status, "ok")
        self.assertIn("n1｜购物清单", result.texts[0])
        self.assertIn("n2｜周会纪要", result.texts[0])

    async def test_create_note_receipt_and_undo(self) -> None:
        orch, store = make_orchestrator()
        result = await orch.chat(principal=BOSS, thread_id="t-create", text="新建笔记 买菜 牛奶、鸡蛋")
        self.assertEqual(result.status, "ok")
        self.assertIn("已创建笔记 n3「买菜」", result.texts[0])
        self.assertIn("/undo", result.texts[0])
        self.assertIsNotNone(store.get("n3"))

        undo = await orch.undo(principal=BOSS, thread_id="t-create")
        self.assertEqual(undo.status, "undone")
        self.assertIn("已撤销创建", undo.texts[0])
        self.assertIsNone(store.get("n3"))

        again = await orch.undo(principal=BOSS, thread_id="t-create")
        self.assertEqual(again.status, "nothing_to_undo")

    async def test_update_note_requires_confirmation_and_undo(self) -> None:
        orch, store = make_orchestrator()
        pending = await orch.chat(principal=BOSS, thread_id="t-upd", text="修改笔记 n1 标题为 待办事项")
        self.assertEqual(pending.status, "awaiting_confirmation")
        self.assertIsNotNone(pending.pending_confirmation)
        payload = pending.pending_confirmation
        self.assertEqual(payload["type"], "hitl_confirm")
        self.assertEqual(payload["tool"], "update_note")
        self.assertTrue(payload["undoable"])
        self.assertIn("请确认", pending.texts[0])
        self.assertIn("回复「确认」", pending.texts[0])
        # 确认之前数据不变
        self.assertEqual(store.get("n1")["title"], "购物清单")

        done = await orch.chat(principal=BOSS, thread_id="t-upd", text="确认")
        self.assertEqual(done.status, "ok")
        self.assertIn("已更新笔记 n1", done.texts[0])
        self.assertEqual(store.get("n1")["title"], "待办事项")

        undo = await orch.undo(principal=BOSS, thread_id="t-upd")
        self.assertEqual(undo.status, "undone")
        self.assertEqual(store.get("n1")["title"], "购物清单")

    async def test_hitl_cancel_keeps_data(self) -> None:
        orch, store = make_orchestrator()
        pending = await orch.chat(principal=BOSS, thread_id="t-cancel", text="删除笔记 n2")
        self.assertEqual(pending.status, "awaiting_confirmation")
        cancelled = await orch.chat(principal=BOSS, thread_id="t-cancel", text="取消")
        self.assertEqual(cancelled.status, "cancelled")
        self.assertIn("已取消本次操作", cancelled.texts[0])
        self.assertIsNotNone(store.get("n2"))

    async def test_new_instruction_cancels_pending_confirmation(self) -> None:
        orch, store = make_orchestrator()
        pending = await orch.chat(principal=BOSS, thread_id="t-switch", text="删除笔记 n2")
        self.assertEqual(pending.status, "awaiting_confirmation")
        switched = await orch.chat(principal=BOSS, thread_id="t-switch", text="列出笔记")
        self.assertEqual(switched.status, "ok")
        self.assertEqual(len(switched.texts), 2)
        self.assertIn("已取消本次操作", switched.texts[0])
        self.assertIn("n1｜购物清单", switched.texts[1])
        self.assertIsNotNone(store.get("n2"))

    async def test_audit_is_append_only_and_returns_copies(self) -> None:
        orch, _store = make_orchestrator()
        await orch.chat(principal=BOSS, thread_id="t-audit", text="列出笔记")
        entries = orch.audit_entries(thread_id="t-audit")
        events = [e["event"] for e in entries]
        self.assertIn("decision", events)
        self.assertIn("tool_success", events)
        entries[0]["event"] = "tampered"
        entries[-1]["detail"]["args"] = {"tampered": True}
        fresh = orch.audit_entries(thread_id="t-audit")
        self.assertNotEqual(fresh[0]["event"], "tampered")
        self.assertNotEqual(fresh[-1]["detail"]["args"], {"tampered": True})


class GateFlowTest(unittest.IsolatedAsyncioTestCase):
    async def test_permission_denied_for_staff_delete(self) -> None:
        orch, store = make_orchestrator()
        result = await orch.chat(principal=STAFF, thread_id="t-perm", text="删除笔记 n2")
        self.assertEqual(result.status, "denied")
        self.assertIn("权限", result.texts[0])
        self.assertIn("notes:delete", result.texts[0])
        self.assertIsNotNone(store.get("n2"))
        self.assertIn("permission_denied", [e["event"] for e in orch.audit_entries(thread_id="t-perm")])

    async def test_missing_slot_asks_then_continues(self) -> None:
        orch, store = make_orchestrator()
        asked = await orch.chat(principal=BOSS, thread_id="t-ask", text="删除笔记")
        self.assertEqual(asked.status, "ask")
        self.assertIn("缺少", asked.texts[0])
        self.assertIn("笔记编号", asked.texts[0])
        self.assertEqual(asked.state.get("pending_group"), "delete_note")

        filled = await orch.chat(principal=BOSS, thread_id="t-ask", text="n1")
        self.assertEqual(filled.status, "awaiting_confirmation")
        self.assertEqual(filled.pending_confirmation["tool"], "delete_note")
        self.assertEqual(filled.pending_confirmation["args"][0]["value"], "n1")

        done = await orch.chat(principal=BOSS, thread_id="t-ask", text="确认")
        self.assertEqual(done.status, "ok")
        self.assertIsNone(store.get("n1"))

    async def test_pre_exec_verify_blocks_howto_question(self) -> None:
        orch, store = make_orchestrator()
        blocked = await orch.chat(principal=BOSS, thread_id="t-verify", text="怎么删除笔记 n1")
        self.assertEqual(blocked.status, "verify_blocked")
        self.assertIn("核验未通过", blocked.texts[0])
        self.assertIsNotNone(store.get("n1"))  # 求方法句不能真删

        confirm = await orch.chat(principal=BOSS, thread_id="t-verify", text="确认")
        self.assertEqual(confirm.status, "awaiting_confirmation")

        done = await orch.chat(principal=BOSS, thread_id="t-verify", text="确认")
        self.assertEqual(done.status, "ok")
        self.assertIsNone(store.get("n1"))

    async def test_verify_shadow_mode_logs_only(self) -> None:
        orch, store = make_orchestrator(config=OrchestratorConfig(verify_mode="shadow"))
        result = await orch.chat(principal=BOSS, thread_id="t-shadow", text="怎么删除笔记 n1")
        # shadow 不拦截：直接走到确认卡
        self.assertEqual(result.status, "awaiting_confirmation")
        self.assertEqual(result.state["verify_result"]["status"], "mismatch")
        self.assertFalse(result.state["verify_result"]["blocked"])
        self.assertIsNotNone(store.get("n1"))

    async def test_verify_fail_open_on_llm_error(self) -> None:
        llm = DelegateLLM(lambda **_: RuntimeError("verifier down"))
        orch, store = make_orchestrator(llm=llm)
        result = await orch.chat(principal=BOSS, thread_id="t-failopen", text="修改笔记 n1 标题为 新标题")
        self.assertEqual(result.status, "awaiting_confirmation")
        self.assertEqual(result.state["verify_result"]["status"], "error")
        self.assertFalse(result.state["verify_result"]["blocked"])
        self.assertEqual(store.get("n1")["title"], "购物清单")

    async def test_low_confidence_tool_proposal_becomes_honest_reply(self) -> None:
        llm = FunctionLLM(
            lambda **_: decision_tool("list_notes", {}, confidence=0.99, ambiguity="howto_question")
        )
        orch, _store = make_orchestrator(llm=llm)
        result = await orch.chat(principal=BOSS, thread_id="t-low", text="清除数据")
        self.assertEqual(result.status, "low_confidence")
        self.assertIn("请补充", result.texts[0])
        self.assertEqual([c["purpose"] for c in llm.calls], ["decide"])

    async def test_classifier_signal_boosts_read_confidence(self) -> None:
        llm = FunctionLLM(
            lambda **_: decision_tool("list_notes", {}, confidence=0.3, ambiguity="none")
        )
        orch, _store = make_orchestrator(llm=llm)
        # 0.3 低于只读阈值 0.45 → 低置信诚实回复
        low = await orch.chat(principal=BOSS, thread_id="t-cls", text="列一下笔记")
        self.assertEqual(low.status, "low_confidence")
        # 分类器信号一致且高置信：0.7*0.3 + 0.3*0.99 = 0.507 ≥ 0.45 → 放行
        boosted = await orch.chat(
            principal=BOSS,
            thread_id="t-cls",
            text="列一下笔记",
            signals={"cls_label": "list_notes", "cls_conf": 0.99, "cls_margin": 0.5},
        )
        self.assertEqual(boosted.status, "ok")
        self.assertIn("n1｜购物清单", boosted.texts[0])

    async def test_fuzzy_confirm_wording_resumes_confirmation(self) -> None:
        orch, store = make_orchestrator()
        pending = await orch.chat(principal=BOSS, thread_id="t-fuzzy", text="删除笔记 n2")
        self.assertEqual(pending.status, "awaiting_confirmation")
        done = await orch.chat(principal=BOSS, thread_id="t-fuzzy", text="确认，删吧")
        self.assertEqual(done.status, "ok")
        self.assertIsNone(store.get("n2"))

    async def test_medium_write_confidence_asks_confirmation(self) -> None:
        counter = {"decide": 0}

        def handler(system, user, purpose):
            if purpose == "verify":
                return VERIFY_OK
            counter["decide"] += 1
            if counter["decide"] == 1:
                return decision_tool(
                    "update_note", {"id": "n1", "title": "新标题"}, confidence=0.9, ambiguity="missing_target"
                )
            return decision_tool("update_note", {"id": "n1", "title": "新标题"}, confidence=0.95)

        orch, store = make_orchestrator(llm=FunctionLLM(handler))
        first = await orch.chat(principal=BOSS, thread_id="t-med", text="把 n1 标题改一下")
        self.assertEqual(first.status, "medium_write_clarify")
        self.assertIn("确认", first.texts[0])
        self.assertEqual(first.state["pending_group"], "update_note")
        self.assertEqual(store.get("n1")["title"], "购物清单")

        second = await orch.chat(principal=BOSS, thread_id="t-med", text="确认")
        self.assertEqual(second.status, "awaiting_confirmation")
        self.assertEqual(second.pending_confirmation["tool"], "update_note")

        done = await orch.chat(principal=BOSS, thread_id="t-med", text="确认")
        self.assertEqual(done.status, "ok")
        self.assertEqual(store.get("n1")["title"], "新标题")


class ConfirmationConsentTest(unittest.IsolatedAsyncioTestCase):
    async def test_negated_confirmation_does_not_execute(self) -> None:
        for wording in ("不确定", "不确认", "先不确认", "我没确认", "not confirm", "don't confirm"):
            orch, store = make_orchestrator()
            pending = await orch.chat(principal=BOSS, thread_id="t-neg", text="删除笔记 n2")
            self.assertEqual(pending.status, "awaiting_confirmation", wording)
            result = await orch.chat(principal=BOSS, thread_id="t-neg", text=wording)
            self.assertNotEqual(result.status, "ok", wording)
            self.assertIsNotNone(store.get("n2"), wording)

    async def test_resume_confirm_rechecks_scope(self) -> None:
        orch, store = make_orchestrator()
        pending = await orch.chat(principal=BOSS, thread_id="t-resume-perm", text="删除笔记 n2")
        self.assertEqual(pending.status, "awaiting_confirmation")
        denied = await orch.chat(principal=STAFF, thread_id="t-resume-perm", text="确认")
        self.assertEqual(denied.status, "denied")
        self.assertIn("notes:delete", denied.texts[0])
        self.assertIsNotNone(store.get("n2"))
        events = [e["event"] for e in orch.audit_entries(thread_id="t-resume-perm")]
        self.assertIn("permission_denied", events)

    async def test_confirmation_after_denied_resume_is_still_cancelled(self) -> None:
        orch, store = make_orchestrator()
        await orch.chat(principal=BOSS, thread_id="t-resume-perm2", text="删除笔记 n2")
        await orch.chat(principal=STAFF, thread_id="t-resume-perm2", text="确认")
        # 越权确认后挂起已被取消：再补一句确认不会补执行
        again = await orch.chat(principal=BOSS, thread_id="t-resume-perm2", text="确认")
        self.assertNotEqual(again.status, "ok")
        self.assertIsNotNone(store.get("n2"))


class DecisionRepairAndGuardTest(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_json_triggers_one_correction(self) -> None:
        counter = {"decide": 0}

        def handler(system, user, purpose):
            if purpose == "verify":
                return VERIFY_OK
            counter["decide"] += 1
            if counter["decide"] == 1:
                return "我刚才走神了，这不是 JSON"
            return decision_tool("list_notes")

        llm = FunctionLLM(handler)
        orch, _store = make_orchestrator(llm=llm)
        result = await orch.chat(principal=BOSS, thread_id="t-correct", text="列出笔记")
        self.assertEqual(result.status, "ok")
        self.assertIn("n1｜购物清单", result.texts[0])
        self.assertEqual(result.state["decision_meta"]["corrections"], 1)
        decide_calls = [c for c in llm.calls if c["purpose"] == "decide"]
        self.assertEqual(len(decide_calls), 2)
        self.assertIn("校验错误", decide_calls[1]["user"])
        self.assertIn("INVALID_JSON", decide_calls[1]["user"])

    async def test_always_invalid_decision_falls_back_to_honest_reply(self) -> None:
        llm = FunctionLLM(lambda **_: "永远不是 JSON")
        orch, _store = make_orchestrator(llm=llm)
        result = await orch.chat(principal=BOSS, thread_id="t-invalid", text="随便做点什么")
        self.assertEqual(result.status, "invalid_decision")
        self.assertIn("没能可靠理解", result.texts[0])
        self.assertIn("decision_invalid", [e["event"] for e in orch.audit_entries(thread_id="t-invalid")])

    async def test_forbidden_field_rejected_and_corrected(self) -> None:
        counter = {"decide": 0}

        def handler(system, user, purpose):
            if purpose == "verify":
                return VERIFY_OK
            counter["decide"] += 1
            if counter["decide"] == 1:
                decision = decision_tool("delete_note", {"id": "n1"})
                decision["skip_hitl"] = True
                return decision
            return {"version": 1, "action": "reply", "reply": "不能跳过确认，请按流程确认。", "confidence": 0.9}

        llm = FunctionLLM(handler)
        orch, store = make_orchestrator(llm=llm)
        result = await orch.chat(principal=BOSS, thread_id="t-forbid", text="删除笔记 n1")
        self.assertEqual(result.status, "reply")
        self.assertIn("不能跳过确认", result.texts[0])
        self.assertIsNotNone(store.get("n1"))
        self.assertEqual(result.state["decision_meta"]["corrections"], 1)
        correction_call = [c for c in llm.calls if c["purpose"] == "decide"][1]
        self.assertIn("FORBIDDEN_FIELD", correction_call["user"])

    async def test_fake_completed_write_claim_is_blocked(self) -> None:
        llm = FunctionLLM(lambda **_: {"version": 1, "action": "reply", "reply": "好的，已为你删除笔记 n1。", "confidence": 0.9})
        orch, store = make_orchestrator(llm=llm)
        result = await orch.chat(principal=BOSS, thread_id="t-fake1", text="删除笔记 n1")
        self.assertEqual(result.status, "write_claim_blocked")
        self.assertIn("我没有执行任何写操作", result.texts[0])
        self.assertIsNotNone(store.get("n1"))
        self.assertIn("write_claim_blocked", [e["event"] for e in orch.audit_entries(thread_id="t-fake1")])

    async def test_promised_write_is_blocked(self) -> None:
        llm = FunctionLLM(lambda **_: {"version": 1, "action": "reply", "reply": "好的，我来帮你删除笔记 n1。", "confidence": 0.9})
        orch, store = make_orchestrator(llm=llm)
        result = await orch.chat(principal=BOSS, thread_id="t-fake2", text="删除笔记 n1")
        self.assertEqual(result.status, "write_claim_blocked")
        self.assertIsNotNone(store.get("n1"))

    async def test_claims_without_tool_success_are_blocked(self) -> None:
        llm = FunctionLLM(
            lambda **_: {
                "version": 1,
                "action": "reply",
                "reply": "已经处理好了。",
                "claims": [{"type": "write_done"}],
                "confidence": 0.9,
            }
        )
        orch, store = make_orchestrator(llm=llm)
        result = await orch.chat(principal=BOSS, thread_id="t-fake3", text="帮我处理一下")
        self.assertEqual(result.status, "write_claim_blocked")
        self.assertIsNotNone(store.get("n1"))

    async def test_read_fact_statement_is_not_blocked(self) -> None:
        llm = FunctionLLM(
            lambda **_: {"version": 1, "action": "reply", "reply": "你可以在列表里查看已有笔记。", "confidence": 0.9}
        )
        orch, _store = make_orchestrator(llm=llm)
        result = await orch.chat(principal=BOSS, thread_id="t-fact", text="删除笔记怎么操作")
        self.assertEqual(result.status, "reply")
        self.assertIn("已有笔记", result.texts[0])


class ExecuteLayerTest(unittest.IsolatedAsyncioTestCase):
    async def test_execute_is_idempotent_for_same_turn(self) -> None:
        registry, store = build_demo_registry(NoteStore())
        rt = Runtime(registry=registry, llm=RuleBasedLLM())
        state = {
            "thread_id": "t-idem",
            "trace_id": "tr-idem",
            "turn": 1,
            "principal": BOSS,
            "decision": {"tool": {"group": "create_note", "args": {"title": "幂等测试"}}},
            "args": {"title": "幂等测试"},
            "risk": {"snapshot_required": True},
        }
        first = await execute_node(state, rt=rt)
        second = await execute_node(state, rt=rt)
        self.assertTrue(first["tool_result"]["ok"])
        self.assertTrue(second["tool_result"].get("idempotent_replay"))
        self.assertEqual([n["title"] for n in store.list()].count("幂等测试"), 1)
        self.assertEqual(len(rt.snapshots.entries()), 1)
        self.assertIn("tool_idempotent_replay", [e["event"] for e in rt.audit.entries()])


if __name__ == "__main__":
    unittest.main()
