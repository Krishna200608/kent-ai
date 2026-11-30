"""Shared deterministic clinical clause splitting, negation scoping, and OCR cleanup helpers."""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

_CLAUSE_SPLIT_RE = re.compile(
    r"[,;\n!?]+"
    r"|(?<!\ba\.m)(?<!\bp\.m)(?<!\ba)(?<!\bp)(?<!\bdr)(?<!\bmr)(?<!\bmrs)(?<!\d)\.(?!m\b|\d)"
    r"|\b(?:but|however|although|except|whereas|while|yet)\b"
    r"|\band\s+(?=(?:worse|better|aggrav\w*|relie\w*|sooth\w*|eas\w*|improv\w*|makes?\s+it\s+(?:worse|better)))",
    re.IGNORECASE,
)

_SENTENCE_SPLIT_RE = re.compile(
    r"(?<=[!?])\s+"
    r"|(?<!\bdr)(?<!\bmr)(?<!\bmrs)(?<!\be\.g)(?<!\bi\.e)(?<!\d)"
    r"(?:(?<!\ba\.m)(?<!\bp\.m)\.(?=\s|$)|(?<=\ba\.m|\bp\.m)\.(?=\s+[A-Z]))"
)

_NEGATION_CUE_RE = re.compile(
    r"\b(?:no|not|never|without|denies|denied|deny|free of|neither|nor|"
    r"absence of|lack of|no sign of|don['’]?t|doesn['’]?t|didn['’]?t|"
    r"haven['’]?t|hasn['’]?t|isn['’]?t|aren['’]?t|wasn['’]?t|weren['’]?t|"
    r"won['’]?t|cannot|can['’]?t)\b",
    re.IGNORECASE,
)

# Pseudo-negation phrases or scope-terminating shifts inside a clause
_PSEUDO_NEGATION_RE = re.compile(r"\b(?:not\s+only|not\s+just|no\s+wonder)\b", re.IGNORECASE)
_SCOPE_TERMINATOR_RE = re.compile(
    r"\b(?:only|except|instead|rather|later|now|suddenly)\b"
    r"|\b(?:at\s+(?:\d|midnight|noon|night|morning|evening)|in\s+the\s+(?:morning|afternoon|evening|forenoon)|every\s+(?:morning|night|evening|day)|when\b|after\b|before\b)"
    r"|\band\s+(?:i\s+(?:feel|have|am|noticed|get)|my\s+|there\s+is|it\s+(?:is|feels)|"
    r"she\s+(?:has|is|feels)|he\s+(?:has|is|feels))\b",
    re.IGNORECASE,
)

_MODALITY_NEGATION_PREFIX_RE = re.compile(
    r"\b(?:no|not|never|hardly|barely|without|don['’]?t|doesn['’]?t|didn['’]?t|"
    r"won['’]?t|can['’]?t|cannot|does\s+not|did\s+not|do\s+not|will\s+not|fails?\s+to)\s*$",
    re.IGNORECASE,
)


def extract_first_sentence(text: str) -> str:
    """Extract the first clinical sentence while preserving abbreviations like 'a.m.' / 'Dr.'."""
    stripped = (text or "").strip()
    if not stripped:
        return ""
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(stripped) if p and p.strip()]
    return parts[0] if parts else stripped


def split_clinical_clauses(text: str) -> List[Tuple[int, int, str]]:
    """Split text into clauses returning (start_offset, end_offset, clause_text)."""
    if not text:
        return []
    clauses: List[Tuple[int, int, str]] = []
    last = 0
    for match in _CLAUSE_SPLIT_RE.finditer(text):
        seg = text[last : match.start()]
        if seg.strip():
            lead_ws = len(seg) - len(seg.lstrip())
            trail_ws = len(seg) - len(seg.rstrip())
            c_start = last + lead_ws
            c_end = match.start() - trail_ws
            clauses.append((c_start, c_end, text[c_start:c_end]))
        last = match.end()
    tail = text[last:]
    if tail.strip():
        lead_ws = len(tail) - len(tail.lstrip())
        trail_ws = len(tail) - len(tail.rstrip())
        c_start = last + lead_ws
        c_end = len(text) - trail_ws
        clauses.append((c_start, c_end, text[c_start:c_end]))
    return clauses


def extract_negated_spans(text: str) -> List[Tuple[int, int, str]]:
    """Return character intervals (start, end, substring) within forward negation scope."""
    if not text:
        return []
    negated_ranges: List[Tuple[int, int, str]] = []
    for c_start, c_end, clause in split_clinical_clauses(text):
        for cue in _NEGATION_CUE_RE.finditer(clause):
            snippet_after = clause[cue.start() :]
            if _PSEUDO_NEGATION_RE.match(snippet_after):
                continue
            scope_end = c_end
            term_match = _SCOPE_TERMINATOR_RE.search(clause, pos=cue.end())
            if term_match:
                scope_end = c_start + term_match.start()
            abs_start = c_start + cue.start()
            if scope_end > abs_start:
                negated_ranges.append((abs_start, scope_end, text[abs_start:scope_end]))
    return negated_ranges


def find_negated_phrases(text: str) -> List[str]:
    """Extract lowercase phrase strings directly governed by clinical negation cues."""
    phrases: List[str] = []
    seen = set()
    pattern = re.compile(
        r"\b(?:no|not|never|without|denies|denied|free of)\s+([a-zA-Z0-9\s\-']+?)"
        r"(?:[,.]|$|\bbut\b|\band\b|\bor\b)",
        re.IGNORECASE,
    )
    for m in pattern.finditer(text or ""):
        phrase = re.sub(r"\s+", " ", m.group(1)).strip().lower()
        if phrase and phrase not in seen:
            seen.add(phrase)
            phrases.append(phrase)
    return phrases


def is_span_negated(
    text: str,
    span_text: str,
    span_start: Optional[int] = None,
    span_end: Optional[int] = None,
) -> bool:
    """Return True if a candidate entity span (by offset or un-negated positive check) is negated."""
    if not text or not span_text:
        return False
    neg_ranges = extract_negated_spans(text)
    if not neg_ranges:
        return False

    if span_start is not None and span_end is not None and span_end > span_start >= 0:
        return any(n_s <= span_start and span_start < n_e for n_s, n_e, _ in neg_ranges)

    # Without explicit offsets, return True only when EVERY occurrence in text is negated
    matches = list(re.finditer(r"\b" + re.escape(span_text.strip()) + r"\b", text, re.IGNORECASE))
    if not matches:
        clean_low = span_text.strip().lower()
        return all(
            clean_low in scope_txt.lower()
            for _, _, scope_txt in neg_ranges
        ) if neg_ranges and any(clean_low in st.lower() for _, _, st in neg_ranges) else False

    return all(
        any(n_s <= m.start() < n_e for n_s, n_e, _ in neg_ranges)
        for m in matches
    )


def has_unnegated_pattern_match(text: str, pattern: str) -> bool:
    """Return True if at least one match of pattern inside text is NOT directly negated."""
    for m in re.finditer(pattern, text, re.IGNORECASE):
        prefix = text[max(0, m.start() - 24) : m.start()]
        if _MODALITY_NEGATION_PREFIX_RE.search(prefix.rstrip()):
            continue
        # Also skip "gives no relief" / "offers no help" forms
        if re.search(r"\b(?:no|not|without|never)\s+(?:\w+\s+){0,2}$", prefix, re.IGNORECASE):
            continue
        return True
    return False


def clean_repertory_ocr_text(text: str) -> str:
    """Normalize scanned Kent Repertory rubric paths by repairing OCR glyphs and abbreviations."""
    if not text:
        return ""
    cleaned = text.replace("’", "'").replace("‘", "'").replace("”", '"').replace("“", '"')
    cleaned = re.sub(r"[®©™¥§¶†‡°•]", " ", cleaned)
    # Restore missing trailing periods on standard Kent time tokens (11 a.m -> 11 a.m.)
    cleaned = re.sub(r"\b([ap]\.m)(?!\.)", r"\1.", cleaned, flags=re.IGNORECASE)
    # Strip stray '>' whitespace artifacts and standalone isolated single-digit page scan noise
    cleaned = re.sub(r"\s*>\s*", " > ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def compute_jaccard_set_overlap(
    pred_set: set[str],
    gold_set: set[str],
    threshold: float = 0.5,
) -> Tuple[int, int, int]:
    """Compute true/false positives and false negatives using token-Jaccard span matching."""
    tp = 0
    matched_gold: set[str] = set()

    for pred in pred_set:
        p_toks = set(pred.lower().split())
        best_match: Optional[str] = None
        best_jaccard = 0.0
        for gold in gold_set:
            if gold in matched_gold:
                continue
            g_toks = set(gold.lower().split())
            union = len(p_toks | g_toks)
            jaccard = len(p_toks & g_toks) / union if union > 0 else 0.0
            if jaccard >= threshold and jaccard > best_jaccard:
                best_jaccard = jaccard
                best_match = gold
        if best_match is not None:
            tp += 1
            matched_gold.add(best_match)

    fp = len(pred_set) - tp
    fn = len(gold_set) - len(matched_gold)
    return tp, fp, fn
