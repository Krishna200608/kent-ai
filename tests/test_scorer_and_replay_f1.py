"""Tests for F1 honest scorer, N/A empty handling, boundary metrics, and ReplayNER."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.score_extraction import (
    ReplayMissingError,
    ReplayNER,
    evaluate_pipeline_on_gold,
    score_case,
)


def test_score_case_marks_empty_dimensions_na_and_penalizes_pure_fp():
    """Empty gold+pred must be N/A; empty gold + spurious pred must score 0 precision/F1."""
    case = {
        "id": "synthetic_case",
        "narrative": "I feel irritable over small things and afraid of failing at work.",
        "expected": {
            "LOC": [],
            "SEN": [],
            "MOD_AGG": [],
            "MOD_AMEL": [],
            "CONC": [],
            "TEMP": [],
            "MENT": ["irritable over small things", "afraid of failing at work"],
            "NEGATED": [],
        },
        "optional": {},
        "aliases": {},
    }
    predicted = {
        "LOC": {"head"},  # Pure FP (gold is empty)
        "SEN": set(),
        "MOD_AGG": set(),
        "MOD_AMEL": set(),
        "CONC": set(),
        "TEMP": set(),
        "MENT": {
            "irritable over small things",
            "afraid",
        },  # Partial=1 TP + 1 miss? wait: 'afraid' jaccard<0.5 with 5 tokens
        "NEGATED": set(),
    }

    rep = score_case(case, predicted)
    # SEN..TEMP have no gold and no preds -> N/A
    assert rep["per_dimension"]["SEN"]["na"] is True
    assert rep["per_dimension"]["SEN"]["f1"] is None
    # LOC has no gold but 1 pred -> pure FP
    assert rep["per_dimension"]["LOC"]["na"] is False
    assert rep["per_dimension"]["LOC"]["precision"] == 0.0
    assert rep["per_dimension"]["LOC"]["f1"] == 0.0
    # Strict vs partial difference check
    assert rep["per_dimension_strict"]["MENT"]["tp"] == 1
    # Boundary checks: "afraid" is bare trigger in clause with longer complement
    assert rep["bare_trigger_count"] == 1


def test_score_case_tracks_leading_conjunction_and_function_word_endings():
    """Boundary metrics flag leading conjunctions/prepositions and trailing function words."""
    case = {
        "id": "boundary_case",
        "narrative": "I pace and I feel more at ease with friends.",
        "expected": {
            "LOC": [],
            "SEN": [],
            "MOD_AGG": [],
            "MOD_AMEL": [],
            "CONC": [],
            "TEMP": [],
            "MENT": ["pace"],
            "NEGATED": [],
        },
        "optional": {},
        "aliases": {},
    }
    predicted = {
        "LOC": set(),
        "SEN": set(),
        "MOD_AGG": set(),
        "MOD_AMEL": {"and more at"},
        "CONC": set(),
        "TEMP": set(),
        "MENT": {"to be contradicted"},
        "NEGATED": set(),
    }
    rep = score_case(case, predicted)
    assert rep["leading_conj_prep_count"] == 2
    assert rep["leading_conj_prep_pct"] == 100.0
    assert rep["function_word_endings"] == 1
    assert rep["function_word_ending_pct"] == 50.0


def test_tier1_mode_scores_real_negation_not_empty_set(tmp_path: Path):
    """tier1 scorer populates NEGATED from actual negation extraction instead of set()."""
    fixture = {
        "cases": [
            {
                "id": "neg_case",
                "narrative": "My chest hurts, no nausea and no fever.",
                "expected": {
                    "LOC": ["chest"],
                    "SEN": [],
                    "MOD_AGG": [],
                    "MOD_AMEL": [],
                    "CONC": [],
                    "TEMP": [],
                    "MENT": [],
                    "NEGATED": ["nausea", "fever"],
                },
            }
        ]
    }
    p = tmp_path / "neg.json"
    p.write_text(json.dumps(fixture), encoding="utf-8")

    summary = evaluate_pipeline_on_gold(fixture_path=p, mode="tier1")
    assert summary["negation_misses"] == 0
    assert summary["negation_false_positives"] == 0


def test_replay_ner_loads_by_hash_and_skips_when_missing(tmp_path: Path):
    """ReplayNER serves recorded entities strictly by hash and raises ReplayMissingError if missing."""
    missing = tmp_path / "missing.json"
    with pytest.raises(ReplayMissingError, match="record_encoder_outputs.py"):
        ReplayNER(missing)

    narrative = "Tight pain in chest worse at dusk."
    rec_file = tmp_path / "biolinkbert.json"
    rec_file.write_text(
        json.dumps(
            {
                "engine": "biolinkbert",
                "records": {
                    ReplayNER.hash_narrative(narrative): {
                        "case_id": "c1",
                        "entities": [
                            {
                                "text": "chest",
                                "label": "LOC",
                                "start": narrative.index("chest"),
                                "end": narrative.index("chest") + 5,
                                "confidence": 0.9,
                                "votes": 1,
                            }
                        ],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    ner = ReplayNER(rec_file)
    ents = ner.extract_entities(narrative)
    assert len(ents) == 1 and ents[0]["text"] == "chest"

    with pytest.raises(ReplayMissingError):
        ner.extract_entities("Completely unseen narrative")


@pytest.mark.parametrize("engine", ["biolinkbert", "pubmedbert", "ensemble", "hybrid"])
def test_replay_eval_skips_cleanly_until_recorded_on_gpu(engine: str):
    """Replay evaluation skips cleanly when GPU recordings have not been generated."""
    try:
        ReplayNER(engine)
    except ReplayMissingError as exc:
        pytest.skip(str(exc))
    summary = evaluate_pipeline_on_gold(mode=f"replay:{engine}", split="heldout")
    assert summary["num_cases"] == 4
