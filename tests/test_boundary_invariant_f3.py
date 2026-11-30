"""F3 property & unit tests for output boundary hygiene invariant across all paths."""

from __future__ import annotations

import pytest

from scripts.score_extraction import (
    StubFragmentNER,
    ends_with_function_word,
    is_bare_trigger_with_complement,
    load_gold_cases,
    starts_with_conj_or_prep,
)
from src.chatbot.slot_extractor import extract_all_slots_with_result, extract_slots_heuristic
from src.models.postprocess import enforce_boundary_invariant, postprocess_extraction, slots_to_entities
from src.models.resolver import SymptomResolver
from src.pipeline.orchestrator import PipelineOrchestrator


class _NullNER:
    mock_mode = False

    def extract_entities(self, text: str):
        return []


def test_boundary_invariant_strips_extends_drops_and_collapses_anatomy():
    """Verify F3 strips leading conj/prep, extends-or-drops dangling endings, and collapses LOC hierarchy."""
    text = (
        "My head feels like a tight band across the forehead, "
        "and being alone in the house makes it worse. "
        "I feel more at ease when walking, but I am afraid of."
    )
    noisy = [
        {
            "text": "head",
            "label": "LOC",
            "start": text.index("head"),
            "end": text.index("head") + 4,
            "confidence": 0.80,
        },
        {
            "text": "forehead",
            "label": "LOC",
            "start": text.index("forehead"),
            "end": text.index("forehead") + 8,
            "confidence": 0.90,
        },
        {
            "text": "and being alone in the house makes it worse.",
            "label": "MOD_AGG",
            "start": text.index("and being alone"),
            "end": text.index("makes it worse.") + len("makes it worse."),
            "confidence": 0.70,
        },
        {
            "text": "more at",
            "label": "MOD_AMEL",
            "start": text.index("more at"),
            "end": text.index("more at") + 7,
            "confidence": 0.65,
        },
        {
            "text": "afraid of",
            "label": "MENT",
            "start": text.index("afraid of"),
            "end": text.index("afraid of") + 9,
            "confidence": 0.65,
        },
        {
            "text": "worse",
            "label": "MOD_AGG",
            "start": text.index("makes it worse") + len("makes it "),
            "end": text.index("makes it worse") + len("makes it worse"),
            "confidence": 0.55,
        },
    ]

    cleaned = enforce_boundary_invariant(text, noisy)
    loc_texts = [e["text"] for e in cleaned if e["label"] == "LOC"]
    assert loc_texts == ["forehead"]  # "head" collapsed cleanly into "forehead"

    agg_texts = [e["text"] for e in cleaned if e["label"] == "MOD_AGG"]
    assert "being alone in the house makes it worse" in agg_texts
    assert "worse" not in agg_texts  # bare trigger dropped in favor of fuller clause span

    amel_texts = [e["text"] for e in cleaned if e["label"] == "MOD_AMEL"]
    assert len(amel_texts) == 1
    assert amel_texts[0].startswith("more at ease")

    # Dead-end dangling "afraid of." at end of sentence cannot extend past period -> dropped
    ment_texts = [e["text"] for e in cleaned if e["label"] == "MENT"]
    assert ment_texts == []

    for ent in cleaned:
        assert text[ent["start"] : ent["end"]] == ent["text"]
        assert not starts_with_conj_or_prep(ent["text"])
        assert not ends_with_function_word(ent["text"])


@pytest.mark.parametrize("split", ["gold", "dev", "heldout"])
def test_boundary_hygiene_property_across_all_splits_and_modes(split: str):
    """Property check: 0 boundary violations and exact text[start:end]==span across gold+dev+heldout."""
    cases = load_gold_cases(split=split)
    orch_rules = PipelineOrchestrator(
        ner=_NullNER(),
        resolver=SymptomResolver(mock_mode=True),
        vector_store=object(),
        ranker=object(),
        mock_mode=False,
    )
    orch_synth = PipelineOrchestrator(
        ner=StubFragmentNER(),
        resolver=SymptomResolver(mock_mode=True),
        vector_store=object(),
        ranker=object(),
        mock_mode=True,
    )

    for case in cases:
        narrative = case["narrative"]

        # 1. tier1 path via extract_slots_heuristic + postprocess_extraction
        t1_ents = slots_to_entities(narrative, extract_slots_heuristic(narrative), origin="rule")
        t1_res = postprocess_extraction(
            narrative,
            t1_ents,
            mode="chat",
            repair=True,
            inject_modalities=False,
            filter_negation=True,
            sanitize_slots=True,
        )
        # 2. chat path
        chat_res = extract_all_slots_with_result(narrative, mock_mode=True, is_llm_online=False)
        # 3. tier1+rules path
        rules_prof = orch_rules.extract_profile(narrative, section_id=1)
        # 4. synthetic_repair path
        synth_prof = orch_synth.extract_profile(narrative, section_id=1)

        for label, ents in [
            ("tier1", t1_res.active_entities),
            ("chat", chat_res.active_entities),
            ("tier1+rules", rules_prof.raw_entities),
            ("synthetic_repair", synth_prof.raw_entities),
        ]:
            for ent in ents:
                span = ent["text"]
                s = ent.get("start")
                e = ent.get("end")
                assert s is not None and e is not None, f"{label} missing offsets on {ent!r}"
                assert narrative[s:e] == span, f"{label} slice mismatch: {narrative[s:e]!r} != {span!r}"
                assert not starts_with_conj_or_prep(span), f"{label} leading conj/prep in {span!r}"
                assert not ends_with_function_word(span), f"{label} trailing function word in {span!r}"
                assert not is_bare_trigger_with_complement(narrative, span), f"{label} bare trigger {span!r}"

        for label, slot_groups in [
            ("tier1", t1_res.dimensions.values()),
            ("chat", chat_res.dimensions.values()),
            (
                "tier1+rules",
                [
                    rules_prof.location,
                    rules_prof.sensation,
                    rules_prof.modality_agg,
                    rules_prof.modality_amel,
                    rules_prof.concomitant,
                    rules_prof.temporal,
                    rules_prof.mental,
                ],
            ),
            (
                "synthetic_repair",
                [
                    synth_prof.location,
                    synth_prof.sensation,
                    synth_prof.modality_agg,
                    synth_prof.modality_amel,
                    synth_prof.concomitant,
                    synth_prof.temporal,
                    synth_prof.mental,
                ],
            ),
        ]:
            for grp in slot_groups:
                for sp in grp:
                    assert not starts_with_conj_or_prep(sp), f"{label} slot leading conj/prep in {sp!r}"
                    assert not ends_with_function_word(sp), f"{label} slot trailing function word in {sp!r}"
                    assert not is_bare_trigger_with_complement(narrative, sp), f"{label} slot bare trigger {sp!r}"
