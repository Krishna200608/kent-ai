"""F5 unit tests: temporal exclusions, generalized modalities, LOC idioms, and SEN band pattern."""

from __future__ import annotations

from src.chatbot.slot_extractor import extract_all_slots_with_result, extract_slots_heuristic
from src.models.modality_rules import extract_modality_and_temporal_spans


def test_temp_rejects_seasons_months_and_durations_while_keeping_clock_and_period_links():
    text = (
        "Since January last spring for three weeks I feel exhausted all day, "
        "every evening around seven my symptoms worsen, and right before my period."
    )
    slots = extract_slots_heuristic(text)
    temp_low = [t.lower() for t in slots.get("temporal", [])]
    assert not any(bad in t for t in temp_low for bad in ("january", "spring", "three weeks", "all day"))
    assert any("evening around seven" in t or "evening" in t for t in temp_low)
    assert any("period" in t for t in temp_low)


def test_ambiguous_loc_idioms_excluded_without_physical_context_while_band_sensation_kept():
    idiom_text = "Memories rush back and talking off the top of my head while replaying ideas in my head flusters me."
    slots_idiom = extract_slots_heuristic(idiom_text)
    assert slots_idiom.get("location", []) == []

    phys_text = "My jaw aches and my forehead feels like a tight band across the forehead after cold drafts."
    res_phys = extract_all_slots_with_result(phys_text, mock_mode=True, is_llm_online=False)
    assert "tight band across the forehead" in [s.lower() for s in res_phys.dimensions["sensation"]]
    assert "forehead" in [s.lower() for s in res_phys.dimensions["location"]]
    assert "head" not in [s.lower() for s in res_phys.dimensions["location"]]


def test_negated_modality_excluded_from_amel_and_sent_to_negated_and_dual_temp_preserved():
    text = (
        "Worse around 3 pm and dislike loud arguments. "
        "Getting no relief from massage and no better with warm drinks; nothing helps."
    )
    res = extract_all_slots_with_result(text, mock_mode=True, is_llm_online=False)
    assert res.dimensions["modality_amel"] == []
    assert any("loud arguments" in m for m in res.dimensions["modality_agg"])
    assert any("3 pm" in a for a in res.dimensions["modality_agg"])
    assert any("3 pm" in t for t in res.dimensions["temporal"])

    mod_spans = extract_modality_and_temporal_spans(text)
    dual = [s for s in mod_spans if "3 pm" in s["text"].lower()]
    assert dual and set(dual[0]["labels"]) == {"TEMP", "MOD_AGG"}
