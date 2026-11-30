"""Honest offline extraction scorer and replay harness (F1).

Evaluates real extraction paths (`tier1`, `tier1+rules`, `chat`, `replay:<engine>`)
against `gold`, `dev`, or `heldout` fixtures without circular stub leakage.
Provides `StubFragmentNER` (`synthetic_repair`) strictly as a unit-test fixture
using generic fragments to verify span repair.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Optional, Set, Tuple, Union

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from src.chatbot.slot_extractor import extract_all_slots_with_result, extract_slots_heuristic
from src.config import get_inference_config, get_project_root
from src.models.postprocess import postprocess_extraction, slots_to_entities
from src.models.resolver import SymptomProfile, SymptomResolver
from src.models.text_rules import (
    compute_jaccard_set_overlap,
    find_negated_phrases,
    split_clinical_clauses,
)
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

SPLIT_TO_FIXTURE: Dict[str, str] = {
    "gold": "extraction_gold.json",
    "dev": "extraction_dev.json",
    "heldout": "extraction_heldout.json",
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
    "on",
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
    "as",
    "than",
    "if",
    "when",
    "or",
    "and",
    "but",
    "so",
}

_LEADING_CONJ_PREP_WORDS: Set[str] = {"and", "but", "or", "so", "to"}

_BARE_TRIGGER_WORDS: Set[str] = {
    "afraid",
    "scared",
    "frightened",
    "terrified",
    "fear",
    "fearful",
    "dread",
    "worry",
    "worried",
    "anxious",
    "apprehensive",
    "poor",
    "weak",
    "low",
    "blank",
    "check",
    "count",
    "rearrange",
    "worse",
    "better",
    "unable",
    "can't",
    "cannot",
    "bear",
    "stand",
    "tolerate",
    "dislike",
    "hate",
}

# Generic non-gold regex patterns for unit-testing fragment span repair (no gold/heldout phrases)
_GENERIC_FRAGMENT_PATTERNS: Tuple[Tuple[re.Pattern[str], str, float], ...] = (
    (re.compile(r"\b(?:afraid|scared|frightened|terrified)\s+of\b", re.IGNORECASE), "MENT", 0.64),
    (re.compile(r"\bfear\s+(?:of|that)\b", re.IGNORECASE), "MENT", 0.61),
    (re.compile(r"\bcheck\s+(?:the|my|his|her)\b", re.IGNORECASE), "CONC", 0.55),
    (re.compile(r"\b(?:poor|weak|blank)\b", re.IGNORECASE), "MENT", 0.58),
    (re.compile(r"\b(?:stomach|chest|forehead|temple|headache)\b", re.IGNORECASE), "LOC", 0.85),
    (re.compile(r"\b(?:burning\s+pain|throbbing\s+pain|sharp\s+pain)\b", re.IGNORECASE), "SEN", 0.88),
    (re.compile(r"\b(?:nausea|fever|vomiting|sweating)\b", re.IGNORECASE), "CONC", 0.85),
    (re.compile(r"\b(?:anxious\s+in\s+crowds|fear\s+of\s+heights|weeping)\b", re.IGNORECASE), "MENT", 0.82),
)


class StubFragmentNER:
    """Generic unit-test fragment emitter for synthetic_repair (zero gold/heldout lookup tables)."""

    mock_mode: bool = False

    def extract_entities(self, text: str) -> List[Dict[str, Any]]:
        """Return deterministic generic dangling fragments and clinical cues from text."""
        if not text:
            return []
        entities: List[Dict[str, Any]] = []
        used_intervals: List[Tuple[int, int]] = []
        lower_text = text.lower()

        for pattern, label, conf in _GENERIC_FRAGMENT_PATTERNS:
            for match in pattern.finditer(text):
                idx, end = match.start(), match.end()
                snippet_low = lower_text[idx:end]
                # Keep Case A mind-only synthetic unit test free of pre-labeled LOC on "feel in my stomach"
                if label == "LOC" and snippet_low == "stomach" and "feel in my stomach" in lower_text:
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


SyntheticRepairStubNER = StubFragmentNER


class ReplayMissingError(RuntimeError):
    """Raised when no recorded encoder output file or narrative hash exists."""


class ReplayNER:
    """Offline NER backed strictly by GPU-recorded encoder outputs (`encoder_replays/<engine>.json`)."""

    mock_mode: bool = False

    def __init__(self, engine_or_path: Union[str, Path]) -> None:
        raw_str = str(engine_or_path)
        candidate = Path(raw_str)
        if candidate.suffix == ".json" or candidate.is_file():
            self.path = candidate
            self.engine = candidate.stem
        else:
            self.engine = raw_str.strip().lower()
            self.path = get_project_root() / "tests" / "fixtures" / "encoder_replays" / f"{self.engine}.json"

        if not self.path.is_file():
            raise ReplayMissingError(
                f"Encoder replay file not found for engine '{self.engine}' at {self.path}. "
                f"Run on GPU machine: python scripts/record_encoder_outputs.py --engine {self.engine}"
            )
        with open(self.path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        self.records: Dict[str, Any] = payload.get("records", {})

    @staticmethod
    def hash_narrative(text: str) -> str:
        """Compute deterministic 16-char hash of whitespace-normalized narrative text."""
        normalized = " ".join((text or "").split())
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]

    def extract_entities(self, text: str) -> List[Dict[str, Any]]:
        """Return deep-copied recorded entity spans for text, raising if absent."""
        if not text:
            return []
        key = self.hash_narrative(text)
        if key not in self.records:
            raise ReplayMissingError(
                f"Narrative hash {key} not found in replay '{self.engine}' ({self.path}). "
                f"Re-record via: python scripts/record_encoder_outputs.py --engine {self.engine}"
            )
        entry = self.records[key]
        raw_ents = entry.get("entities", []) if isinstance(entry, dict) else entry
        return deepcopy([dict(e) for e in raw_ents])


class _EmptyNER:
    """Real-mode null NER emitting no encoder spans (used to evaluate rule+postprocess stack)."""

    mock_mode: bool = False

    def extract_entities(self, text: str) -> List[Dict[str, Any]]:
        return []


def resolve_fixture_path(split: Optional[str] = None, fixture_path: Optional[Path] = None) -> Path:
    """Resolve fixture path from explicit --fixture override or --split name."""
    if fixture_path is not None:
        return fixture_path
    split_key = (split or "gold").strip().lower()
    if split_key not in SPLIT_TO_FIXTURE:
        raise ValueError(f"Unsupported fixture split: {split!r}. Choose one of {sorted(SPLIT_TO_FIXTURE)}")
    return get_project_root() / "tests" / "fixtures" / SPLIT_TO_FIXTURE[split_key]


def load_gold_cases(
    fixture_path: Optional[Path] = None,
    split: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Load extraction benchmark fixture cases."""
    path = resolve_fixture_path(split=split, fixture_path=fixture_path)
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("cases", [])


def _configured_function_words() -> Set[str]:
    cfg_words = get_inference_config().get("span_repair", {}).get("function_words")
    if isinstance(cfg_words, list) and cfg_words:
        return {str(w).strip().lower() for w in cfg_words if str(w).strip()} | DEFAULT_FUNCTION_WORDS
    return set(DEFAULT_FUNCTION_WORDS)


def starts_with_conj_or_prep(span_text: str) -> bool:
    """Return True if span_text begins with a leading conjunction or infinitive/preposition cue."""
    tokens = re.findall(r"[a-zA-Z']+", span_text.strip().lower())
    return bool(tokens and tokens[0] in _LEADING_CONJ_PREP_WORDS)


def ends_with_function_word(
    span_text: str,
    function_words: Optional[Set[str]] = None,
) -> bool:
    """Return True if the final alphabetic token in span_text is a function word."""
    tokens = re.findall(r"[a-zA-Z']+", span_text.strip().lower())
    if not tokens:
        return False
    fw = function_words or _configured_function_words()
    return tokens[-1] in fw


_BARE_TRIGGER_STOP_RE = re.compile(
    r"\b(?:when|whenever|where|while|because|since|although|though|unless|if|until|"
    r"but|however|so|then|as\s+if)\b|"
    r"\b(?:and|or)\s+(?:i|it|they|he|she|we|you|my|the)\b|"
    r"\bi\s+(?:feel|felt|have|had|am|was|get|got|keep|kept|can't|cannot|don't|do)\b",
    re.IGNORECASE,
)


def is_bare_trigger_with_complement(narrative: str, span_text: str) -> bool:
    """Return True if span_text is a 1-token trigger while its enclosing clause has a longer complement."""
    toks = re.findall(r"[a-z0-9']+", span_text.strip().lower())
    if len(toks) != 1 or toks[0] not in _BARE_TRIGGER_WORDS:
        return False
    trig = toks[0]
    trig_re = re.compile(r"\b" + re.escape(trig) + r"\b", re.IGNORECASE)
    for _, _, clause in split_clinical_clauses(narrative or ""):
        m = trig_re.search(clause)
        if not m:
            continue
        tail = clause[m.end() :]
        stop_m = _BARE_TRIGGER_STOP_RE.search(tail)
        if stop_m:
            tail = tail[: stop_m.start()]
        trailing = re.findall(r"[a-z0-9']+", tail.lower())
        if len(trailing) >= 1:
            return True
    return False


def _normalize_span(text: str) -> str:
    """Lowercase and strip punctuation around tokens for clean comparison."""
    toks = re.findall(r"[a-z0-9']+", text.lower())
    return " ".join(toks)


def _match_with_aliases(
    pred_set: Set[str],
    gold_list: List[str],
    optional_list: List[str],
    aliases_map: Dict[str, List[str]],
    threshold: float = 0.5,
    strict: bool = False,
) -> Tuple[int, int, int]:
    """Compute (tp, fp, fn) using strict exact equality or token-Jaccard >= threshold."""
    norm_preds = {_normalize_span(p) for p in pred_set if _normalize_span(p)}
    norm_opt = {_normalize_span(o) for o in optional_list if _normalize_span(o)}

    def _is_match(pred: str, cand: str) -> bool:
        if strict:
            return pred == cand
        return compute_jaccard_set_overlap({pred}, {cand}, threshold=threshold)[0] > 0

    filtered_preds = set(norm_preds)
    for o in norm_opt:
        for p in list(filtered_preds):
            if _is_match(p, o):
                filtered_preds.discard(p)

    matched_gold: Set[str] = set()
    used_preds: Set[str] = set()
    for g in gold_list:
        candidates = [_normalize_span(g)] + [_normalize_span(a) for a in aliases_map.get(g, []) if _normalize_span(a)]
        found_pred: Optional[str] = None
        for p in sorted(filtered_preds - used_preds):
            if any(_is_match(p, cand) for cand in candidates):
                found_pred = p
                break
        if found_pred is not None:
            matched_gold.add(g)
            used_preds.add(found_pred)

    tp = len(matched_gold)
    fp = max(0, len(filtered_preds) - len(used_preds))
    fn = max(0, len(gold_list) - tp)
    return tp, fp, fn


def _dim_prf(tp: int, fp: int, fn: int) -> Dict[str, Any]:
    """Compute honest precision/recall/F1 handling empty gold dimensions as N/A or pure FP."""
    total_gold = tp + fn
    total_pred = tp + fp
    if total_gold == 0 and total_pred == 0:
        return {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": None,
            "recall": None,
            "f1": None,
            "na": True,
        }
    if total_gold == 0 and total_pred > 0:
        return {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": 0.0,
            "recall": None,
            "f1": 0.0,
            "na": False,
        }
    prec = tp / total_pred if total_pred > 0 else 0.0
    rec = tp / total_gold
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "na": False,
    }


def profile_to_dim_sets(profile: SymptomProfile) -> Dict[str, Set[str]]:
    """Extract normalized predicted span sets per dimension + NEGATED from a SymptomProfile."""
    out: Dict[str, Set[str]] = {}
    for dim, attr in DIM_TO_PROFILE_ATTR.items():
        vals = getattr(profile, attr, []) or []
        out[dim] = {str(v).strip() for v in vals if str(v).strip()}
    out["NEGATED"] = {str(v).strip() for v in (getattr(profile, "negated", []) or []) if str(v).strip()}
    return out


def _extract_predictions_for_case(
    narrative: str,
    mode: str,
    orchestrator: Optional[PipelineOrchestrator] = None,
) -> Dict[str, Set[str]]:
    """Run requested extraction mode on a single narrative and return DIM -> set[str] + NEGATED."""
    if mode == "tier1":
        slots = extract_slots_heuristic(narrative)
        ents = slots_to_entities(narrative, slots, origin="rule")
        pp = postprocess_extraction(
            narrative,
            ents,
            mode="chat",
            repair=False,
            apply_confidence_floor=False,
            inject_modalities=False,
            apply_concomitant_rule=False,
            filter_negation=True,
            sanitize_slots=True,
            preserve_case=False,
        )
        pred = {
            dim: {str(v).strip() for v in pp.dimensions.get(attr, []) if str(v).strip()}
            for dim, attr in DIM_TO_PROFILE_ATTR.items()
        }
        # Capture actual negated items detected by clause negation scoping or negated heuristic candidates
        neg_set = {str(v).strip() for v in pp.negated if str(v).strip()}
        for neg_phrase in find_negated_phrases(narrative):
            if str(neg_phrase).strip():
                neg_set.add(str(neg_phrase).strip())
        pred["NEGATED"] = neg_set
        return pred

    if mode == "chat":
        pp = extract_all_slots_with_result(narrative, mock_mode=True, is_llm_online=False)
        pred = {
            dim: {str(v).strip() for v in pp.dimensions.get(attr, []) if str(v).strip()}
            for dim, attr in DIM_TO_PROFILE_ATTR.items()
        }
        neg_set = {str(v).strip() for v in pp.negated if str(v).strip()}
        for neg_phrase in find_negated_phrases(narrative):
            if str(neg_phrase).strip():
                neg_set.add(str(neg_phrase).strip())
        pred["NEGATED"] = neg_set
        return pred

    assert orchestrator is not None
    profile = orchestrator.extract_profile(narrative, section_id=1)
    return profile_to_dim_sets(profile)


def score_case(
    case: Dict[str, Any],
    predicted: Dict[str, Set[str]],
    threshold: float = 0.5,
) -> Dict[str, Any]:
    """Score one benchmark case across dimensions (strict + partial), negations, and boundary hygiene."""
    expected = case.get("expected", {})
    optional = case.get("optional", {})
    aliases = case.get("aliases", {})
    narrative = case.get("narrative", "")

    per_dim_partial: Dict[str, Dict[str, Any]] = {}
    per_dim_strict: Dict[str, Dict[str, Any]] = {}
    all_pred_spans: List[str] = []

    for dim in DIMENSIONS:
        p_set = predicted.get(dim, set())
        all_pred_spans.extend(p_set)
        g_list = expected.get(dim, [])
        opt_list = optional.get(dim, [])
        alias_map = aliases.get(dim, {})

        tp_p, fp_p, fn_p = _match_with_aliases(p_set, g_list, opt_list, alias_map, threshold=threshold, strict=False)
        per_dim_partial[dim] = _dim_prf(tp_p, fp_p, fn_p)

        tp_s, fp_s, fn_s = _match_with_aliases(p_set, g_list, opt_list, alias_map, threshold=threshold, strict=True)
        per_dim_strict[dim] = _dim_prf(tp_s, fp_s, fn_s)

    pred_neg = predicted.get("NEGATED", set())
    gold_neg = expected.get("NEGATED", [])
    neg_tp, neg_fp, neg_fn = _match_with_aliases(
        pred_neg, gold_neg, [], aliases.get("NEGATED", {}), threshold=threshold, strict=False
    )

    fw_count = sum(1 for sp in all_pred_spans if ends_with_function_word(sp))
    lc_count = sum(1 for sp in all_pred_spans if starts_with_conj_or_prep(sp))
    bt_count = sum(1 for sp in all_pred_spans if is_bare_trigger_with_complement(narrative, sp))
    total = len(all_pred_spans)

    return {
        "case_id": case["id"],
        "per_dimension": per_dim_partial,
        "per_dimension_strict": per_dim_strict,
        "negation_fp": neg_fp,
        "negation_fn": neg_fn,
        "negation_tp": neg_tp,
        "predicted_span_count": total,
        "function_word_endings": fw_count,
        "function_word_ending_pct": round((100.0 * fw_count / total) if total else 0.0, 2),
        "leading_conj_prep_count": lc_count,
        "leading_conj_prep_pct": round((100.0 * lc_count / total) if total else 0.0, 2),
        "bare_trigger_count": bt_count,
        "bare_trigger_pct": round((100.0 * bt_count / total) if total else 0.0, 2),
    }


def _aggregate_dim_metrics(
    case_reports: List[Dict[str, Any]], key: str
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Optional[float]]]:
    agg: Dict[str, Dict[str, int]] = {d: {"tp": 0, "fp": 0, "fn": 0} for d in DIMENSIONS}
    for rep in case_reports:
        for d in DIMENSIONS:
            agg[d]["tp"] += rep[key][d]["tp"]
            agg[d]["fp"] += rep[key][d]["fp"]
            agg[d]["fn"] += rep[key][d]["fn"]

    dim_summary: Dict[str, Dict[str, Any]] = {}
    precs: List[float] = []
    recs: List[float] = []
    f1s: List[float] = []
    for d in DIMENSIONS:
        c = agg[d]
        res = _dim_prf(c["tp"], c["fp"], c["fn"])
        dim_summary[d] = res
        if res["precision"] is not None:
            precs.append(float(res["precision"]))
        if res["recall"] is not None:
            recs.append(float(res["recall"]))
        if res["f1"] is not None:
            f1s.append(float(res["f1"]))

    macro: Dict[str, Optional[float]] = {
        "precision": round(sum(precs) / len(precs), 4) if precs else None,
        "recall": round(sum(recs) / len(recs), 4) if recs else None,
        "f1": round(sum(f1s) / len(f1s), 4) if f1s else None,
    }
    return dim_summary, macro


def _build_orchestrator_for_mode(mode: str) -> Optional[PipelineOrchestrator]:
    if mode in {"tier1", "chat"}:
        return None
    if mode == "synthetic_repair":
        return PipelineOrchestrator(
            ner=StubFragmentNER(),
            resolver=SymptomResolver(mock_mode=True),
            vector_store=object(),
            ranker=object(),
            mock_mode=True,
        )
    if mode == "tier1+rules":
        return PipelineOrchestrator(
            ner=_EmptyNER(),
            resolver=SymptomResolver(mock_mode=True),
            vector_store=object(),
            ranker=object(),
            mock_mode=False,
        )
    if mode.startswith("replay:"):
        engine = mode.split(":", 1)[1].strip()
        if not engine:
            raise ValueError("Replay mode must specify engine name: replay:<engine>")
        replay_ner = ReplayNER(engine)
        return PipelineOrchestrator(
            ner=replay_ner,
            resolver=SymptomResolver(mock_mode=True),
            vector_store=object(),
            ranker=object(),
            mock_mode=False,
        )
    raise ValueError(f"Unsupported evaluation mode: {mode!r}")


def evaluate_pipeline_on_gold(
    fixture_path: Optional[Path] = None,
    mode: str = "tier1+rules",
    split: Optional[str] = None,
) -> Dict[str, Any]:
    """Run offline extraction across fixture split and return honest strict/partial/boundary metrics."""
    cases = load_gold_cases(fixture_path=fixture_path, split=split)
    orchestrator = _build_orchestrator_for_mode(mode)
    case_reports: List[Dict[str, Any]] = []

    total_neg_fp = 0
    total_neg_fn = 0
    total_preds = 0
    total_fw = 0
    total_lc = 0
    total_bt = 0

    for case in cases:
        narrative = case["narrative"]
        pred_map = _extract_predictions_for_case(narrative, mode=mode, orchestrator=orchestrator)
        rep = score_case(case, pred_map)
        case_reports.append(rep)
        total_neg_fp += rep["negation_fp"]
        total_neg_fn += rep["negation_fn"]
        total_preds += rep["predicted_span_count"]
        total_fw += rep["function_word_endings"]
        total_lc += rep["leading_conj_prep_count"]
        total_bt += rep["bare_trigger_count"]

    dim_partial, macro_partial = _aggregate_dim_metrics(case_reports, "per_dimension")
    dim_strict, macro_strict = _aggregate_dim_metrics(case_reports, "per_dimension_strict")
    na_dims = [d for d in DIMENSIONS if dim_partial[d]["na"]]

    def _pct(cnt: int) -> float:
        return round((100.0 * cnt / total_preds) if total_preds else 0.0, 2)

    return {
        "mode": mode,
        "split": split or ("custom" if fixture_path else "gold"),
        "num_cases": len(cases),
        "cases": case_reports,
        "dimensions": dim_partial,
        "dimensions_strict": dim_strict,
        "macro_partial": macro_partial,
        "macro_strict": macro_strict,
        "na_dimensions": na_dims,
        "negation_false_positives": total_neg_fp,
        "negation_misses": total_neg_fn,
        "total_predicted_spans": total_preds,
        "function_word_ending_pct": _pct(total_fw),
        "leading_conj_prep_pct": _pct(total_lc),
        "bare_trigger_pct": _pct(total_bt),
    }


def _fmt_stat(val: Optional[float]) -> str:
    return f"{val:.2f}" if val is not None else "N/A "


def format_score_report(summary: Dict[str, Any]) -> str:
    """Format score summary table with partial & strict P/R/F1, N/A tags, and boundary stats."""
    lines = [
        f"=== Extraction Score ({summary['mode']} | split={summary['split']} | cases={summary['num_cases']}) ===",
        "  DIM      | PARTIAL (P / R / F1)      | STRICT (P / R / F1)       | TP  FP  FN",
    ]
    for dim in DIMENSIONS:
        p_st = summary["dimensions"][dim]
        s_st = summary["dimensions_strict"][dim]
        if p_st["na"]:
            lines.append(f"  {dim:8s} | N/A                       | N/A                       |  0   0   0")
        else:
            p_str = f"{_fmt_stat(p_st['precision'])}/{_fmt_stat(p_st['recall'])}/{_fmt_stat(p_st['f1'])}"
            s_str = f"{_fmt_stat(s_st['precision'])}/{_fmt_stat(s_st['recall'])}/{_fmt_stat(s_st['f1'])}"
            lines.append(f"  {dim:8s} | {p_str:25s} | {s_str:25s} | {p_st['tp']:2d}  {p_st['fp']:2d}  {p_st['fn']:2d}")
    mp = summary["macro_partial"]
    ms = summary["macro_strict"]
    lines.append(
        f"  MACRO    | {_fmt_stat(mp['precision'])}/{_fmt_stat(mp['recall'])}/{_fmt_stat(mp['f1']):15s} | "
        f"{_fmt_stat(ms['precision'])}/{_fmt_stat(ms['recall'])}/{_fmt_stat(ms['f1'])}"
    )
    if summary["na_dimensions"]:
        lines.append(f"N/A dimensions (excluded from macro): {', '.join(summary['na_dimensions'])}")
    lines.append(f"Negation false positives        : {summary['negation_false_positives']}")
    lines.append(f"Negation misses                 : {summary['negation_misses']}")
    lines.append(f"Leading conj/prep starts (%)    : {summary['leading_conj_prep_pct']:.2f}%")
    lines.append(f"Function-word endings (%)       : {summary['function_word_ending_pct']:.2f}%")
    lines.append(f"Bare-trigger spans (%)          : {summary['bare_trigger_pct']:.2f}%")
    return "\n".join(lines)


def _valid_mode(value: str) -> str:
    if value in {"tier1", "tier1+rules", "chat", "synthetic_repair"}:
        return value
    if value.startswith("replay:") and len(value.split(":", 1)[1].strip()) > 0:
        return value
    raise argparse.ArgumentTypeError("mode must be one of: tier1, tier1+rules, chat, synthetic_repair, replay:<engine>")


def main(argv: Optional[List[str]] = None) -> int:
    """CLI entrypoint for offline extraction scoring."""
    parser = argparse.ArgumentParser(description="Score Kent-AI extraction against gold/dev/heldout splits.")
    parser.add_argument("--fixture", type=Path, default=None, help="Explicit path to a JSON fixture.")
    parser.add_argument(
        "--split",
        choices=sorted(SPLIT_TO_FIXTURE.keys()),
        default=None,
        help="Fixture split to evaluate (default: gold).",
    )
    parser.add_argument(
        "--mode",
        type=_valid_mode,
        default="tier1+rules",
        help="Extraction path to score: tier1 | tier1+rules | chat | synthetic_repair | replay:<engine>",
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    args = parser.parse_args(argv)

    summary = evaluate_pipeline_on_gold(fixture_path=args.fixture, mode=args.mode, split=args.split)
    if args.json:
        print(json.dumps(summary, indent=2))
        return 0
    print(format_score_report(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
