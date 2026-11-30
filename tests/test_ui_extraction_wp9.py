"""Unit and AppTest verification for WP9 UI highlight and provenance fixes (V11, V13)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

os.environ["KENT_MOCK_PIPELINE"] = "1"

from src.dashboard.components.extraction_preview import build_highlighted_narrative_html
from src.dashboard.views.step1_paste import build_text_extracted_items
from src.data.bio_tagger import BIOTagger
from src.models.case import ClinicalCase

_REPO_ROOT = Path(__file__).resolve().parent.parent
_APP_PATH = str(_REPO_ROOT / "src" / "dashboard" / "app.py")
_GOLD_PATH = _REPO_ROOT / "tests" / "fixtures" / "extraction_gold.json"


@pytest.fixture(autouse=True)
def mock_app_env(monkeypatch):
    """Ensure fast offline mock execution for UI extraction tests."""
    monkeypatch.setenv("KENT_MOCK_PIPELINE", "1")


def test_align_entity_offsets_selects_occurrence_closest_to_hint():
    """Repeated phrases should align to the occurrence nearest hint_pos."""
    text = "I weep when alone in the morning, and later at night I am afraid of being alone in the house."
    second_idx = text.rfind("alone")
    tagger = BIOTagger(allow_unknown_labels=True)

    aligned = tagger.align_entity_offsets(
        text,
        {"text": "alone", "label": "mental", "hint_pos": second_idx},
    )
    assert aligned is not None
    assert aligned.start == second_idx
    assert text[aligned.start : aligned.end] == "alone"


def test_build_text_extracted_items_no_fake_confidence_and_no_loose_substring():
    """Missing spans must yield confidence=None instead of 0.90, and no loose substring match."""
    text = "I have fear of failing at work and feel worse in the evening."
    profile = SimpleNamespace(
        location=[],
        sensation=[],
        modality_agg=["worse in the evening"],
        modality_amel=[],
        concomitant=[],
        temporal=["evening"],
        mental=["fear", "fear of failing at work"],
        extraction_mode="llm",
    )
    raw_spans = [
        {
            "text": "worse in the evening",
            "label": "MOD_AGG",
            "labels": ["MOD_AGG", "TEMP"],
            "start": text.index("worse in the evening"),
            "end": text.index("worse in the evening") + len("worse in the evening"),
            "confidence": 0.87,
            "origin": "rule",
        },
        {
            "text": "fear of failing at work",
            "label": "MENT",
            "labels": ["MENT"],
            "start": text.index("fear of failing at work"),
            "end": text.index("fear of failing at work")
            + len("fear of failing at work"),
            "confidence": 0.91,
            "origin": "encoder",
        },
    ]

    items = build_text_extracted_items(
        text, profile, raw_spans=raw_spans, origin="text"
    )

    ment_items = {it["text"]: it for it in items["mental"]}
    # "fear" must NOT match the longer "fear of failing at work" span via substring
    assert ment_items["fear"]["confidence"] is None
    assert ment_items["fear"]["origin"] == "llm"
    assert ment_items["fear"]["start"] == text.index("fear")

    assert ment_items["fear of failing at work"]["confidence"] == pytest.approx(0.91)
    assert ment_items["fear of failing at work"]["origin"] == "encoder"

    agg_item = items["modality_agg"][0]
    assert agg_item["secondary_labels"] == ["TEMP"]
    assert agg_item["confidence"] == pytest.approx(0.87)

    temp_item = items["temporal"][0]
    assert temp_item["confidence"] is None
    assert temp_item["start"] == text.index("evening")


def test_build_highlighted_narrative_html_secondary_badge_and_partial_overlap():
    """Identical [start, end) spans merge into secondary tag; partial overlaps stay greedy."""
    text = "Everything feels worse in the evening around dusk when irritable."
    s_agg = text.index("worse in the evening around dusk")
    e_agg = s_agg + len("worse in the evening around dusk")

    html = build_highlighted_narrative_html(
        text,
        [
            {
                "start": s_agg,
                "end": e_agg,
                "code": "MOD_AGG",
                "secondary_codes": ["TEMP"],
            },
            {
                "start": s_agg,
                "end": e_agg,
                "code": "TEMP",
            },
        ],
    )
    assert '<span class="mark-tag">MOD_AGG</span>' in html
    assert '<span class="mark-tag mark-tag-secondary">TEMP</span>' in html
    assert html.count("<mark ") == 1


def test_case_snapshot_shows_dash_when_confidence_unavailable():
    """Case snapshot must display '-' instead of a fabricated percentage when confidence is None."""

    def _run():
        import streamlit as st
        from src.chatbot.dialogue_manager import DialogueManager
        from src.dashboard.components.case_snapshot import render_case_snapshot
        from src.models.case import ClinicalCase

        case = ClinicalCase(
            dimensions={
                "location": [],
                "sensation": [],
                "modality_agg": [],
                "modality_amel": [],
                "concomitant": [],
                "temporal": [],
                "mental": ["irritable over small things"],
            },
            extraction_meta={
                "source": "paste",
                "items": {
                    "mental": [
                        {
                            "text": "irritable over small things",
                            "confidence": None,
                            "start": 0,
                            "end": 27,
                            "origin": "llm",
                        }
                    ]
                },
            },
        )
        st.session_state["current_case"] = case
        dm = DialogueManager()
        render_case_snapshot(case, dm)

    at = AppTest.from_function(_run, default_timeout=20)
    at.run()
    assert not at.exception
    captions = [c.value for c in at.caption]
    assert "Extraction confidence: -" in captions
    assert not any("90%" in cap for cap in captions)


def test_extraction_preview_renders_mind_only_caption():
    """Mind-only preview should display a neutral caption without altering dimension counts."""

    def _run():
        from src.chatbot.dialogue_manager import DialogueManager
        from src.dashboard.components.extraction_preview import (
            render_extraction_preview,
        )
        from src.models.case import ClinicalCase

        case = ClinicalCase(
            transcript="I can't sit still: I pace and feel irritable over small things.",
            dimensions={
                "location": [],
                "sensation": [],
                "modality_agg": [],
                "modality_amel": [],
                "concomitant": [],
                "temporal": [],
                "mental": ["can't sit still", "irritable over small things"],
            },
            extraction_meta={
                "source": "paste",
                "extraction_mode": "encoder_only",
                "negated": [],
                "items": {
                    "mental": [
                        {
                            "text": "can't sit still",
                            "confidence": 0.9,
                            "start": 2,
                            "end": 17,
                            "origin": "encoder",
                        }
                    ]
                },
            },
        )
        assert case.filled_dimensions_count == 1
        render_extraction_preview(case, DialogueManager())

    at = AppTest.from_function(_run, default_timeout=20)
    at.run()
    assert not at.exception
    captions = [c.value for c in at.caption]
    assert any("Location / Sensation not mentioned" in cap for cap in captions)
    html_blob = "\n".join(getattr(el, "body", "") or str(el) for el in at.get("html"))
    assert "1 of 7 captured" in html_blob
    assert "Extraction: Encoder + rules" in html_blob


def test_apptest_case_a_step1_paste_full_highlights_and_zero_denied():
    """End-to-end AppTest on Case A paste intake checks highlights, modalities, mode badge, and zero denied."""
    gold = json.loads(_GOLD_PATH.read_text(encoding="utf-8"))
    case_a = next(c for c in gold["cases"] if c["id"] == "case_a_mind_only")

    at = AppTest.from_file(_APP_PATH, default_timeout=45)
    at.run()
    assert not at.exception

    # Switch intake mode to Paste notes
    seg = at.segmented_control[0]
    seg.set_value("Paste notes").run()
    assert not at.exception

    # Fill Case A narrative and submit form
    assert len(at.text_area) >= 1
    at.text_area[0].set_value(case_a["narrative"])
    extract_btn = next((b for b in at.button if "Extract" in b.label), None)
    assert extract_btn is not None
    extract_btn.click().run()
    assert not at.exception

    case: ClinicalCase = at.session_state["current_case"]
    meta = case.extraction_meta
    assert meta.get("negated") == []
    assert meta.get("extraction_mode") == "mock"
    assert case.dimensions["modality_agg"]
    assert case.dimensions["modality_amel"]
    assert case.dimensions["temporal"]
    assert case.dimensions["mental"]

    # Ensure highlighted narrative preview is rendered cleanly with full spans and mode badge
    html_blob = "\n".join(getattr(el, "body", "") or str(el) for el in at.get("html"))
    assert "Annotated Narrative" in html_blob
    assert "Extraction: Mock" in html_blob
    assert '<mark class="dim-mark' in html_blob
    assert "Denied (Negated Findings)" not in html_blob
