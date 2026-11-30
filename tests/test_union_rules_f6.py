"""F6 unit tests: union_rules safety net (origin='rule', conf=0.50) and model preference."""

from __future__ import annotations

from typing import Any, Dict, List

from streamlit.testing.v1 import AppTest

from src.config import get_inference_config
from src.models.postprocess import postprocess_extraction
from src.models.span_rules import union_model_and_rule_spans


def test_union_rules_config_enabled_by_default():
    cfg = get_inference_config()
    assert cfg.get("union_rules") is True


def test_union_model_and_rule_spans_prefers_high_conf_model_and_rescues_missing_with_rule():
    text = "I feel irritable over small things and worse from bright light."
    model_spans: List[Dict[str, Any]] = [
        {
            "text": "irritable over small things",
            "label": "MENT",
            "labels": ["MENT"],
            "start": text.index("irritable"),
            "end": text.index("irritable") + len("irritable over small things"),
            "confidence": 0.72,
        }
    ]
    rule_spans: List[Dict[str, Any]] = [
        {
            "text": "irritable over small things",
            "label": "MENT",
            "labels": ["MENT"],
            "start": text.index("irritable"),
            "end": text.index("irritable") + len("irritable over small things"),
            "confidence": 0.50,
            "origin": "rule",
        },
        {
            "text": "bright light",
            "label": "MOD_AGG",
            "labels": ["MOD_AGG"],
            "start": text.index("bright light"),
            "end": text.index("bright light") + len("bright light"),
            "confidence": 0.50,
            "origin": "rule",
        },
    ]

    unioned = union_model_and_rule_spans(text, model_spans, rule_spans, min_confidence=0.38)
    by_txt = {e["text"]: e for e in unioned}
    assert by_txt["irritable over small things"]["origin"] == "model"
    assert by_txt["irritable over small things"]["confidence"] == 0.72
    assert by_txt["bright light"]["origin"] == "rule"
    assert by_txt["bright light"]["confidence"] == 0.50


def test_postprocess_pipeline_unions_rules_when_encoder_misses_mental_or_modality():
    text = "I can't tolerate loud arguments and feel bitter envy toward coworkers."
    # Simulate weak encoder that misses both spans completely
    pp = postprocess_extraction(text, [], mode="pipeline")
    assert any("loud arguments" in m for m in pp.dimensions["modality_agg"])
    assert any("bitter envy" in m for m in pp.dimensions["mental"])
    assert all(e.get("origin") == "rule" for e in pp.active_entities)
    assert all(e.get("confidence") == 0.50 for e in pp.active_entities)


def test_ui_extraction_preview_surfaces_rule_vs_model_origin_tooltips():
    def _run():
        from src.chatbot.dialogue_manager import DialogueManager
        from src.dashboard.components.extraction_preview import render_extraction_preview
        from src.models.case import ClinicalCase

        case = ClinicalCase(
            transcript="Afraid of failing at work and bright light hurts.",
            dimensions={
                "location": [],
                "sensation": [],
                "modality_agg": ["bright light"],
                "modality_amel": [],
                "concomitant": [],
                "temporal": [],
                "mental": ["afraid of failing at work"],
            },
            extraction_meta={
                "source": "paste",
                "extraction_mode": "encoder_only",
                "negated": [],
                "items": {
                    "mental": [
                        {
                            "text": "afraid of failing at work",
                            "confidence": 0.85,
                            "start": 0,
                            "end": 25,
                            "origin": "encoder",
                        }
                    ],
                    "modality_agg": [
                        {
                            "text": "bright light",
                            "confidence": 0.50,
                            "start": 30,
                            "end": 42,
                            "origin": "rule",
                        }
                    ],
                },
            },
        )
        render_extraction_preview(case, DialogueManager())

    at = AppTest.from_function(_run, default_timeout=20)
    at.run()
    assert not at.exception
    html_blob = "\n".join(getattr(el, "body", "") or str(el) for el in at.get("html"))
    assert "Source: model" in html_blob
    assert "Source: rule" in html_blob
    captions = [c.value for c in at.caption]
    assert any("Span sources:" in cap for cap in captions)


def test_union_rule_vs_rule_keeps_longer_sensation_span():
    text = "I have a sharp needle-like stitch in the shoulder and a dull bruised pressure in my temple."
    rule_spans = [
        {"text": "sharp", "label": "SEN", "start": 9, "end": 14, "confidence": 0.50, "origin": "rule"},
        {
            "text": "sharp needle-like stitch",
            "label": "SEN",
            "start": 9,
            "end": 33,
            "confidence": 0.50,
            "origin": "rule",
        },
        {"text": "dull", "label": "SEN", "start": 56, "end": 60, "confidence": 0.50, "origin": "rule"},
        {
            "text": "dull bruised pressure",
            "label": "SEN",
            "start": 56,
            "end": 77,
            "confidence": 0.50,
            "origin": "rule",
        },
        {"text": "pressure", "label": "SEN", "start": 69, "end": 77, "confidence": 0.50, "origin": "rule"},
    ]
    merged = union_model_and_rule_spans(text, [], rule_spans, min_confidence=0.38)
    merged_sen = sorted(e["text"] for e in merged if "SEN" in e.get("labels", [e.get("label")]))
    assert merged_sen == ["dull bruised pressure", "sharp needle-like stitch"]

    pp = postprocess_extraction(text, [], mode="pipeline")
    pp_sen = [s.lower() for s in pp.dimensions["sensation"]]
    assert any("dull bruised pressure" in s for s in pp_sen)
    assert any("sharp needle-like stitch" in s for s in pp_sen)
    assert "sharp" not in pp_sen
    assert "dull" not in pp_sen
    assert "pressure" not in pp_sen


def test_pipeline_tier1_plus_rules_populates_negated_and_skips_insight():
    from src.models.resolver import SymptomResolver
    from src.pipeline.orchestrator import PipelineOrchestrator

    class _EmptyNER:
        mock_mode = True

        def extract_entities(self, text: str) -> List[Dict[str, Any]]:
            return []

    orch = PipelineOrchestrator(
        ner=_EmptyNER(),
        resolver=SymptomResolver(mock_mode=True),
        vector_store=object(),
        ranker=object(),
        mock_mode=False,
    )
    text = (
        "I feel as if someone is watching me even though I knew no one was actually watching, "
        "and I have no fever and no nausea."
    )
    profile = orch.extract_profile(text)
    neg_low = [n.lower() for n in profile.negated]
    assert "fever" in neg_low
    assert "nausea" in neg_low
    assert not any("watching" in n for n in neg_low)
