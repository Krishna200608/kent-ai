"""Offline gold-standard extraction tests covering WP0–WP9 acceptance targets."""

from __future__ import annotations

import pytest

from scripts.score_extraction import (
    StubFragmentNER,
    evaluate_pipeline_on_gold,
    load_gold_cases,
)
from src.chatbot.slot_extractor import extract_all_slots, extract_slots_heuristic
from src.pipeline.orchestrator import PipelineOrchestrator


def _get_case(case_id: str) -> dict:
    for case in load_gold_cases():
        if case["id"] == case_id:
            return case
    raise KeyError(case_id)


class TestExtractionGoldFixtureBaselineAndRegression:
    """Gold fixture sanity, physical regression guard, and per-WP target assertions."""

    def test_gold_fixture_loads_all_four_cases(self):
        cases = load_gold_cases()
        ids = [c["id"] for c in cases]
        assert ids == [
            "case_a_mind_only",
            "case_b_denials",
            "case_c_inability",
            "case_d_physical_regression",
        ]

    def test_case_d_physical_regression_offline(self):
        case_d = _get_case("case_d_physical_regression")
        orchestrator = PipelineOrchestrator(ner=StubFragmentNER(), mock_mode=True)
        profile = orchestrator.extract_profile(case_d["narrative"], section_id=None)

        assert "stomach" in [s.lower() for s in profile.location]
        assert any("burning pain" in s.lower() for s in profile.sensation)
        assert any("after eating" in s.lower() for s in profile.modality_agg)
        assert any("warm drinks" in s.lower() for s in profile.modality_amel)
        assert any("nausea" in s.lower() for s in profile.negated)
        assert profile.concomitant == []

    def test_case_b_explicit_denials_and_positive_anxiety(self):
        case_b = _get_case("case_b_denials")
        orchestrator = PipelineOrchestrator(ner=StubFragmentNER(), mock_mode=True)
        profile = orchestrator.extract_profile(case_b["narrative"], section_id=1)

        neg_low = " ".join(profile.negated).lower()
        ment_low = [m.lower() for m in profile.mental]
        assert "fear of heights" in neg_low
        assert "weeping" in neg_low
        assert any("anxious in crowds" in m for m in ment_low)

    @pytest.mark.xfail(
        strict=True, reason="Pending WP1: remove can't/cannot from _NEGATION_CUE_RE"
    )
    def test_wp1_case_a_and_c_zero_negation_false_positives(self):
        summary = evaluate_pipeline_on_gold(mode="stub_pipeline")
        assert summary["negation_false_positives"] == 0

    @pytest.mark.xfail(
        strict=True,
        reason="Pending WP2: implement span_repair for dangling/modifier spans",
    )
    def test_wp2_zero_spans_end_in_function_word(self):
        summary = evaluate_pipeline_on_gold(mode="stub_pipeline")
        assert summary["function_word_ending_pct"] == 0.0

    @pytest.mark.xfail(
        strict=True,
        reason="Pending WP4: mind-only narrative must remap CONC -> MENT and extract modalities",
    )
    def test_wp4_case_a_modalities_and_no_conc(self):
        case_a = _get_case("case_a_mind_only")
        orchestrator = PipelineOrchestrator(ner=StubFragmentNER(), mock_mode=True)
        profile = orchestrator.extract_profile(case_a["narrative"], section_id=1)

        assert profile.concomitant == []
        assert len(profile.modality_agg) >= 2
        assert any("friends" in m.lower() for m in profile.modality_amel)

    @pytest.mark.xfail(
        strict=True,
        reason="Pending WP5/WP6: tier-1 must reject idiom 'back' and bare 'alone'",
    )
    def test_wp5_wp6_tier1_rejects_back_and_bare_alone_and_keeps_both_fears(self):
        case_a = _get_case("case_a_mind_only")
        slots = extract_slots_heuristic(case_a["narrative"])
        assert "back" not in [loc.lower() for loc in slots.get("location", [])]
        assert "alone" not in [m.lower() for m in slots.get("mental", [])]

        ment_all = extract_all_slots(
            case_a["narrative"], mock_mode=True, is_llm_online=False
        )
        assert "alone" not in [m.lower() for m in ment_all.get("mental", [])]

    @pytest.mark.xfail(
        strict=True,
        reason="Pending WP1-WP6: Case A MENT recall >= 0.80 and modality recall >= 0.80",
    )
    def test_overall_gold_acceptance_recall_targets(self):
        summary = evaluate_pipeline_on_gold(mode="stub_pipeline")
        case_a_stats = next(
            c for c in summary["cases"] if c["case_id"] == "case_a_mind_only"
        )
        assert case_a_stats["per_dimension"]["MENT"]["recall"] >= 0.80
        assert summary["dimensions"]["MOD_AGG"]["recall"] >= 0.80
        assert summary["dimensions"]["MOD_AMEL"]["recall"] >= 0.80
        assert summary["dimensions"]["TEMP"]["recall"] >= 0.80
        assert summary["function_word_ending_pct"] == 0.0
