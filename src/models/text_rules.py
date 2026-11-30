"""Shared deterministic clinical clause splitting, negation scoping, and OCR cleanup helpers."""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

_CLAUSE_SPLIT_RE = re.compile(
    r"[,;\n!?]+|:(?!\d)"
    r"|(?<!\ba\.m)(?<!\bp\.m)(?<!\ba)(?<!\bp)(?<!\bdr)(?<!\bmr)(?<!\bmrs)(?<!\d)\.(?!m\b|\d)"
    r"|\b(?:but|however|although|except|whereas|while|yet)\b"
    r"|\band\s+(?=(?:worse|better|aggrav\w*|relie\w*|sooth\w*|eas(?:e[sd]?|ing|ier)\b|improv\w*|makes?\s+it\s+(?:worse|better)))",
    re.IGNORECASE,
)

_SENTENCE_SPLIT_RE = re.compile(
    r"(?<=[!?])\s+"
    r"|(?<!\bdr)(?<!\bmr)(?<!\bmrs)(?<!\be\.g)(?<!\bi\.e)(?<!\d)"
    r"(?:(?<!\ba\.m)(?<!\bp\.m)\.(?=\s|$)|(?<=\ba\.m|\bp\.m)\.(?=\s+[A-Z]))"
)

_NEGATION_CUE_RE = re.compile(
    r"\b(?:"
    r"no(?:\s+sign\s+of)?"
    r"|not\s+(?!(?:only|just|sure|really\s+sure|very\s+(?:much|often))\b)"
    r"|never"
    r"|without"
    r"|denies|denied|deny"
    r"|free\s+of"
    r"|neither|nor"
    r"|absence\s+of|lack\s+of"
    r"|(?:don['’]?t|doesn['’]?t|didn['’]?t|haven['’]?t|hasn['’]?t)\s+(?:have|had|feel|felt|get|got|experience[sd]?|notice[sd]?)"
    r"|(?:do|does|did|have|has)\s+not\s+(?:have|had|feel|felt|get|got|experience[sd]?|notice[sd]?)"
    r"|(?:isn['’]?t|aren['’]?t|wasn['’]?t|weren['’]?t)"
    r")\b",
    re.IGNORECASE,
)

# Insight / reality-testing qualifiers must never trigger clinical symptom denial.
_INSIGHT_QUALIFIER_RE = re.compile(
    r"(?:"
    r"(?:even\s+)?(?:though|although)\s+i\s+(?:know|knew|realize[sd]?|tell\s+myself|told\s+myself)\b[^,;.!?]*"
    r"|\bi\s+(?:know|knew|realize[sd]?)\s+(?:(?:that\s+)?(?:it['’]?s|it\s+is|that['’]?s|this\s+is)\s+)?"
    r"(?:irrational|not\s+real|unfounded|silly|foolish|all\s+in\s+my\s+head|just\s+(?:my\s+)?imagination|"
    r"nothing\s+(?:is|was)\s+there|nobody\s+(?:is|was)\s+there|no\s+one\s+(?:is|was)\s+there)[^,;.!?]*"
    r"|\b(?:logically|rationally|intellectually)\s+i\s+know\b[^,;.!?]*"
    r")",
    re.IGNORECASE,
)

# Pseudo-negation phrases or scope-terminating shifts inside a clause
_PSEUDO_NEGATION_RE = re.compile(
    r"\b(?:not\s+only|not\s+just|no\s+wonder|not\s+sure|not\s+really\s+sure)\b",
    re.IGNORECASE,
)
_SCOPE_TERMINATOR_RE = re.compile(
    r"\b(?:only|except|instead|rather|later|now|suddenly|but|however|although)\b"
    r"|\b(?:at\s+(?:\d|midnight|noon|night|morning|evening)|in\s+the\s+(?:morning|afternoon|evening|forenoon)|every\s+(?:morning|night|evening|day)|when\b|after\b|before\b)"
    r"|\band\s+(?:i\s+\w+|my\s+|there\s+is|it\s+(?:is|feels)|"
    r"she\s+(?:has|is|feels)|he\s+(?:has|is|feels))\b",
    re.IGNORECASE,
)

_MODALITY_NEGATION_PREFIX_RE = re.compile(
    r"\b(?:no|not|never|hardly|barely|without|don['’]?t|doesn['’]?t|didn['’]?t|"
    r"won['’]?t|(?:can['’]?t|cannot)(?:\s+(?:get|feel|seem|become|stay))?|"
    r"does\s+not|did\s+not|do\s+not|will\s+not|fails?\s+to)\s*$",
    re.IGNORECASE,
)

_INTOLERANCE_VERB_RE = re.compile(
    r"^(?:(?:can['’]?t|cannot)\s+)?(?:stand|tolerate|bear|endure|handle|cope\s+with)\b",
    re.IGNORECASE,
)


def find_insight_spans(text: str) -> List[Tuple[int, int, str]]:
    """Detect reality-testing / insight qualifier spans that must not create denials."""
    if not text:
        return []
    spans: List[Tuple[int, int, str]] = []
    for m in _INSIGHT_QUALIFIER_RE.finditer(text):
        seg = m.group(0).strip()
        if not seg:
            continue
        lead_ws = len(m.group(0)) - len(m.group(0).lstrip())
        trail_ws = len(m.group(0)) - len(m.group(0).rstrip())
        s = m.start() + lead_ws
        e = m.end() - trail_ws
        if e > s:
            spans.append((s, e, text[s:e]))
    return spans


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
    insight_spans = find_insight_spans(text)
    negated_ranges: List[Tuple[int, int, str]] = []
    for c_start, c_end, clause in split_clinical_clauses(text):
        for cue in _NEGATION_CUE_RE.finditer(clause):
            abs_start = c_start + cue.start()
            if any(ins_s <= abs_start < ins_e for ins_s, ins_e, _ in insight_spans):
                continue
            snippet_after = clause[cue.start() :]
            if _PSEUDO_NEGATION_RE.match(snippet_after):
                continue
            scope_end = c_end
            term_match = _SCOPE_TERMINATOR_RE.search(clause, pos=cue.end())
            if term_match:
                scope_end = c_start + term_match.start()
            for ins_s, _, _ in insight_spans:
                if abs_start < ins_s < scope_end:
                    scope_end = ins_s
            if scope_end > abs_start:
                negated_ranges.append((abs_start, scope_end, text[abs_start:scope_end]))
    return negated_ranges


_NEGATED_CUE_PREFIX_RE = re.compile(
    r"^(?:"
    r"no\s+(?:sign\s+of\s+)?|not\s+|never\s+|without\s+|denies\s+|denied\s+|deny\s+|"
    r"free\s+of\s+|neither\s+|nor\s+|absence\s+of\s+|lack\s+of\s+|"
    r"(?:don['’]?t|doesn['’]?t|didn['’]?t|haven['’]?t|hasn['’]?t|do\s+not|does\s+not|did\s+not|have\s+not|has\s+not)\s+"
    r"(?:have|had|feel|felt|get|got|experience[sd]?|notice[sd]?)\s+"
    r"|(?:isn['’]?t|aren['’]?t|wasn['’]?t|weren['’]?t)\s+"
    r")(?:any\s+)?",
    re.IGNORECASE,
)


_NON_SYMPTOM_WITHOUT_RE = re.compile(
    r"^(?:finishing|knowing|realizing|thinking|trying|noticing|saying|meaning|hesitating)\b",
    re.IGNORECASE,
)


def _clean_negated_candidate(raw: str) -> str:
    p_clean = re.sub(r"\s+", " ", raw).strip(" .,;:!?").lower()
    p_clean = re.sub(r"^(?:getting|having|feeling)\s+no\s+", "", p_clean).strip()
    if "relief from " in p_clean or "relief with " in p_clean:
        p_clean = re.sub(r"^(?:any\s+)?relief\s+(?:from|with)\s+", "", p_clean).strip()
    return p_clean


def find_negated_phrases(text: str) -> List[str]:
    """Extract lowercase phrase strings directly governed by clinical negation cues."""
    phrases: List[str] = []
    seen = set()
    insight_spans = find_insight_spans(text or "")
    pattern = re.compile(
        r"\b(?:no|not|never|without|denies|denied|free of)\s+([a-zA-Z0-9\s\-']+?)(?:[,.]|$|\bbut\b|\band\b|\bor\b)",
        re.IGNORECASE,
    )
    for m in pattern.finditer(text or ""):
        if any(ins_s <= m.start() < ins_e for ins_s, ins_e, _ in insight_spans):
            continue
        raw_grp = m.group(1).strip()
        if m.group(0).lower().startswith("without ") and _NON_SYMPTOM_WITHOUT_RE.match(raw_grp):
            continue
        phrase = _clean_negated_candidate(raw_grp)
        if phrase and len(phrase) >= 2 and phrase not in seen:
            seen.add(phrase)
            phrases.append(phrase)

    # Also extract cleaned objects from clause-scoped negation spans (e.g. "don't feel any ...")
    for _, _, raw_neg in extract_negated_spans(text or ""):
        low_neg = raw_neg.strip().lower()
        if low_neg.startswith("without ") and _NON_SYMPTOM_WITHOUT_RE.match(low_neg[8:].strip()):
            continue
        cleaned = _NEGATED_CUE_PREFIX_RE.sub("", raw_neg.strip()).strip(" .,;:!?")
        cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
        if not cleaned:
            continue
        for part in re.split(r"\s+\b(?:and|or|nor)\s+(?:no\s+|not\s+)?", cleaned):
            p_clean = _clean_negated_candidate(part)
            if p_clean and len(p_clean) >= 2 and p_clean not in seen:
                seen.add(p_clean)
                phrases.append(p_clean)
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
        return (
            all(clean_low in scope_txt.lower() for _, _, scope_txt in neg_ranges)
            if neg_ranges and any(clean_low in st.lower() for _, _, st in neg_ranges)
            else False
        )

    return all(any(n_s <= m.start() < n_e for n_s, n_e, _ in neg_ranges) for m in matches)


def has_unnegated_pattern_match(text: str, pattern: str) -> bool:
    """Return True if at least one match of pattern inside text is NOT directly negated."""
    insight_spans = find_insight_spans(text)
    for m in re.finditer(pattern, text, re.IGNORECASE):
        if any(ins_s <= m.start() < ins_e for ins_s, ins_e, _ in insight_spans):
            return True
        if _INTOLERANCE_VERB_RE.match(text[m.start() :]):
            return True
        prefix = text[max(0, m.start() - 32) : m.start()]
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
