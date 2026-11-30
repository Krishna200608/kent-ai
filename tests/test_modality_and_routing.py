"""WP4 unit tests: deterministic modality/temporal rules, dual labels, and CONC->MENT routing."""

from __future__ import annotations

from src.dashboard.views.step1_paste import build_text_extracted_items
from src.models.modality_rules import extract_modality_and_temporal_spans
from src.models.resolver import SymptomResolver
from src.models.span_rules import (
    apply_mind_only_concomitant_rule,
    merge_modality_and_model_spans,
)


class TestWP4ModalityAndRouting:
    """Verify V8 multi-label modality/temporal extraction and V9 mind-only CONC arbitration."""

    def test_extracts_all_natural_speech_modalities_and_temp_dual_labels(self):
        text = (
            "If someone tries to console me it makes me angrier. "
            "I feel better with close friends around, but I can't tolerate strangers when I'm low, "
            "and everything feels worse in the evening around dusk."
        )
        spans = extract_modality_and_temporal_spans(text)
        by_text = {s["text"]: s for s in spans}

        assert "console me it makes me angrier" in by_text
        assert "MOD_AGG" in by_text["console me it makes me angrier"]["labels"]

        assert "better with close friends around" in by_text
        assert by_text["better with close friends around"]["label"] == "MOD_AMEL"

        assert "strangers when I'm low" in by_text
        assert "MOD_AGG" in by_text["strangers when I'm low"]["labels"]

        assert "worse in the evening around dusk" in by_text
        dusk_ent = by_text["worse in the evening around dusk"]
        assert dusk_ent["label"] == "TEMP"
        assert dusk_ent["labels"] == ["TEMP", "MOD_AGG"]

        # Map into SymptomProfile + build_text_extracted_items -> populates BOTH TEMP & MOD_AGG
        profile = SymptomResolver(mock_mode=True).resolve(text, raw_entities=spans)
        assert "worse in the evening around dusk" in profile.temporal
        assert "worse in the evening around dusk" in profile.modality_agg

        ui_items = build_text_extracted_items(text, profile, raw_spans=spans)
        assert any(
            it["text"] == "worse in the evening around dusk"
            for it in ui_items["temporal"]
        )
        assert any(
            it["text"] == "worse in the evening around dusk"
            for it in ui_items["modality_agg"]
        )

    def test_cant_stand_and_bear_and_clock_times_respect_negation(self):
        text = "I can't stand noise and I can't bear being contradicted. I can't get better with warmth. Cold gives no relief at 3 am."
        spans = extract_modality_and_temporal_spans(text)
        agg_texts = [s["text"].lower() for s in spans if "MOD_AGG" in s["labels"]]
        amel_texts = [s["text"].lower() for s in spans if "MOD_AMEL" in s["labels"]]
        temp_texts = [s["text"].lower() for s in spans if "TEMP" in s["labels"]]

        assert "noise" in agg_texts
        assert "being contradicted" in agg_texts
        assert amel_texts == []
        assert any("3 am" in t for t in temp_texts)

    def test_mind_only_concomitant_remapped_to_mental_but_physical_kept(self):
        mind_only = [
            {
                "text": "check the door lock",
                "label": "CONC",
                "start": 0,
                "end": 19,
                "confidence": 0.7,
            },
            {
                "text": "anxiety",
                "label": "MENT",
                "start": 20,
                "end": 27,
                "confidence": 0.9,
            },
        ]
        remapped = apply_mind_only_concomitant_rule(mind_only)
        assert remapped[0]["label"] == "MENT"
        assert remapped[0]["labels"] == ["MENT"]

        physical = [
            {
                "text": "stomach",
                "label": "LOC",
                "start": 0,
                "end": 7,
                "confidence": 0.9,
            },
            {
                "text": "vertigo",
                "label": "CONC",
                "start": 10,
                "end": 17,
                "confidence": 0.8,
            },
        ]
        kept = apply_mind_only_concomitant_rule(physical)
        assert kept[1]["label"] == "CONC"

    def test_merge_modality_and_model_spans_prefers_longer_without_jaccard_dupes(self):
        text = "Worse in the evening around dusk, and if someone tries to console me it makes me angrier."
        model_ents = [
            {
                "text": "evening",
                "label": "TEMP",
                "start": text.index("evening"),
                "end": text.index("evening") + 7,
                "confidence": 0.72,
            },
            {
                "text": "makes me angrier",
                "label": "MENT",
                "start": text.index("makes me angrier"),
                "end": len(text) - 1,
                "confidence": 0.70,
            },
        ]
        rule_ents = extract_modality_and_temporal_spans(text)
        merged = merge_modality_and_model_spans(text, model_ents, rule_ents)

        # Notice 'evening' (TEMP) is NOT duplicated beside 'worse in the evening around dusk' (TEMP + MOD_AGG)
        # Wait: Jaccard("evening", "worse in the evening around dusk") is 1/6 (< 0.5), whereas char_overlap IS > 0 with matching TEMP!
        temp_spans = [m["text"] for m in merged if "TEMP" in m["labels"]]
        assert temp_spans == ["Worse in the evening around dusk"]
        # MENT 'makes me angrier' AND MOD_AGG 'console me it makes me angrier' BOTH survive cleanly!
        assert any(
            m["label"] == "MENT" and m["text"] == "makes me angrier" for m in merged
        )
        assert any(
            m["label"] == "MOD_AGG" and "console me" in m["text"] for m in merged
        )
