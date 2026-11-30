"""WP6 unit tests: location idiom exclusions, bare 'alone' removal, and mental phrase patterns."""

from __future__ import annotations

from scripts.score_extraction import load_gold_cases
from src.chatbot.slot_extractor import extract_all_slots, extract_slots_heuristic


class TestWP6VocabIdiomsAndPatterns:
    """Verify V3 idiom exclusions, pattern matching, and 'alone' scoping in Tier 1."""

    def test_tier1_ignores_idiomatic_location_words_but_keeps_anatomical_ones(self):
        text_idioms = (
            "They are talking about me behind my back. We went back and forth. "
            "On the other hand, we had a heart to heart back then; it's all in my head."
        )
        slots = extract_slots_heuristic(text_idioms)
        locs = [loc.lower() for loc in slots.get("location", [])]
        assert "back" not in locs
        assert "hand" not in locs
        assert "heart" not in locs
        assert "head" not in locs

        text_real = "They talked behind my back, and I have burning pain in my lower back and head."
        slots_real = extract_slots_heuristic(text_real)
        locs_real = [loc.lower() for loc in slots_real.get("location", [])]
        assert "back" in locs_real
        assert "head" in locs_real

    def test_bare_alone_not_emitted_as_mental_only_patterns_or_worse_alone(self):
        slots_bare = extract_slots_heuristic("I walk alone outside every afternoon.")
        assert "alone" not in [m.lower() for m in slots_bare.get("mental", [])]

        slots_fear = extract_slots_heuristic(
            "I am afraid of being alone in the house after dark."
        )
        assert "alone" not in [m.lower() for m in slots_fear.get("mental", [])]
        assert any(
            "afraid of being alone" in m.lower() for m in slots_fear.get("mental", [])
        )

        slots_worse = extract_slots_heuristic("I feel much worse when alone.")
        assert "alone" not in [m.lower() for m in slots_worse.get("mental", [])]
        assert any("alone" in a.lower() for a in slots_worse.get("modality_agg", []))

    def test_tier1_extracts_full_mental_phrases_on_gold_case_a(self):
        case_a = next(c for c in load_gold_cases() if c["id"] == "case_a_mind_only")
        cleaned = extract_all_slots(
            case_a["narrative"], mock_mode=True, is_llm_online=False
        )
        ment = [m.lower() for m in cleaned.get("mental", [])]

        assert "back" not in [loc.lower() for loc in cleaned.get("location", [])]
        assert "alone" not in ment
        assert any("afraid of failing" in m for m in ment)
        assert any("afraid of being alone" in m for m in ment)
        assert any("weep easily" in m for m in ment)
        assert any("mind goes blank" in m for m in ment)
        assert any("check the door lock" in m for m in ment)
        assert any("anticipatory anxiety" in m for m in ment)
