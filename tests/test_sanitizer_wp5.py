"""WP5 regression tests: token-subset subsumption in sanitize_extracted_slots (V2)."""

from __future__ import annotations

from src.chatbot.slot_extractor import sanitize_extracted_slots


class TestWP5SanitizerTokenSubset:
    """Verify distinct shared-stem symptoms survive while true subsets are subsumed."""

    def test_distinct_fear_objects_both_survive_subsumption(self):
        slots = {
            "mental": [
                "fear of failing at work",
                "fear of being alone in the house after dark",
                "afraid of being alone",
                "fear",
            ]
        }
        cleaned = sanitize_extracted_slots(slots)
        ment = cleaned["mental"]
        assert "fear of failing at work" in ment
        assert "fear of being alone in the house after dark" in ment
        # Bare subset "fear" IS strictly a token subset -> dropped cleanly
        assert "fear" not in ment

    def test_distinct_shared_stem_phrases_survive(self):
        slots = {
            "mental": [
                "fear of evil",
                "fear of darkness",
                "sad",
                "sadistic impulses",
            ],
            "modality_agg": [
                "worse in the evening around dusk",
                "worse in the evening",
            ],
        }
        cleaned = sanitize_extracted_slots(slots)
        assert set(cleaned["mental"]) == {
            "fear of evil",
            "fear of darkness",
            "sad",
            "sadistic impulses",
        }
        assert cleaned["modality_agg"] == ["worse in the evening around dusk"]

    def test_keeps_sensation_vs_agg_and_worse_alone_logic(self):
        slots = {
            "modality_agg": [
                "sharp pain",
                "worse alone",
                "alone",
                "better with warmth",
            ],
            "mental": ["alone", "anxiety"],
        }
        cleaned = sanitize_extracted_slots(slots)
        assert "sharp pain" in cleaned["sensation"]
        assert "better with warmth" in cleaned["modality_amel"]
        assert cleaned["modality_agg"] == ["worse alone"]
        assert cleaned["mental"] == ["anxiety"]
