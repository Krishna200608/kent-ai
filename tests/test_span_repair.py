"""WP2 unit tests: word snapping, dangling function-word repair, bare modifiers, idempotency."""

from __future__ import annotations

from scripts.score_extraction import StubFragmentNER, load_gold_cases
from src.chatbot.slot_extractor import extract_slots_clinicalbert
from src.config import get_inference_config
from src.models.ensemble import EnsembleNER
from src.models.hybrid_pipeline import HybridPipelineOrchestrator
from src.models.span_repair import repair_spans


class TestWP2SpanRepair:
    """Verify V4 fragment repair rules on Case A and synthetic edge cases."""

    def test_case_a_fragments_repair_to_full_clauses(self):
        case_a = next(c for c in load_gold_cases() if c["id"] == "case_a_mind_only")
        text = case_a["narrative"]
        cfg = get_inference_config().get("span_repair", {})

        raw = StubFragmentNER().extract_entities(text)
        repaired = repair_spans(text, raw, cfg)

        for sp in repaired:
            assert text[sp["start"] : sp["end"]] == sp["text"]

        texts = [sp["text"] for sp in repaired]
        assert "afraid of failing at work" in texts
        assert "check the door lock three or four times" in texts
        assert "memory is poor for recent events" in texts
        assert "fear that something bad will happen to my family" in texts

        afraid_item = next(
            sp for sp in repaired if sp["text"] == "afraid of failing at work"
        )
        assert afraid_item["repaired"] is True
        assert afraid_item["raw_text"] == "afraid of"

        check_item = next(
            sp
            for sp in repaired
            if sp["text"] == "check the door lock three or four times"
        )
        assert check_item["repaired"] is True
        assert check_item["raw_text"] == "check the"

        poor_item = next(
            sp for sp in repaired if sp["text"] == "memory is poor for recent events"
        )
        assert poor_item["repaired"] is True
        assert poor_item["raw_text"] == "poor"

    def test_word_snapping_sentence_boundary_and_overlap_merge(self):
        text = "She is afraid of dark. Next sentence starts here."
        raw = [
            {
                "text": "fraid of",
                "label": "MENT",
                "start": text.index("afraid") + 1,
                "end": text.index("of") + 2,
                "confidence": 0.65,
            },
            {
                "text": "dark",
                "label": "MENT",
                "start": text.index("dark"),
                "end": text.index("dark") + 4,
                "confidence": 0.70,
            },
        ]
        repaired = repair_spans(
            text, raw, get_inference_config().get("span_repair", {})
        )
        assert len(repaired) == 1
        assert repaired[0]["text"] == "afraid of dark"
        assert text[repaired[0]["start"] : repaired[0]["end"]] == "afraid of dark"
        assert "Next" not in repaired[0]["text"]
        assert repaired[0]["repaired"] is True

    def test_idempotency(self):
        case_a = next(c for c in load_gold_cases() if c["id"] == "case_a_mind_only")
        text = case_a["narrative"]
        cfg = get_inference_config().get("span_repair", {})
        raw = StubFragmentNER().extract_entities(text)

        once = repair_spans(text, raw, cfg)
        twice = repair_spans(text, once, cfg)
        assert once == twice

    def test_choke_points_hybrid_and_clinicalbert_apply_span_repair(self):
        text = "I am constantly afraid of failing at work. My memory is poor for recent events."
        slots = extract_slots_clinicalbert(
            text,
            orchestrator=type("StubOrch", (), {"ner": StubFragmentNER()})(),
        )
        assert "afraid of failing at work" in slots.get("mental", [])
        assert "memory is poor for recent events" in slots.get("mental", [])

        hybrid = HybridPipelineOrchestrator(
            ensemble=EnsembleNER(models={"stub": StubFragmentNER()}, mock_mode=True),
            mock_mode=True,
        )
        prof = hybrid.extract_profile(text)
        assert "afraid of failing at work" in prof.mental
        assert "memory is poor for recent events" in prof.mental
