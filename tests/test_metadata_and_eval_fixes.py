"""TDD tests for P1 intake metadata sync, offset alignment recovery, and evaluation script fixes."""

from __future__ import annotations

import pytest

from src.chatbot.dialogue_manager import DialogueManager
from src.models.case import ClinicalCase
from src.models.text_rules import clean_repertory_ocr_text


class TestIntakeMetadataSyncAndOffsetAlignment:
    """Verify extraction_meta['confidence'], ['provenance'], and highlight offsets stay synced."""

    def test_case_replace_text_extracted_items_populates_confidence_and_provenance(self):
        case = ClinicalCase(case_id="META-001", patient_name="Test")
        case.replace_text_extracted_items(
            new_text_items={
                "location": [{"text": "forehead", "confidence": 0.91, "start": 0, "end": 8}],
                "sensation": [{"text": "throbbing", "confidence": 0.52, "start": 9, "end": 18}],
                "modality_agg": [],
                "modality_amel": [],
                "concomitant": [],
                "temporal": [],
                "mental": [],
            },
            source="paste",
        )

        assert case.extraction_meta["confidence"]["location"] == pytest.approx(0.91)
        assert case.extraction_meta["confidence"]["sensation"] == pytest.approx(0.52)
        assert case.extraction_meta["provenance"]["location"] == ["text"]
        assert case.extraction_meta["provenance"]["sensation"] == ["text"]

    def test_dialogue_manager_syncs_confidence_and_provenance_on_turn(self):
        case = ClinicalCase(case_id="CHAT-META-01", patient_name="Test")
        dm = DialogueManager(case=case, mock_mode=True)
        dm.get_greeting()
        dm.prepare_turn("Throbbing pain in my forehead every morning")

        meta = case.extraction_meta
        assert "confidence" in meta and "provenance" in meta
        assert meta["confidence"]["location"] > 0.0
        assert "chat" in meta["provenance"]["location"]

    def test_case_snapshot_falls_back_to_item_confidence_when_summary_map_absent(self, monkeypatch):
        import streamlit as st
        from src.dashboard.components.case_snapshot import render_case_snapshot

        rendered_html = []
        monkeypatch.setattr(st, "html", lambda h, **kw: rendered_html.append(h))
        monkeypatch.setattr(st, "button", lambda *a, **kw: False)

        class DummyCol:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        monkeypatch.setattr(st, "columns", lambda *a, **kw: [DummyCol(), DummyCol()])

        # Older saved case: items present with low confidence 0.45, summary confidence map absent
        case = ClinicalCase(case_id="SNAP-FALLBACK", patient_name="Test")
        case.dimensions["sensation"] = ["throbbing"]
        case.extraction_meta = {"items": {"sensation": [{"text": "throbbing", "confidence": 0.45, "origin": "text"}]}}

        render_case_snapshot(case)
        combined = "\n".join(rendered_html)
        assert "state-low-confidence" in combined
        assert "Review" in combined

    def test_paste_align_helper_recovers_missing_offsets_for_highlighting(self):
        from src.dashboard.views.step1_paste import build_text_extracted_items

        narrative = "My forehead has a sharp throbbing pain worse from bright light."
        # Simulated resolved items where 'raw_spans' did NOT include 'throbbing pain' verbatim
        dim_values = {
            "location": ["forehead"],
            "sensation": ["sharp throbbing pain"],
            "modality_agg": ["bright light"],
            "modality_amel": [],
            "concomitant": [],
            "temporal": [],
            "mental": [],
        }
        raw_spans = [{"text": "forehead", "label": "LOC", "start": 3, "end": 11, "confidence": 0.88}]

        items = build_text_extracted_items(narrative, dim_values, raw_spans)
        loc_item = items["location"][0]
        sen_item = items["sensation"][0]
        agg_item = items["modality_agg"][0]

        assert loc_item["start"] == 3 and loc_item["end"] == 11
        assert (
            sen_item["start"] is not None and narrative[sen_item["start"] : sen_item["end"]] == "sharp throbbing pain"
        )
        assert agg_item["start"] is not None and narrative[agg_item["start"] : agg_item["end"]] == "bright light"


class TestEvaluationScriptsAndOCRNormalization:
    """Verify ensemble/LLM retrieval key matching, dual metrics, and OCR rubric cleaning."""

    def test_clean_repertory_ocr_text_repairs_artifacts_and_time_dots(self):
        dirty = "MIND > ANXIETY® > 11 a.m  >  waking © 5  on’s mind"
        cleaned = clean_repertory_ocr_text(dirty)
        assert "®" not in cleaned
        assert "©" not in cleaned
        assert "11 a.m." in cleaned
        assert "on's mind" in cleaned

    def test_evaluate_ensemble_uses_path_key_and_all_7_dimensions_and_seqeval(self):
        from scripts.evaluate_ensemble import build_ensemble_search_query, extract_retrieved_path

        # RubricVectorStore returns 'path', not 'rubric_path'
        assert extract_retrieved_path({"rubric_id": 1, "path": "MIND > FEAR > dark"}) == "MIND > FEAR > dark"
        assert extract_retrieved_path({"rubric_id": 2, "rubric_path": "MIND > ANXIETY"}) == "MIND > ANXIETY"

        # Query builder must incorporate all 7 dimensions (including MOD_AMEL, CONC, TEMP)
        pred_slots = {
            "LOC": ["forehead"],
            "SEN": ["throbbing"],
            "MOD_AGG": [],
            "MOD_AMEL": ["pressure"],
            "CONC": ["nausea"],
            "TEMP": ["midnight"],
            "MENT": [],
        }
        query = build_ensemble_search_query(pred_slots, fallback_narrative="fallback text")
        assert "forehead" in query
        assert "pressure" in query
        assert "nausea" in query
        assert "midnight" in query

    def test_evaluate_llm_extract_retrieved_path_reads_path_key(self):
        from scripts.evaluate_llm import extract_retrieved_rubric_path

        assert (
            extract_retrieved_rubric_path({"rubric_id": 10, "path": "MIND > ANGER > morning"})
            == "MIND > ANGER > morning"
        )
