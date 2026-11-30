"""TDD unit tests for P1 clause negation, slot extraction calibration, and hybrid arbitration."""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List

import pytest

from src.chatbot.prompts import RESOLVER_SYSTEM_PROMPT
from src.chatbot.slot_extractor import (
    extract_all_slots,
    extract_slots_clinicalbert,
    extract_slots_heuristic,
)
from src.chatbot.state_machine import IntakeState
from src.models.ensemble import EnsembleNER
from src.pipeline.hybrid_orchestrator import HybridPipelineOrchestrator
from src.models.resolver import SymptomResolver


class TestClauseNegationAndModalitySeparation:
    """Verify Tier 1 & unified extraction handle negations and mixed modalities per clause."""

    def test_tier1_ignores_negated_symptoms_without_dropping_positive_ones(self):
        utterance = "Doctor, I feel severe anxiety every morning, " "but no nausea, no fever, and no headache."
        slots = extract_slots_heuristic(utterance, current_state=IntakeState.MENTAL)

        assert "anxiety" in slots.get("mental", [])
        assert "morning" in slots.get("temporal", [])
        assert "nausea" not in slots.get("concomitant", [])
        assert "fever" not in slots.get("concomitant", [])
        assert "head" not in slots.get("location", [])

    def test_mixed_worse_and_better_modalities_in_same_utterance_both_captured(self):
        utterance = "My headache is worse with heat, better with cold compresses."
        slots = extract_slots_heuristic(utterance, current_state=IntakeState.MODALITY)

        assert "heat" in slots.get("modality_agg", [])
        assert "cold" in slots.get("modality_amel", [])

    def test_mixed_better_then_worse_with_and_conjunction(self):
        utterance = "Warmth soothes it and motion makes it worse."
        slots = extract_slots_heuristic(utterance, current_state=IntakeState.MODALITY)

        assert any("warm" in v for v in slots.get("modality_amel", []))
        assert any("motion" in v for v in slots.get("modality_agg", []))

    def test_negated_relief_phrase_does_not_populate_amelioration(self):
        utterance = "Heat does not help and cold gives no relief."
        slots = extract_slots_heuristic(utterance, current_state=IntakeState.MODALITY)

        assert "heat" not in slots.get("modality_amel", [])
        assert "cold" not in slots.get("modality_amel", [])

    def test_tier2_retains_calibrated_mid_confidence_and_drops_negated_entities(self):
        class StubNER:
            def extract_entities(self, text: str) -> List[Dict[str, Any]]:
                idx_throb = text.index("throbbing")
                idx_nausea = text.index("nausea")
                return [
                    {
                        "text": "throbbing",
                        "label": "SEN",
                        "start": idx_throb,
                        "end": idx_throb + 9,
                        "confidence": 0.48,  # Previously dropped by rigid 0.70 cutoff
                    },
                    {
                        "text": "nausea",
                        "label": "CONC",
                        "start": idx_nausea,
                        "end": idx_nausea + 6,
                        "confidence": 0.85,
                    },
                ]

        class StubOrchestrator:
            ner = StubNER()

        text = "I have throbbing pain but no nausea."
        slots = extract_slots_clinicalbert(text, orchestrator=StubOrchestrator())
        assert "throbbing" in slots.get("sensation", [])
        assert "nausea" not in slots.get("concomitant", [])

    def test_extract_all_slots_uses_tier2_when_tier1_and_llm_offline(self):
        class StubNER:
            def extract_entities(self, text: str) -> List[Dict[str, Any]]:
                s = text.index("photophobia")
                return [
                    {
                        "text": "photophobia",
                        "label": "CONC",
                        "start": s,
                        "end": s + len("photophobia"),
                        "confidence": 0.45,
                    }
                ]

        class StubOrchestrator:
            ner = StubNER()

        slots = extract_all_slots(
            "Patient reports marked photophobia after sunset.",
            orchestrator=StubOrchestrator(),
            mock_mode=False,
            is_llm_online=False,
        )
        assert "photophobia" in slots.get("concomitant", [])


class TestResolverCooldownAndPromptAndHybridArbitration:
    """Verify cooldown-based Ollama retry, safe sentence splitting, and offset-aware hybrid arbitration."""

    def test_resolver_system_prompt_specifies_negated_and_chief_complaint(self):
        assert "negated" in RESOLVER_SYSTEM_PROMPT.lower()
        assert "chief_complaint" in RESOLVER_SYSTEM_PROMPT.lower()

    def test_resolver_recovers_after_cooldown_without_permanent_false_latch(self, monkeypatch):
        resolver = SymptomResolver(mock_mode=False)
        resolver._retry_cooldown_seconds = 0.05

        attempts = {"count": 0}

        class DummyResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {
                        "response": json.dumps(
                            {
                                "chief_complaint": "headache",
                                "location": ["temples"],
                                "sensation": ["throbbing"],
                                "modality_agg": [],
                                "modality_amel": [],
                                "concomitant": [],
                                "temporal": [],
                                "mental": [],
                                "negated": ["nausea"],
                            }
                        )
                    }
                ).encode("utf-8")

        class DummyOpener:
            def open(self, req, timeout=None):
                attempts["count"] += 1
                if attempts["count"] == 1:
                    raise OSError("Ollama still booting")
                return DummyResp()

        monkeypatch.setattr("urllib.request.build_opener", lambda *args: DummyOpener())

        # First call fails -> deterministic fallback, sets failed timestamp
        p1 = resolver.resolve("Throbbing temples, no nausea.", raw_entities=[])
        assert attempts["count"] == 1
        assert p1.location == []

        # Wait past short cooldown -> next call retries and succeeds via Ollama
        time.sleep(0.08)
        p2 = resolver.resolve("Throbbing temples, no nausea.", raw_entities=[])
        assert attempts["count"] == 2
        assert p2.location == ["temples"]
        assert p2.negated == ["nausea"]

    def test_mock_resolve_does_not_split_time_abbreviation_and_handles_offset_negation(self):
        resolver = SymptomResolver(mock_mode=True)
        transcript = "Waking at 3 a.m. with severe vertigo. No nausea at first, but later vertigo."
        idx_neg_nausea = transcript.index("nausea")
        idx_pos_vertigo = transcript.rindex("vertigo")

        raw_entities = [
            {
                "text": "nausea",
                "label": "CONC",
                "start": idx_neg_nausea,
                "end": idx_neg_nausea + 6,
            },
            {
                "text": "vertigo",
                "label": "CONC",
                "start": idx_pos_vertigo,
                "end": idx_pos_vertigo + 7,
            },
        ]
        profile = resolver.resolve(transcript, raw_entities=raw_entities)
        assert "3 a.m." in profile.chief_complaint
        assert "nausea" in profile.negated
        assert "vertigo" in profile.concomitant

    def test_hybrid_arbitration_uses_offsets_for_duplicate_term_negation(self):
        narrative = "No headache at noon, yet severe throbbing headache at night."
        neg_start = narrative.index("headache")
        pos_start = narrative.rindex("headache")

        ens = EnsembleNER(mock_mode=True)
        hybrid = HybridPipelineOrchestrator(ensemble=ens, mock_mode=True)

        candidates = [
            {
                "text": "headache",
                "label": "LOC",
                "start": neg_start,
                "end": neg_start + 8,
                "confidence": 0.9,
                "votes": 3,
                "total_models": 3,
                "is_unanimous": True,
            },
            {
                "text": "headache",
                "label": "LOC",
                "start": pos_start,
                "end": pos_start + 8,
                "confidence": 0.95,
                "votes": 3,
                "total_models": 3,
                "is_unanimous": True,
            },
        ]
        res = hybrid.arbitrate_candidates(narrative, candidates)
        assert "headache" in res.arbitrated_profile["LOC"]
        assert "headache" in res.negated_entities

    def test_negation_terminates_before_temporal_and_reroutes_mislabeled_amelioration(self):
        from src.chatbot.slot_extractor import sanitize_extracted_slots
        from src.models.text_rules import is_span_negated

        text = "My headache is better with cold, and I have no nausea at 3 a.m."
        assert (
            is_span_negated(text, "nausea", span_start=text.index("nausea"), span_end=text.index("nausea") + 6) is True
        )
        assert (
            is_span_negated(text, "3 a.m.", span_start=text.index("3 a.m."), span_end=text.index("3 a.m.") + 6) is False
        )

        sanitized = sanitize_extracted_slots(
            {"modality_agg": ["worse with heat", "better with cold"], "modality_amel": ["cold"]}
        )
        assert sanitized["modality_agg"] == ["worse with heat"]
        assert "better with cold" in sanitized["modality_amel"]
