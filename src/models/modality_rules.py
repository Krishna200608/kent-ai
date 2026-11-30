"""Deterministic cue->object extractor for clinical modalities and temporal spans (WP4).

Loads all regex rules and cues from configs/extraction_vocabulary.yaml:modality_patterns
and respects WP1 negation & insight rules. Supports primary + secondary labels.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from src.config import get_extraction_vocabulary
from src.models.text_rules import (
    has_unnegated_pattern_match,
    is_span_negated,
    split_clinical_clauses,
)

_TEMPORAL_PHRASE_CHECK_RE = re.compile(
    r"\b(?:evening|dusk|night|morning|afternoon|midnight|noon|twilight|dark|"
    r"\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?))\b",
    re.IGNORECASE,
)


def _trim_span_offsets(text: str, raw_start: int, raw_end: int) -> Tuple[int, int]:
    """Trim leading/trailing whitespace and clause punctuation from [raw_start, raw_end)."""
    s, e = int(raw_start), int(raw_end)
    while s < e and (text[s].isspace() or text[s] in ",.;:"):
        s += 1
    while e > s and (text[e - 1].isspace() or text[e - 1] in ",.;:"):
        e -= 1
    return s, e


def extract_modality_and_temporal_spans(
    text: str,
    vocab_cfg: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Extract MOD_AGG, MOD_AMEL, and TEMP spans (including multi-label TIME+MOD_AGG).

    Args:
        text: Patient narrative or utterance.
        vocab_cfg: Optional preloaded ``extraction_vocabulary.yaml`` dictionary.

    Returns:
        List of entity dictionaries with ``text``, ``label``, ``labels``, ``start``, ``end``,
        ``confidence``, and ``origin: "rule"``.
    """
    if not text or not text.strip():
        return []

    cfg = vocab_cfg if vocab_cfg is not None else get_extraction_vocabulary()
    mod_cfg = cfg.get("modality_patterns", {}) or {}
    dual_prefixes = [
        re.compile(str(p), re.IGNORECASE)
        for p in mod_cfg.get(
            "dual_temporal_agg_prefixes",
            [r"\bworse\s+$", r"\bworse\s+[^,.;!?]+\band\s+$"],
        )
    ]

    extracted: List[Dict[str, Any]] = []

    def _add_candidate(
        s: int,
        e: int,
        labels: List[str],
        confidence: float,
    ) -> None:
        s_clean, e_clean = _trim_span_offsets(text, s, e)
        if e_clean <= s_clean:
            return
        span_text = text[s_clean:e_clean]
        if is_span_negated(text, span_text, span_start=s_clean, span_end=e_clean):
            return
        extracted.append(
            {
                "text": span_text,
                "label": labels[0],
                "labels": list(dict.fromkeys(labels)),
                "start": s_clean,
                "end": e_clean,
                "confidence": float(confidence),
                "origin": "rule",
            }
        )

    for c_start, _, clause in split_clinical_clauses(text):
        # 1. Aggravation patterns
        for rule in mod_cfg.get("aggravation", []):
            pat_str = str(rule.get("pattern", "")).strip()
            if not pat_str:
                continue
            mode = str(rule.get("capture_mode", "full")).lower()
            conf = float(rule.get("confidence", 0.88))
            for m in re.finditer(pat_str, clause, re.IGNORECASE):
                grp_idx = (
                    1 if (mode == "group1" and m.lastindex and m.lastindex >= 1) else 0
                )
                raw_sub = m.group(grp_idx)
                if not raw_sub or not raw_sub.strip():
                    continue
                if not has_unnegated_pattern_match(
                    clause[: m.end()], re.escape(m.group(0).split()[0])
                ):
                    continue
                abs_s = c_start + m.start(grp_idx)
                abs_e = c_start + m.end(grp_idx)
                # Strip leading "after eating"-style prefix? Keep "worse in the evening around dusk" dual-labeled TEMP+MOD_AGG
                if _TEMPORAL_PHRASE_CHECK_RE.search(raw_sub) and re.search(
                    r"\b(?:worse|aggravated)\b", raw_sub, re.IGNORECASE
                ):
                    labels = ["TEMP", "MOD_AGG"]
                else:
                    labels = ["MOD_AGG"]
                _add_candidate(abs_s, abs_e, labels, conf)

        # 2. Amelioration patterns (strictly honor negated relief checks via has_unnegated_pattern_match)
        for rule in mod_cfg.get("amelioration", []):
            pat_str = str(rule.get("pattern", "")).strip()
            if not pat_str:
                continue
            mode = str(rule.get("capture_mode", "full")).lower()
            conf = float(rule.get("confidence", 0.88))
            if not has_unnegated_pattern_match(
                clause, r"\b(?:better|relie\w*|sooth\w*|eas\w*)\b"
            ):
                continue
            for m in re.finditer(pat_str, clause, re.IGNORECASE):
                grp_idx = (
                    1 if (mode == "group1" and m.lastindex and m.lastindex >= 1) else 0
                )
                abs_s = c_start + m.start(grp_idx)
                abs_e = c_start + m.end(grp_idx)
                _add_candidate(abs_s, abs_e, ["MOD_AMEL"], conf)

        # 3. Temporal patterns (+ MOD_AGG secondary if directly governed by "worse ...")
        for rule in mod_cfg.get("temporal", []):
            pat_str = str(rule.get("pattern", "")).strip()
            if not pat_str:
                continue
            conf = float(rule.get("confidence", 0.86))
            for m in re.finditer(pat_str, clause, re.IGNORECASE):
                rel_s, rel_e = m.start(), m.end()
                prefix = clause[:rel_s]
                labels = ["TEMP"]
                if any(dp.search(prefix) for dp in dual_prefixes):
                    labels = ["TEMP", "MOD_AGG"]
                _add_candidate(c_start + rel_s, c_start + rel_e, labels, conf)

    # Deduplicate overlapping spans from the rule engine (prefer longer / multi-label)
    extracted.sort(key=lambda e: (e["start"], -(e["end"] - e["start"])))
    deduped: List[Dict[str, Any]] = []
    for cand in extracted:
        matched = False
        for prev in deduped:
            overlap = min(prev["end"], cand["end"]) - max(prev["start"], cand["start"])
            if overlap <= 0:
                continue
            same_or_mod_group = bool(set(prev["labels"]) & set(cand["labels"])) or (
                set(prev["labels"]).issubset({"TEMP", "MOD_AGG"})
                and set(cand["labels"]).issubset({"TEMP", "MOD_AGG"})
            )
            if same_or_mod_group:
                matched = True
                for lb in cand["labels"]:
                    if lb not in prev["labels"]:
                        prev["labels"].append(lb)
                prev["label"] = prev["labels"][0]
                if cand["confidence"] > prev["confidence"]:
                    prev["confidence"] = cand["confidence"]
                break
        if not matched:
            deduped.append(cand)

    return deduped
