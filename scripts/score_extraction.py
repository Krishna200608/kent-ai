"""Offline gold-standard extraction scorer and CLI benchmark (WP0)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from src.chatbot.slot_extractor import extract_all_slots
from src.config import get_project_root
from src.models.resolver import SymptomProfile
from src.models.text_rules import compute_jaccard_set_overlap
from src.pipeline.orchestrator import PipelineOrchestrator

DIMENSIONS: Tuple[str, ...] = (
    "LOC",
    "SEN",
    "MOD_AGG",
    "MOD_AMEL",
    "CONC",
    "TEMP",
    "MENT",
)

DIM_TO_PROFILE_ATTR: Dict[str, str] = {
    "LOC": "location",
    "SEN": "sensation",
    "MOD_AGG": "modality_agg",
    "MOD_AMEL": "modality_amel",
    "CONC": "concomitant",
    "TEMP": "temporal",
    "MENT": "mental",
}

DEFAULT_FUNCTION_WORDS: Set[str] = {
    "of",
    "to",
    "the",
    "a",
    "an",
    "with",
    "at",
    "in",
    "for",
    "about",
    "by",
    "from",
    "that",
    "my",
    "his",
    "her",
    "their",
    "because",
}

# Reproduces the exact fragment and label defects reported against encoder outputs.
_STUB_SPAN_SPECS: List[Tuple[str, str, float]] = [
    # Case A fragments & spans
    ("irritable over small things", "MENT", 0.81),
    ("feel guilty about it", "MENT", 0.74),
    ("weep easily", "MENT", 0.82),
    ("evening", "TEMP", 0.72),
    ("can't concentrate", "MENT", 0.69),
    ("mind goes blank", "MENT", 0.75),
    ("poor", "MENT", 0.58),
    ("forget names and appointments", "MENT", 0.77),
    ("afraid of", "MENT", 0.64),
    ("being exposed as incompetent", "MENT", 0.62),
    ("anticipatory anxiety", "MENT", 0.84),
    ("at night", "TEMP", 0.79),
    ("fear that", "MENT", 0.61),
    ("something bad will happen to my family", "MENT", 0.65),
    ("afraid of being alone in the house after dark", "MENT", 0.80),
    ("people are watching me", "MENT", 0.76),
    ("talking about me behind my back", "MENT", 0.74),
    ("someone standing behind me", "MENT", 0.71),
    ("can't sit still", "MENT", 0.67),
    ("pace", "MENT", 0.63),
    ("bite my nails", "MENT", 0.73),
    ("check the", "CONC", 0.55),
    ("hurried in everything", "MENT", 0.76),
    ("finish other people's sentences", "MENT", 0.74),
    ("embarrassed", "MENT", 0.78),
    ("angrier", "MENT", 0.52),
    # Case B spans
    ("fear of heights", "MENT", 0.85),
    ("anxious in crowds", "MENT", 0.81),
    ("weeping", "MENT", 0.83),
    # Case C spans
    ("noise", "MOD_AGG", 0.79),
    ("being contradicted", "MOD_AGG", 0.77),
    # Case D spans
    ("Burning pain", "SEN", 0.90),
    ("stomach", "LOC", 0.88),
    ("after eating", "MOD_AGG", 0.84),
    ("warm drinks", "MOD_AMEL", 0.86),
    ("nausea", "CONC", 0.88),
]


class StubFragmentNER:
    """Offline stub NER emitting realistic fragment spans from bug reports (no weights needed)."""

    mock_mode: bool = False

    def extract_entities(self, text: str) -> List[Dict[str, Any]]:
        """Return deterministic character-aligned spans including known encoder fragments."""
        if not text:
            return []
        entities: List[Dict[str, Any]] = []
        used_intervals: List[Tuple[int, int]] = []
        lower_text = text.lower()

        for phrase, label, conf in _STUB_SPAN_SPECS:
            # Skip Case D 'stomach' inside Case A ("feel in my stomach") so mind-only stub stays pure
            if phrase == "stomach" and "anticipatory anxiety" in lower_text:
                continue
            search_from = 0
            p_low = phrase.lower()
            while True:
                idx = lower_text.find(p_low, search_from)
                if idx == -1:
                    break
                end = idx + len(phrase)
                search_from = end
                # Only emit 'afraid of' fragment at its first occurrence ("afraid of failing at work")
                if (
                    phrase == "afraid of"
                    and "afraid of failing" not in lower_text[idx : idx + 25]
                ):
                    continue
                if any(max(idx, u_s) < min(end, u_e) for u_s, u_e in used_intervals):
                    continue
                used_intervals.append((idx, end))
                entities.append(
                    {
                        "text": text[idx:end],
                        "label": label,
                        "start": idx,
                        "end": end,
                        "confidence": conf,
                    }
                )
        entities.sort(key=lambda e: (e["start"], e["end"]))
        return entities


def load_gold_cases(fixture_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Load the gold extraction fixture cases."""
    path = fixture_path or (
        get_project_root() / "tests" / "fixtures" / "extraction_gold.json"
    )
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("cases", [])


def ends_with_function_word(
    span_text: str,
    function_words: Optional[Set[str]] = None,
) -> bool:
    """Return True if the final alphabetic token in span_text is a function word."""
    tokens = re.findall(r"[a-zA-Z']+", span_text.strip().lower())
    if not tokens:
        return False
    fw = function_words or DEFAULT_FUNCTION_WORDS
    return tokens[-1] in fw


def _normalize_span(text: str) -> str:
    """Lowercase and strip punctuation around tokens for clean Jaccard comparison."""
    toks = re.findall(r"[a-z0-9']+", text.lower())
    return " ".join(toks)


def _match_with_aliases(
    pred_set: Set[str],
    gold_list: List[str],
    optional_list: List[str],
    aliases_map: Dict[str, List[str]],
    threshold: float = 0.5,
) -> Tuple[int, int, int]:
    """Compute (tp, fp, fn) using token-Jaccard >= threshold, honoring aliases & optional items."""
    norm_preds = {_normalize_span(p) for p in pred_set if _normalize_span(p)}
    norm_opt = {_normalize_span(o) for o in optional_list if _normalize_span(o)}

    filtered_preds = set(norm_preds)
    for o in norm_opt:
        tp_o, _, _ = compute_jaccard_set_overlap(
            filtered_preds, {o}, threshold=threshold
        )
        if tp_o > 0:
            # Remove optional hit from FP denominator without rewarding/penalizing recall
            for p in list(filtered_preds):
                if compute_jaccard_set_overlap({p}, {o}, threshold=threshold)[0] > 0:
                    filtered_preds.discard(p)

    matched_gold: Set[str] = set()
    used_preds: Set[str] = set()
    for g in gold_list:
        candidates = [_normalize_span(g)] + [
            _normalize_span(a) for a in aliases_map.get(g, []) if _normalize_span(a)
        ]
        found_pred: Optional[str] = None
        for p in sorted(filtered_preds - used_preds):
            for cand in candidates:
                if compute_jaccard_set_overlap({p}, {cand}, threshold=threshold)[0] > 0:
                    found_pred = p
                    break
            if found_pred is not None:
                break
        if found_pred is not None:
            matched_gold.add(g)
            used_preds.add(found_pred)

    tp = len(matched_gold)
    fp = max(0, len(filtered_preds) - len(used_preds))
    fn = max(0, len(gold_list) - tp)
    return tp, fp, fn


def profile_to_dim_sets(profile: SymptomProfile) -> Dict[str, Set[str]]:
    """Extract normalized predicted span sets per dimension + NEGATED from a SymptomProfile."""
    out: Dict[str, Set[str]] = {}
    for dim, attr in DIM_TO_PROFILE_ATTR.items():
        vals = getattr(profile, attr, []) or []
        out[dim] = {str(v).strip() for v in vals if str(v).strip()}
    out["NEGATED"] = {
        str(v).strip()
        for v in (getattr(profile, "negated", []) or [])
        if str(v).strip()
    }
    return out


def score_case(
    case: Dict[str, Any],
    predicted: Dict[str, Set[str]],
    threshold: float = 0.5,
) -> Dict[str, Any]:
    """Score one gold case across dimensions, negations, and function-word endings."""
    expected = case.get("expected", {})
    optional = case.get("optional", {})
    aliases = case.get("aliases", {})

    per_dim: Dict[str, Dict[str, Any]] = {}
    all_pred_spans: List[str] = []

    for dim in DIMENSIONS:
        p_set = predicted.get(dim, set())
        all_pred_spans.extend(p_set)
        g_list = expected.get(dim, [])
        opt_list = optional.get(dim, [])
        alias_map = aliases.get(dim, {})
        tp, fp, fn = _match_with_aliases(
            p_set, g_list, opt_list, alias_map, threshold=threshold
        )
        prec = tp / (tp + fp) if (tp + fp) > 0 else (1.0 if not g_list else 0.0)
        rec = tp / (tp + fn) if (tp + fn) > 0 else (1.0 if not g_list else 0.0)
        f1 = (
            (2 * prec * rec / (prec + rec))
            if (prec + rec) > 0
            else (1.0 if (not g_list and fp == 0) else 0.0)
        )
        per_dim[dim] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
        }

    # Negation metrics
    pred_neg = predicted.get("NEGATED", set())
    gold_neg = expected.get("NEGATED", [])
    neg_tp, neg_fp, neg_fn = _match_with_aliases(
        pred_neg, gold_neg, [], aliases.get("NEGATED", {}), threshold=threshold
    )

    fw_count = sum(1 for sp in all_pred_spans if ends_with_function_word(sp))
    fw_pct = (100.0 * fw_count / len(all_pred_spans)) if all_pred_spans else 0.0

    return {
        "case_id": case["id"],
        "per_dimension": per_dim,
        "negation_fp": neg_fp,
        "negation_fn": neg_fn,
        "negation_tp": neg_tp,
        "predicted_span_count": len(all_pred_spans),
        "function_word_endings": fw_count,
        "function_word_ending_pct": round(fw_pct, 2),
    }


def evaluate_pipeline_on_gold(
    fixture_path: Optional[Path] = None,
    mode: str = "stub_pipeline",
) -> Dict[str, Any]:
    """Run offline extraction across all gold cases and compute aggregate precision/recall/F1."""
    cases = load_gold_cases(fixture_path)
    case_reports: List[Dict[str, Any]] = []

    agg: Dict[str, Dict[str, int]] = {
        d: {"tp": 0, "fp": 0, "fn": 0} for d in DIMENSIONS
    }
    total_neg_fp = 0
    total_neg_fn = 0
    total_preds = 0
    total_fw = 0

    orchestrator = PipelineOrchestrator(ner=StubFragmentNER(), mock_mode=True)

    for case in cases:
        narrative = case["narrative"]
        if mode == "tier1":
            slots = extract_all_slots(narrative, mock_mode=True, is_llm_online=False)
            pred_map = {
                dim: {str(v).strip() for v in slots.get(attr, []) if str(v).strip()}
                for dim, attr in DIM_TO_PROFILE_ATTR.items()
            }
            pred_map["NEGATED"] = set()
        else:
            profile = orchestrator.extract_profile(narrative, section_id=1)
            pred_map = profile_to_dim_sets(profile)

        rep = score_case(case, pred_map)
        case_reports.append(rep)
        for d in DIMENSIONS:
            agg[d]["tp"] += rep["per_dimension"][d]["tp"]
            agg[d]["fp"] += rep["per_dimension"][d]["fp"]
            agg[d]["fn"] += rep["per_dimension"][d]["fn"]
        total_neg_fp += rep["negation_fp"]
        total_neg_fn += rep["negation_fn"]
        total_preds += rep["predicted_span_count"]
        total_fw += rep["function_word_endings"]

    dim_summary: Dict[str, Dict[str, Any]] = {}
    for d, counts in agg.items():
        tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
        prec = tp / (tp + fp) if (tp + fp) > 0 else 1.0
        rec = tp / (tp + fn) if (tp + fn) > 0 else 1.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        dim_summary[d] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
        }

    return {
        "mode": mode,
        "cases": case_reports,
        "dimensions": dim_summary,
        "negation_false_positives": total_neg_fp,
        "negation_misses": total_neg_fn,
        "total_predicted_spans": total_preds,
        "function_word_ending_pct": round(
            (100.0 * total_fw / total_preds) if total_preds else 0.0, 2
        ),
    }


def main(argv: Optional[List[str]] = None) -> int:
    """CLI entrypoint for offline gold-standard extraction scoring."""
    parser = argparse.ArgumentParser(
        description="Score Kent-AI extraction against gold fixture."
    )
    parser.add_argument(
        "--fixture", type=Path, default=None, help="Path to extraction_gold.json"
    )
    parser.add_argument(
        "--mode",
        choices=["stub_pipeline", "tier1"],
        default="stub_pipeline",
        help="Extraction path to score offline.",
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit machine-readable JSON output."
    )
    args = parser.parse_args(argv)

    summary = evaluate_pipeline_on_gold(fixture_path=args.fixture, mode=args.mode)
    if args.json:
        print(json.dumps(summary, indent=2))
        return 0

    print(f"=== Gold Extraction Score ({summary['mode']}) ===")
    for dim, stats in summary["dimensions"].items():
        print(
            f"  {dim:8s} | P={stats['precision']:.2f} R={stats['recall']:.2f} F1={stats['f1']:.2f} "
            f"(TP={stats['tp']} FP={stats['fp']} FN={stats['fn']})"
        )
    print(f"Negation false positives : {summary['negation_false_positives']}")
    print(f"Negation misses          : {summary['negation_misses']}")
    print(f"Function-word endings (%): {summary['function_word_ending_pct']:.2f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
