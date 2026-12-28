"""多维置信度融合测试。"""
from __future__ import annotations

import unittest

from safe_orchestrator.contract.confidence import (
    ConfidenceConfig,
    allows_tool,
    compute_effective_confidence,
    thresholds,
)


class ConfidenceFusionTest(unittest.TestCase):
    def test_read_tiers_by_threshold(self) -> None:
        self.assertEqual(
            compute_effective_confidence(llm_conf=0.75, is_write=False)["tier"], "high"
        )
        self.assertEqual(
            compute_effective_confidence(llm_conf=0.45, is_write=False)["tier"], "medium"
        )
        self.assertEqual(
            compute_effective_confidence(llm_conf=0.44, is_write=False)["tier"], "low"
        )

    def test_write_threshold_is_stricter(self) -> None:
        # 0.80：只读是 high，写操作只有 medium（写阈值 0.85）
        self.assertEqual(compute_effective_confidence(llm_conf=0.80, is_write=False)["tier"], "high")
        self.assertEqual(compute_effective_confidence(llm_conf=0.80, is_write=True)["tier"], "medium")

    def test_reply_ambiguity_forces_low(self) -> None:
        for ambiguity in ("howto_question", "identity_or_chat"):
            res = compute_effective_confidence(llm_conf=1.0, ambiguity=ambiguity, is_write=False)
            self.assertEqual(res["tier"], "low")
            self.assertIn(f"ambiguity:{ambiguity}", res["reasons"])

    def test_vague_ambiguity_caps_high_to_medium(self) -> None:
        for ambiguity in ("missing_target", "multi_candidate", "unclear_intent"):
            res = compute_effective_confidence(llm_conf=0.99, ambiguity=ambiguity, is_write=False)
            self.assertEqual(res["tier"], "medium")
            self.assertIn(f"ambiguity_cap:{ambiguity}", res["reasons"])

    def test_write_missing_required_caps_high_to_medium(self) -> None:
        res = compute_effective_confidence(
            llm_conf=0.99, is_write=True, missing_required_count=1
        )
        self.assertEqual(res["tier"], "medium")
        self.assertIn("missing_required", res["reasons"])

    def test_classifier_agree_boosts_score(self) -> None:
        res = compute_effective_confidence(
            llm_conf=0.5,
            cls_label="read_note",
            cls_conf=0.95,
            cls_margin=0.5,
            target_group="read_note",
            is_write=False,
        )
        self.assertIn("cls_agree", res["reasons"])
        self.assertAlmostEqual(res["score"], 0.7 * 0.5 + 0.3 * 0.95, places=3)

    def test_classifier_conflict_penalizes_read(self) -> None:
        res = compute_effective_confidence(
            llm_conf=0.8,
            cls_label="other_intent",
            cls_conf=0.9,
            cls_margin=0.5,
            target_group="read_note",
            is_write=False,
        )
        self.assertIn("cls_conflict", res["reasons"])
        self.assertAlmostEqual(res["score"], 0.65, places=3)
        self.assertEqual(res["tier"], "medium")

    def test_classifier_borderline_is_neutral(self) -> None:
        res = compute_effective_confidence(
            llm_conf=0.9,
            cls_label="read_note",
            cls_conf=0.99,
            cls_margin=0.05,
            target_group="read_note",
            is_write=False,
        )
        self.assertIn("cls_borderline", res["reasons"])
        self.assertAlmostEqual(res["score"], 0.9, places=3)

    def test_write_does_not_penalize_unmapped_classifier(self) -> None:
        res = compute_effective_confidence(
            llm_conf=0.9,
            cls_label="read_note",
            cls_conf=0.99,
            cls_margin=0.5,
            target_group="write_note",
            is_write=True,
        )
        self.assertIn("cls_write_unmapped", res["reasons"])
        self.assertAlmostEqual(res["score"], 0.9, places=3)
        self.assertEqual(res["tier"], "high")

    def test_classifier_unavailable_no_penalty(self) -> None:
        res = compute_effective_confidence(llm_conf=0.7, is_write=False)
        self.assertIn("cls_unavailable", res["reasons"])
        self.assertAlmostEqual(res["score"], 0.7, places=3)

    def test_non_finite_and_out_of_range_inputs_are_sanitized(self) -> None:
        self.assertEqual(compute_effective_confidence(llm_conf=float("nan"))["tier"], "low")
        self.assertEqual(compute_effective_confidence(llm_conf=float("inf"))["tier"], "low")
        self.assertEqual(compute_effective_confidence(llm_conf=99.0)["tier"], "high")

    def test_unknown_ambiguity_treated_as_unclear(self) -> None:
        res = compute_effective_confidence(llm_conf=0.99, ambiguity="weird")
        self.assertEqual(res["ambiguity"], "unclear_intent")
        self.assertEqual(res["tier"], "medium")

    def test_custom_config_thresholds(self) -> None:
        cfg = ConfidenceConfig(write_high=0.99)
        self.assertEqual(thresholds(is_write=True, cfg=cfg)["high"], 0.99)
        res = compute_effective_confidence(llm_conf=0.9, is_write=True, cfg=cfg)
        self.assertEqual(res["tier"], "medium")

    def test_allows_tool_matrix(self) -> None:
        self.assertTrue(allows_tool("high", is_write=True))
        self.assertFalse(allows_tool("medium", is_write=True))
        self.assertFalse(allows_tool("low", is_write=True))
        self.assertTrue(allows_tool("high", is_write=False))
        self.assertTrue(allows_tool("medium", is_write=False))
        self.assertFalse(allows_tool("low", is_write=False))


if __name__ == "__main__":
    unittest.main()
