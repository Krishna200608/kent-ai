"""Read-only training-data span quality audit (WP10).

Inspects data/processed/{train,val,test}.jsonl (when present) and reports per-label
span token-length distributions (median, p90), dangling function-word endings,
short MENT spans (<=2 tokens), and spans affected by can't/cannot clauses.

Exits cleanly with code 0 even when processed JSONL files are absent.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re
import sys
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from src.config import get_inference_config
from src.models.span_repair import _DEFAULT_DANGLING_WORDS
from src.models.text_rules import _CLAUSE_SPLIT_RE

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*")
_CANT_RE = re.compile(r"\b(?:can['’]?t|cannot)\b", re.IGNORECASE)
_DEFAULT_FILES = ("train.jsonl", "val.jsonl", "test.jsonl")


def _percentile(sorted_vals: Sequence[int], pct: float) -> float:
    """Return linear-interpolated percentile from an already-sorted integer sequence."""
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * pct
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


_AUDIT_CLAUSE_BREAK_RE = re.compile(
    r"[,;:.!?]|\b(?:but|however|although|yet)\b|\band\s+(?:i|am|was|have|feel|it|he|she|they)\b",
    re.IGNORECASE,
)


def _is_cant_clause_span(narrative: str, span_text: str, start: Any, end: Any) -> bool:
    """Return True if the span itself or its immediate clause precedes with can't/cannot."""
    if _CANT_RE.search(span_text):
        return True
    if not narrative:
        return False
    try:
        s_idx = int(start) if start is not None else -1
    except (TypeError, ValueError):
        s_idx = -1
    if s_idx < 0:
        s_idx = narrative.lower().find(span_text.lower())
    if s_idx < 0:
        return False
    window = narrative[max(0, s_idx - 80) : s_idx]
    clauses = _CLAUSE_SPLIT_RE.split(window)
    last_clause = clauses[-1] if clauses else window
    subclauses = _AUDIT_CLAUSE_BREAK_RE.split(last_clause)
    immediate = subclauses[-1] if subclauses else last_clause
    return bool(_CANT_RE.search(immediate))


def audit_records(
    records: Iterable[Dict[str, Any]],
    dangling_words: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Compute span-quality statistics across synthetic clinical records.

    Args:
        records: Parsed JSONL dicts containing 'narrative' and 'entities'.
        dangling_words: Optional iterable of trailing function words to flag.

    Returns:
        Summary dictionary with per-label distributions and audit recommendations.
    """
    if dangling_words is None:
        repair_cfg = get_inference_config().get("span_repair", {})
        raw_dangling = repair_cfg.get("dangling_endings", list(_DEFAULT_DANGLING_WORDS))
        func_words = {str(w).strip().lower() for w in raw_dangling if str(w).strip()}
    else:
        func_words = {str(w).strip().lower() for w in dangling_words if str(w).strip()}

    lengths_by_label: Dict[str, List[int]] = defaultdict(list)
    func_end_by_label: Dict[str, int] = defaultdict(int)
    short_le2_by_label: Dict[str, int] = defaultdict(int)
    cant_by_label: Dict[str, int] = defaultdict(int)

    num_cases = 0
    num_entities = 0

    for rec in records:
        if not isinstance(rec, dict):
            continue
        num_cases += 1
        narrative = str(rec.get("narrative", "") or "")
        for ent in rec.get("entities", []) or []:
            if not isinstance(ent, dict):
                continue
            label = str(ent.get("label", "UNKNOWN")).strip().upper() or "UNKNOWN"
            text = str(ent.get("text", "") or "").strip()
            if not text:
                continue
            num_entities += 1

            tokens = _TOKEN_RE.findall(text)
            if not tokens:
                tokens = text.split()
            tok_len = len(tokens)
            lengths_by_label[label].append(tok_len)

            if tok_len <= 2:
                short_le2_by_label[label] += 1
            if tokens and tokens[-1].lower() in func_words:
                func_end_by_label[label] += 1
            if _is_cant_clause_span(narrative, text, ent.get("start"), ent.get("end")):
                cant_by_label[label] += 1

    per_label: Dict[str, Dict[str, Any]] = {}
    for label in sorted(lengths_by_label.keys()):
        lens = sorted(lengths_by_label[label])
        count = len(lens)
        func_cnt = func_end_by_label[label]
        short_cnt = short_le2_by_label[label]
        per_label[label] = {
            "count": count,
            "median_tokens": round(_percentile(lens, 0.5), 2),
            "p90_tokens": round(_percentile(lens, 0.9), 2),
            "function_word_endings": func_cnt,
            "function_word_pct": round((func_cnt / count) * 100.0, 2) if count else 0.0,
            "short_le2_count": short_cnt,
            "short_le2_pct": round((short_cnt / count) * 100.0, 2) if count else 0.0,
            "cant_negated_count": cant_by_label[label],
        }

    total_func = sum(v["function_word_endings"] for v in per_label.values())
    overall_func_pct = (
        round((total_func / num_entities) * 100.0, 2) if num_entities else 0.0
    )
    ment_stats = per_label.get("MENT", {})
    ment_median = ment_stats.get("median_tokens", 0.0)
    ment_func_pct = ment_stats.get("function_word_pct", 0.0)
    ment_le2_pct = ment_stats.get("short_le2_pct", 0.0)
    mod_amel_cnt = per_label.get("MOD_AMEL", {}).get("count", 0)

    recommendations: List[str] = []
    if num_entities > 0:
        trigger_short_ment = ment_stats and ment_median <= 2.0
        trigger_func_end = overall_func_pct > 10.0 or any(
            v["function_word_pct"] > 10.0 for v in per_label.values()
        )
        if trigger_short_ment or trigger_func_end:
            recommendations.append(
                f"Audit threshold triggered (MENT median={ment_median:.2f} tokens, "
                f"MENT func-word ending={ment_func_pct:.2f}%, overall func-word ending={overall_func_pct:.2f}%): "
                "regenerate training JSONL with explicit clause-level span extraction instructions "
                "(full predicate clauses rather than 1-2 word heads or dangling articles/prepositions)."
            )
            recommendations.append(
                "Remove or replace the short hardcoded mock template entity lists in "
                "src/data/case_generator.py (lines 178-231) with full clause-level spans before any dataset regeneration."
            )
        if ment_le2_pct > 40.0 or (
            mod_amel_cnt > 0 and mod_amel_cnt / num_entities < 0.02
        ):
            recommendations.append(
                f"Secondary span-quality advisory (MENT <=2 tokens={ment_le2_pct:.2f}%, "
                f"MOD_AMEL={mod_amel_cnt}/{num_entities} [{(mod_amel_cnt / num_entities) * 100:.2f}%]): "
                "high fraction of short 1-2 token MENT spans and severe MOD_AMEL under-representation; "
                "prioritize clause-level MENT spans, balanced MOD_AMEL/MOD_AGG/CONC sampling, "
                "and replacing short fallback lists in src/data/case_generator.py (lines 178-231) on next GPU regen."
            )

    return {
        "num_cases": num_cases,
        "num_entities": num_entities,
        "overall_function_word_pct": overall_func_pct,
        "per_label": per_label,
        "recommendations": recommendations,
    }


def load_jsonl_files(paths: Sequence[Path]) -> Tuple[List[Path], List[Dict[str, Any]]]:
    """Load JSONL records from existing files, ignoring missing paths gracefully."""
    found: List[Path] = []
    records: List[Dict[str, Any]] = []
    for path in paths:
        if not path.is_file():
            continue
        found.append(path)
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    records.append(json.loads(raw))
                except json.JSONDecodeError:
                    continue
    return found, records


def format_audit_report(
    found_files: Sequence[Path],
    summary: Dict[str, Any],
) -> str:
    """Format audit summary into human-readable stdout text."""
    lines: List[str] = []
    if not found_files:
        lines.append(
            "No processed JSONL files found (train.jsonl / val.jsonl / test.jsonl missing). Nothing to audit."
        )
        return "\n".join(lines)

    file_list = ", ".join(p.name for p in found_files)
    lines.append(
        f"Training-data span audit ({file_list}): "
        f"{summary['num_cases']} cases, {summary['num_entities']} entities, "
        f"{summary['overall_function_word_pct']:.2f}% ending in function word"
    )
    lines.append(
        f"{'LABEL':<10} {'COUNT':>8} {'MED_TOK':>8} {'P90_TOK':>8} {'FUNC_END%':>10} {'LE2_TOK%':>9} {'CANT_SPAN':>10}"
    )
    for label, stats in summary["per_label"].items():
        lines.append(
            f"{label:<10} "
            f"{stats['count']:>8} "
            f"{stats['median_tokens']:>8.2f} "
            f"{stats['p90_tokens']:>8.2f} "
            f"{stats['function_word_pct']:>9.2f}% "
            f"{stats['short_le2_pct']:>8.2f}% "
            f"{stats['cant_negated_count']:>10}"
        )

    if summary["recommendations"]:
        lines.append("")
        lines.append("Recommendations (read-only audit; no files modified):")
        for rec in summary["recommendations"]:
            lines.append(f"- {rec}")
    else:
        lines.append("")
        lines.append(
            "Audit passed thresholds: MENT median > 2 tokens and function-word endings <= 10%."
        )

    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint for read-only training-data span audit."""
    parser = argparse.ArgumentParser(
        description="Read-only span quality audit for data/processed JSONL."
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=_REPO_ROOT / "data" / "processed",
        help="Directory containing train.jsonl, val.jsonl, test.jsonl.",
    )
    parser.add_argument("--json", action="store_true", help="Print JSON summary.")
    args = parser.parse_args(argv)

    candidate_paths = [args.data_dir / name for name in _DEFAULT_FILES]
    found_files, records = load_jsonl_files(candidate_paths)
    if not found_files:
        if args.json:
            print(
                json.dumps(
                    {
                        "files": [],
                        "num_cases": 0,
                        "num_entities": 0,
                        "per_label": {},
                        "recommendations": [],
                    }
                )
            )
        else:
            print(format_audit_report([], {}))
        return 0

    summary = audit_records(records)
    if args.json:
        payload = {"files": [str(p) for p in found_files], **summary}
        print(json.dumps(payload, indent=2))
    else:
        print(format_audit_report(found_files, summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
