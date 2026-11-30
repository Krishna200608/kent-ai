"""Deterministic cue->object extractor for clinical modalities and temporal spans (WP4).

Loads all regex rules and cues from configs/extraction_vocabulary.yaml:modality_patterns
and respects WP1 negation & insight rules. Supports primary + secondary labels.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from src.config import get_extraction_vocabulary
from src.models.text_rules import (
    find_insight_spans,
    has_unnegated_pattern_match,
    is_span_negated,
    split_clinical_clauses,
)

_TEMPORAL_PHRASE_CHECK_RE = re.compile(
    r"\b(?:evening|dusk|night|morning|forenoon|afternoon|midnight|noon|twilight|dark|dawn|"
    r"sunrise|sunset|bedtime|lunch|breakfast|dinner|every\s+\w+|each\s+\w+|"
    r"mondays?|tuesdays?|wednesdays?|thursdays?|fridays?|saturdays?|sundays?|"
    r"period|menses|menstruation|\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)|"
    r"around\s+(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve))\b",
    re.IGNORECASE,
)

_NON_TEMPORAL_DURATION_RE = re.compile(
    r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december|"
    r"spring|summer|autumn|fall|winter|years?|months?|weeks?|all\s+day)\b",
    re.IGNORECASE,
)

_LEADING_CONNECTOR_RE = re.compile(
    r"^(?:and|but|or|so|yet|though|although|while|when|if|since|unless|that|this|it)\s+",
    re.IGNORECASE,
)

_MODALITY_CLAUSE_CUE_RE = re.compile(
    r"\b(?:worse|better|aggravat\w*|relie\w*|worsen\w*|flares?\s+up|starts?)\b",
    re.IGNORECASE,
)

_NEGATIVE_SUBJECT_WORDS = {"nothing", "none", "nobody", "no one", "little", "it"}

_RELIEF_CUE_RE = r"\b(?:better|relie\w*|sooth\w*|eas(?:e[sd]?|ing|ier)|lighter|gentler|calm\w*|relax\w*|loosen\w*|settl\w*|help\w*|at\s+ease)\b"


def _trim_span_offsets(text: str, raw_start: int, raw_end: int) -> Tuple[int, int]:
    """Trim leading/trailing whitespace and clause punctuation from [raw_start, raw_end)."""
    s, e = int(raw_start), int(raw_end)
    while s < e and (text[s].isspace() or text[s] in ",.;:"):
        s += 1
    while e > s and (text[e - 1].isspace() or text[e - 1] in ",.;:"):
        e -= 1
    return s, e


_VERBOSE_MODAL_PREFIX_RE = re.compile(
    r"^(?:flares?\s+up(?:\s+badly)?\s+(?:when|whenever|if)\s+(?:i\s+)?|"
    r"(?:find|finds|get|gets)\s+(?:a\s+bit\s+of\s+|some\s+)?relief\s+(?:when|with|from|by|after)\s+|"
    r"turning\s+(?:much\s+)?(?:gentler|better|lighter|easier)\s+(?:only\s+)?when\s+(?:i\s+)?|"
    r"eas(?:e|ed|ing)\s+after\s+)",
    re.IGNORECASE,
)


def _split_or_add_verbose(
    text: str,
    abs_s: int,
    abs_e: int,
    default_labels: List[str],
    conf: float,
    add_fn: Any,
) -> bool:
    """Handle verbose modality prefix stripping and coordinate 'A or hear B' splits cleanly."""
    snippet = text[abs_s:abs_e]
    pm = _VERBOSE_MODAL_PREFIX_RE.match(snippet)
    if not pm:
        return False
    sub_s = abs_s + pm.end()
    sub_e = abs_e
    sub_txt = text[sub_s:sub_e]
    # Trim trailing "at <clock/time>" ONLY when a time phrase sits cleanly after a verb/adverb object
    tm = re.search(
        r"\s+\bat\s+(?:sunrise|sunset|noon|midnight|dusk|dawn|\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?))$",
        sub_txt,
        re.IGNORECASE,
    )
    if tm:
        sub_e = sub_s + tm.start()
        sub_txt = text[sub_s:sub_e]
    coord_or = re.match(r"^(.+?)\s+or\s+(?:hear\s+|when\s+)?(.+)$", sub_txt, re.IGNORECASE)
    if coord_or:
        add_fn(sub_s + coord_or.start(1), sub_s + coord_or.end(1), default_labels, conf)
        add_fn(sub_s + coord_or.start(2), sub_s + coord_or.end(2), default_labels, conf)
    else:
        add_fn(sub_s, sub_e, default_labels, conf)
    return True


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

    clauses = split_clinical_clauses(text)
    insight_spans = find_insight_spans(text)

    for c_idx, (c_start, _, clause) in enumerate(clauses):
        prev_clause = clauses[c_idx - 1][2] if c_idx > 0 else ""
        clause_has_agg_word = bool(
            re.search(r"\b(?:worse|aggravat\w*|worsen\w*|irritat\w*|angr\w*|upset|panic)\b", clause, re.IGNORECASE)
        )
        clause_or_prev_has_amel = has_unnegated_pattern_match(clause, _RELIEF_CUE_RE) or (
            not clause_has_agg_word and bool(prev_clause) and has_unnegated_pattern_match(prev_clause, _RELIEF_CUE_RE)
        )

        # 1. Aggravation patterns
        for rule in mod_cfg.get("aggravation", []):
            pat_str = str(rule.get("pattern", "")).strip()
            if not pat_str:
                continue
            if rule.get("skip_if_amel_clause", False) and clause_or_prev_has_amel:
                continue
            mode = str(rule.get("capture_mode", "full")).lower()
            conf = float(rule.get("confidence", 0.88))
            for m in re.finditer(pat_str, clause, re.IGNORECASE):
                grp_idx = 1 if (mode == "group1" and m.lastindex and m.lastindex >= 1) else 0
                raw_sub = m.group(grp_idx)
                if not raw_sub or not raw_sub.strip():
                    continue
                if not has_unnegated_pattern_match(clause[: m.end()], re.escape(m.group(0).split()[0])):
                    continue
                abs_s = c_start + m.start(grp_idx)
                abs_e = c_start + m.end(grp_idx)
                if any(ins_s <= abs_s < ins_e for ins_s, ins_e, _ in insight_spans):
                    continue
                if mode == "group1":
                    while True:
                        lm = _LEADING_CONNECTOR_RE.match(text[abs_s:abs_e])
                        if not lm:
                            break
                        abs_s += lm.end()
                    if text[abs_s:abs_e].strip().lower() in _NEGATIVE_SUBJECT_WORDS:
                        continue
                if _TEMPORAL_PHRASE_CHECK_RE.search(text[abs_s:abs_e]) and re.search(
                    r"\b(?:worse|aggravated)\b", text[abs_s:abs_e], re.IGNORECASE
                ):
                    labels = ["TEMP", "MOD_AGG"]
                else:
                    labels = ["MOD_AGG"]

                # Split coordinate "worse from A and B" when both A & B are standalone modality vocab items
                agg_vocab = {str(v).strip().lower() for v in cfg.get("dimensions", {}).get("modality_agg", [])}
                coord_m = re.match(
                    r"^(?:worse|aggravated)\s+(?:from|by|with)\s+(.+?)\s+and\s+(.+)$",
                    text[abs_s:abs_e].strip(),
                    re.IGNORECASE,
                )
                if (
                    coord_m
                    and coord_m.group(1).strip().lower() in agg_vocab
                    and coord_m.group(2).strip().lower() in agg_vocab
                ):
                    _add_candidate(abs_s + coord_m.start(1), abs_s + coord_m.end(1), ["MOD_AGG"], conf)
                    _add_candidate(abs_s + coord_m.start(2), abs_s + coord_m.end(2), ["MOD_AGG"], conf)
                elif not _split_or_add_verbose(text, abs_s, abs_e, labels, conf, _add_candidate):
                    _add_candidate(abs_s, abs_e, labels, conf)

        # 2. Amelioration patterns (strictly honor negated relief checks via has_unnegated_pattern_match)
        for rule in mod_cfg.get("amelioration", []):
            pat_str = str(rule.get("pattern", "")).strip()
            if not pat_str:
                continue
            mode = str(rule.get("capture_mode", "full")).lower()
            conf = float(rule.get("confidence", 0.88))
            if not has_unnegated_pattern_match(clause, _RELIEF_CUE_RE):
                continue
            for m in re.finditer(pat_str, clause, re.IGNORECASE):
                grp_idx = 1 if (mode == "group1" and m.lastindex and m.lastindex >= 1) else 0
                abs_s = c_start + m.start(grp_idx)
                abs_e = c_start + m.end(grp_idx)
                if mode == "group1":
                    while True:
                        lm = _LEADING_CONNECTOR_RE.match(text[abs_s:abs_e])
                        if not lm:
                            break
                        abs_s += lm.end()
                    if text[abs_s:abs_e].strip().lower() in _NEGATIVE_SUBJECT_WORDS:
                        continue
                if not _split_or_add_verbose(text, abs_s, abs_e, ["MOD_AMEL"], conf, _add_candidate):
                    _add_candidate(abs_s, abs_e, ["MOD_AMEL"], conf)

        # 3. Temporal patterns (+ MOD_AGG secondary if directly governed by "worse ...")
        for rule in mod_cfg.get("temporal", []):
            pat_str = str(rule.get("pattern", "")).strip()
            if not pat_str:
                continue
            if rule.get("requires_modality", False) and not _MODALITY_CLAUSE_CUE_RE.search(clause):
                continue
            conf = float(rule.get("confidence", 0.86))
            for m in re.finditer(pat_str, clause, re.IGNORECASE):
                rel_s, rel_e = m.start(), m.end()
                cand_txt = clause[rel_s:rel_e].strip()
                if _NON_TEMPORAL_DURATION_RE.search(cand_txt):
                    continue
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
                set(prev["labels"]).issubset({"TEMP", "MOD_AGG"}) and set(cand["labels"]).issubset({"TEMP", "MOD_AGG"})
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
