"""F7 offline CI gates enforcing boundary hygiene, negation safety, trap exclusions, and held-out recall targets."""

from __future__ import annotations

from typing import Dict, List

import pytest

from scripts.score_extraction import (
    _build_orchestrator_for_mode,
    _extract_predictions_for_case,
    evaluate_pipeline_on_gold,
    load_gold_cases,
)

_EVAL_MODES = ("tier1", "tier1+rules", "chat")
_SPLITS = ("gold", "dev", "heldout")


@pytest.mark.parametrize("split", _SPLITS)
@pytest.mark.parametrize("mode", _EVAL_MODES)
def test_ci_gate_zero_boundary_violations_and_negation_errors(split: str, mode: str) -> None:
    """Enforce 0% boundary hygiene defects and 0 negation FP/misses across all splits and offline modes."""
    report = evaluate_pipeline_on_gold(split=split, mode=mode)
    assert report["leading_conj_prep_pct"] == 0.0, f"{split}/{mode} leading conj/prep: {report}"
    assert report["function_word_ending_pct"] == 0.0, f"{split}/{mode} function-word endings: {report}"
    assert report["bare_trigger_pct"] == 0.0, f"{split}/{mode} bare-trigger spans: {report}"
    assert report["negation_false_positives"] == 0, f"{split}/{mode} negation FP: {report['negation_false_positives']}"
    assert report["negation_misses"] == 0, f"{split}/{mode} negation misses: {report['negation_misses']}"


@pytest.mark.parametrize("mode", _EVAL_MODES)
def test_ci_gate_idiom_and_non_temporal_exclusions_and_forbidden_terms(mode: str) -> None:
    """Enforce 'in my head' LOC exclusion, season/duration TEMP exclusion, and zero fixture forbidden hits."""
    orch = _build_orchestrator_for_mode(mode)
    season_duration_traps = {
        "spring",
        "last spring",
        "winter",
        "summer",
        "autumn",
        "fall",
        "all day",
        "daily",
        "always",
        "constant",
        "years",
        "months",
        "weeks",
    }

    for split in _SPLITS:
        cases = load_gold_cases(split=split)
        for case in cases:
            cid = case["id"]
            pred = _extract_predictions_for_case(case["narrative"], mode, orch)

            # Idiom trap: 'in my head' must never emit bare 'head' in LOC
            if cid.startswith(("H4_", "dev_06_")):
                loc_lows = [val.lower() for val in pred.get("LOC", set())]
                assert "head" not in loc_lows, f"{mode}/{cid} emitted forbidden 'head' in LOC: {loc_lows}"

            # Season / vague duration traps must never enter TEMP
            if cid.startswith(("H1_", "dev_01_", "dev_02_", "dev_04_")):
                temp_lows = [val.lower() for val in pred.get("TEMP", set())]
                assert not any(
                    trap in temp_lows for trap in season_duration_traps
                ), f"{mode}/{cid} emitted season/duration trap in TEMP: {temp_lows}"

            # Fixture-level forbidden dictionary must have zero exact hits
            forbidden: Dict[str, List[str]] = case.get("forbidden", {})
            for dim, bad_list in forbidden.items():
                pred_lows = {val.lower() for val in pred.get(dim, set())}
                for bad in bad_list:
                    assert (
                        bad.lower() not in pred_lows
                    ), f"{mode}/{split}/{cid} emitted forbidden {dim}={bad!r} in {pred_lows}"


def test_ci_gate_heldout_recall_targets_tier1_plus_rules() -> None:
    """Enforce held-out MENT partial recall (>= 0.55, stretch >= 0.70) and MOD+TEMP micro recall (>= 0.60)."""
    report = evaluate_pipeline_on_gold(split="heldout", mode="tier1+rules")
    per_dim = report["dimensions"]

    ment_rec = float(per_dim["MENT"]["recall"] or 0.0)
    assert ment_rec >= 0.55, f"Held-out MENT partial recall {ment_rec:.4f} < 0.55"
    assert ment_rec >= 0.70, f"Held-out MENT stretch partial recall {ment_rec:.4f} < 0.70"

    mod_temp_tp = sum(int(per_dim[d]["tp"]) for d in ("MOD_AGG", "MOD_AMEL", "TEMP"))
    mod_temp_fn = sum(int(per_dim[d]["fn"]) for d in ("MOD_AGG", "MOD_AMEL", "TEMP"))
    mod_temp_recall = mod_temp_tp / (mod_temp_tp + mod_temp_fn) if (mod_temp_tp + mod_temp_fn) > 0 else 0.0
    assert mod_temp_recall >= 0.60, f"Held-out MOD_AGG+MOD_AMEL+TEMP micro recall {mod_temp_recall:.4f} < 0.60"
