"""Tests for WP11 unified extraction post-processing pipeline (V12)."""

from __future__ import annotations

from typing import Any, Dict, List

from src.chatbot.slot_extractor import (
    _content_token_set,
    extract_all_slots,
    extract_slots_clinicalbert,
    sanitize_extracted_slots,
)
from src.models.ensemble import EnsembleNER
from src.pipeline.hybrid_orchestrator import HybridPipelineOrchestrator
from src.models.postprocess import (
    entities_to_dimension_slots,
    filter_negated_entities,
    postprocess_extraction,
    sanitize_dimension_slots,
    slots_to_entities,
)
from src.models.resolver import SymptomResolver
from src.pipeline.orchestrator import PipelineOrchestrator


def test_postprocess_extraction_pipeline_unifies_repair_floor_modality_conc_and_negation():
    """Single call executes repair, floor gating, modality merge, CONC->MENT, and negation split."""
    text = (
        "I am afraid of failing at work, feel worse in the evening around dusk, "
        "check the door lock, and have no fever."
    )
    raw = [
        {
            "text": "afraid of",
            "label": "MENT",
            "start": text.index("afraid of"),
            "end": text.index("afraid of") + len("afraid of"),
            "confidence": 0.85,
        },
        {
            "text": "random noise",
            "label": "SEN",
            "start": 0,
            "end": 1,
            "confidence": 0.12,
        },
        {
            "text": "check the",
            "label": "CONC",
            "start": text.index("check the"),
            "end": text.index("check the") + len("check the"),
            "confidence": 0.72,
        },
        {
            "text": "fever",
            "label": "CONC",
            "start": text.index("fever"),
            "end": text.index("fever") + len("fever"),
            "confidence": 0.90,
        },
    ]

    pp = postprocess_extraction(text, raw, mode="pipeline")
    assert "fever" in pp.negated
    assert not pp.dimensions["concomitant"]
    assert not pp.dimensions["sensation"]
    assert any("afraid of failing at work" in m for m in pp.dimensions["mental"])
    assert any("door lock" in m for m in pp.dimensions["mental"])
    assert any("evening around dusk" in a for a in pp.dimensions["modality_agg"])
    assert any("evening around dusk" in t for t in pp.dimensions["temporal"])


def test_postprocess_extraction_hybrid_preserves_contested_and_sanitizes_slots():
    """Hybrid mode retains sub-floor contested spans while applying repair, modalities, and subsumption."""
    text = "I have fear of failing at work and fear of being alone in the house."
    entities = [
        {
            "text": "fear of failing at work",
            "label": "MENT",
            "start": text.index("fear of failing at work"),
            "end": text.index("fear of failing at work") + len("fear of failing at work"),
            "confidence": 0.30,
            "votes": 1,
            "is_unanimous": False,
            "contested": True,
        },
        {
            "text": "fear of being alone in the house",
            "label": "MENT",
            "start": text.index("fear of being alone in the house"),
            "end": text.index("fear of being alone in the house") + len("fear of being alone in the house"),
            "confidence": 0.88,
            "votes": 3,
            "is_unanimous": True,
            "contested": False,
        },
    ]

    pp = postprocess_extraction(text, entities, mode="hybrid")
    assert len(pp.dimensions["mental"]) == 2
    contested_flags = [e.get("contested") for e in pp.active_entities]
    assert True in contested_flags


def test_parity_across_pipeline_hybrid_resolver_and_chat_paths(tmp_path):
    """Paste, hybrid, direct resolver, and chat slot extractor share post-processing rules."""
    narrative = (
        "I can't tolerate strangers when I'm low, I'm afraid of failing at work, "
        "and everything feels worse in the evening around dusk, but no headache."
    )

    class StubNER:
        mock_mode = False

        def extract_entities(self, text: str) -> List[Dict[str, Any]]:
            return [
                {
                    "text": "afraid of failing at work",
                    "label": "MENT",
                    "start": text.index("afraid of failing at work"),
                    "end": text.index("afraid of failing at work") + len("afraid of failing at work"),
                    "confidence": 0.91,
                },
                {
                    "text": "headache",
                    "label": "LOC",
                    "start": text.index("headache"),
                    "end": text.index("headache") + len("headache"),
                    "confidence": 0.88,
                },
            ]

    paste_orch = PipelineOrchestrator(
        ner=StubNER(),
        resolver=SymptomResolver(mock_mode=True),
        vector_store=object(),
        ranker=object(),
        mock_mode=False,
    )
    paste_profile = paste_orch.extract_profile(narrative)

    class StubEnsemble(EnsembleNER):
        def __init__(self):
            self.mock_mode = False
            self.models = {"m1": StubNER()}

        def extract_entities(
            self,
            text: str,
            min_votes: int = 1,
            min_confidence: float = 0.38,
        ) -> List[Dict[str, Any]]:
            return [
                {
                    "text": "afraid of failing at work",
                    "label": "MENT",
                    "labels": ["MENT"],
                    "start": text.index("afraid of failing at work"),
                    "end": text.index("afraid of failing at work") + len("afraid of failing at work"),
                    "confidence": 0.91,
                    "votes": 2,
                    "total_models": 2,
                    "is_unanimous": True,
                },
                {
                    "text": "headache",
                    "label": "LOC",
                    "labels": ["LOC"],
                    "start": text.index("headache"),
                    "end": text.index("headache") + len("headache"),
                    "confidence": 0.88,
                    "votes": 2,
                    "total_models": 2,
                    "is_unanimous": True,
                },
            ]

    hybrid_orch = HybridPipelineOrchestrator(
        ensemble=StubEnsemble(),
        vector_store=object(),
        ranker=object(),
        mock_mode=False,
    )
    hybrid_orch.fallback_resolver = SymptomResolver(mock_mode=True)
    hybrid_profile = hybrid_orch.extract_profile(narrative)

    chat_slots = extract_all_slots(
        narrative,
        orchestrator=type("Obj", (), {"ner": StubNER()})(),
        mock_mode=False,
        is_llm_online=False,
    )

    for prof in (paste_profile, hybrid_profile):
        assert any("strangers" in m.lower() for m in prof.modality_agg)
        assert any("evening around dusk" in m.lower() for m in prof.modality_agg)
        assert any("evening around dusk" in t.lower() for t in prof.temporal)
        assert any("failing at work" in m.lower() for m in prof.mental)
        assert "headache" in [n.lower() for n in prof.negated]
        assert not prof.location

    assert any("strangers" in m for m in chat_slots["modality_agg"])
    assert any("evening around dusk" in m for m in chat_slots["modality_agg"])
    assert any("evening around dusk" in t for t in chat_slots["temporal"])
    assert any("failing at work" in m for m in chat_slots["mental"])
    assert "headache" not in chat_slots["location"]


def test_legacy_wrappers_and_sensation_vs_agg_guard():
    """Wrapper functions stay compatible and agg phrases with explicit triggers are preserved."""
    sanitized = sanitize_extracted_slots(
        {
            "modality_agg": ["sharp, electric stabs", "worse from tight collar"],
            "sensation": [],
        }
    )
    assert "sharp, electric stabs" in sanitized["sensation"]
    assert "worse from tight collar" in sanitized["modality_agg"]

    preserved = sanitize_dimension_slots({"mental": ["Utterly hopeless", "hopeless"]}, preserve_case=True)
    assert preserved["mental"] == ["Utterly hopeless"]
    assert _content_token_set("hopelessness") == {"hopeless"}

    text = "I feel sharp throbbing pain in my temple."
    ents = slots_to_entities(text, {"location": ["temple"], "sensation": ["throbbing pain"]})
    assert all(e["start"] is not None and e["end"] is not None for e in ents)
    dims = entities_to_dimension_slots(ents)
    assert dims["location"] == ["temple"]
    active, negated = filter_negated_entities(text, ents)
    assert len(active) == 2 and negated == []

    # Tier-2 clinicalbert thin wrapper still works via postprocess_extraction
    class Tier2Stub:
        ner = type(
            "N",
            (),
            {
                "extract_entities": lambda self, t: [
                    {
                        "text": "throbbing pain",
                        "label": "SEN",
                        "start": t.index("throbbing pain"),
                        "end": t.index("throbbing pain") + len("throbbing pain"),
                        "confidence": 0.77,
                    }
                ]
            },
        )()

    t2 = extract_slots_clinicalbert(text, orchestrator=Tier2Stub())
    assert t2["sensation"] == ["throbbing pain"]


def test_f2_chat_postprocess_defaults_offsets_and_modalities():
    """F2: extract_all_slots_with_result enables repair, modalities, floor, and exact offsets."""
    from src.chatbot.slot_extractor import extract_all_slots_with_result

    text = "Anxiety when alone, everything feels worse in the evening around dusk."
    res = extract_all_slots_with_result(text, mock_mode=True, is_llm_online=False)
    for ent in res.active_entities:
        if ent.get("start") is not None and ent.get("end") is not None:
            assert text[ent["start"] : ent["end"]] == ent["text"]
    assert any("evening around dusk" in m for m in res.dimensions["modality_agg"])
    assert any("evening around dusk" in t for t in res.dimensions["temporal"])
    assert res.dimensions["concomitant"] == []
