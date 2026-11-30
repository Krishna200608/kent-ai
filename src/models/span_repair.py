"""Deterministic post-NER clinical span repair (WP2).

Pure functions (zero heavy ML dependencies) that repair fragmented encoder spans
by snapping to word boundaries, extending dangling function-word endings,
expanding bare modifiers to enclosing predicate phrases, and merging overlaps.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple

from src.models.text_rules import (
    _SENTENCE_SPLIT_RE,
    _SCOPE_TERMINATOR_RE,
    split_clinical_clauses,
)

_WORD_RE = re.compile(r"[a-zA-Z0-9]+(?:['’\-][a-zA-Z0-9]+)*")
_LEADING_FILLER_RE = re.compile(r"^(?:my|the|a|an|this|that)\s+", re.IGNORECASE)
_CLAUSE_INTRO_CUT_RE = re.compile(
    r"^(?:if\s+someone\s+tries\s+to\s+[^,.;!?]+?\s+(?:it|this|that)\s+|"
    r"when\s+[^,.;!?]+?\s+(?:i|it)\s+|"
    r"(?:because|since|so)\s+)",
    re.IGNORECASE,
)
# Coordinate conjunction starting a new clause, new verb/prep complement, or new subject
_COORD_BREAK_RE = re.compile(
    r"^(?:and|or)\s+(?:"
    r"(?:i|we|he|she|they|it|you|my|his|her|their|there)\b"
    r"|(?:of|to|in|at|on|for|with|from|by|about)\b"
    r"|(?:check|pace|bite|finish|forget|feel|get|have|make|try|read)\w*\b"
    r")",
    re.IGNORECASE,
)

_DEFAULT_DANGLING_WORDS: Set[str] = {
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

_DEFAULT_BARE_MODIFIERS: Set[str] = {
    "poor",
    "weak",
    "bad",
    "low",
    "blank",
    "easily",
    "angrier",
    "worse",
    "better",
    "less",
    "more",
    "hard",
    "difficult",
    "unable",
}


def _sentence_bounds(text: str) -> List[Tuple[int, int]]:
    """Compute character [start, end) intervals for sentences in text."""
    if not text:
        return []
    bounds: List[Tuple[int, int]] = []
    pos = 0
    for sep in _SENTENCE_SPLIT_RE.finditer(text):
        s_end = sep.start()
        if s_end > pos:
            bounds.append((pos, s_end))
        pos = sep.end()
    if pos < len(text):
        bounds.append((pos, len(text)))
    return bounds or [(0, len(text))]


def _find_enclosing_bounds(
    start: int,
    end: int,
    sentences: List[Tuple[int, int]],
    clauses: List[Tuple[int, int, str]],
) -> Tuple[Tuple[int, int], Tuple[int, int]]:
    """Return (sentence_bound, clause_bound) enclosing [start, end)."""
    sent_b = (0, max(end, start))
    for s_s, s_e in sentences:
        if s_s <= start <= s_e:
            sent_b = (s_s, max(s_s, s_e))
            break

    clause_b = sent_b
    for c_s, c_e, _ in clauses:
        if c_s <= start <= c_e:
            # Clamp clause inside enclosing sentence
            clause_b = (max(sent_b[0], c_s), min(sent_b[1], c_e))
            break

    return sent_b, clause_b


def _snap_word_boundaries(text: str, start: int, end: int) -> Tuple[int, int]:
    """Snap [start, end) strictly to word boundaries without crossing whitespace."""
    n = len(text)
    s = max(0, min(int(start), n))
    e = max(s, min(int(end), n))
    while s < e and text[s].isspace():
        s += 1
    while e > s and text[e - 1].isspace():
        e -= 1
    if s >= e:
        return s, e
    while s > 0 and text[s - 1].isalnum() and text[s].isalnum():
        s -= 1
    while e < n and text[e].isalnum() and text[e - 1].isalnum():
        e += 1
    # Trim leading/trailing non-word punctuation except closing paren inside word
    while s < e and not (text[s].isalnum() or text[s] in "'\""):
        s += 1
    while e > s and text[e - 1] in '.,;:!?"':
        e -= 1
    return s, e


def _tokenize_slice(text: str, s_start: int, s_end: int) -> List[Tuple[str, int, int]]:
    """Return [(token_str, abs_start, abs_end), ...] inside text[s_start:s_end]."""
    return [
        (m.group(0), s_start + m.start(), s_start + m.end())
        for m in _WORD_RE.finditer(text[s_start:s_end])
    ]


def _extend_dangling_span(
    text: str,
    start: int,
    end: int,
    clause_end: int,
    dangling_words: Set[str],
    max_extend_tokens: int,
) -> Tuple[int, int]:
    """Extend a span ending in a function word through the following noun/VP argument."""
    curr_tokens = _tokenize_slice(text, start, end)
    if not curr_tokens or curr_tokens[-1][0].lower() not in dangling_words:
        return start, end

    tail_tokens = _tokenize_slice(text, end, clause_end)
    if not tail_tokens:
        return start, end

    stop_abs: Optional[int] = None
    # Scan for intra-clause scope terminator or coordinate clause break after current span
    tail_slice = text[end:clause_end]
    term_m = _SCOPE_TERMINATOR_RE.search(tail_slice)
    if term_m:
        stop_abs = end + term_m.start()

    limit = max(1, int(max_extend_tokens))
    extended_end = end
    added = 0
    for tok_idx, (tok, t_start, t_end) in enumerate(tail_tokens):
        if stop_abs is not None and t_start >= stop_abs:
            break
        if added >= limit:
            # Allow completing a dangling noun head (+1 token) if stopped right on a function word
            if (
                tail_tokens[tok_idx - 1][0].lower() in dangling_words
                and added < limit + 1
            ):
                pass
            else:
                break
        if added >= 1 and tok.lower() in {"and", "or"}:
            # Check remaining text from this 'and'/'or' token onward
            if _COORD_BREAK_RE.match(text[t_start:clause_end]):
                break
        extended_end = t_end
        added += 1

    # Trim any trailing function words left over by truncation (up to min preserved tokens)
    final_tokens = _tokenize_slice(text, start, extended_end)
    while (
        len(final_tokens) > len(curr_tokens)
        and final_tokens[-1][0].lower() in dangling_words
    ):
        final_tokens.pop()
        extended_end = final_tokens[-1][2] if final_tokens else extended_end

    return start, extended_end


def _expand_bare_modifier(
    text: str,
    start: int,
    end: int,
    label: str,
    clause_start: int,
    clause_end: int,
    bare_modifiers: Set[str],
    max_clause_tokens: int,
) -> Tuple[int, int]:
    """Expand short <=2-token MENT/CONC bare modifiers to their enclosing predicate phrase."""
    if label.upper() not in {"MENT", "CONC"}:
        return start, end

    span_tokens = _tokenize_slice(text, start, end)
    if not span_tokens or len(span_tokens) > 2:
        return start, end

    if not any(tok.lower() in bare_modifiers for tok, _, _ in span_tokens):
        return start, end

    clause_tokens = _tokenize_slice(text, clause_start, clause_end)
    if not clause_tokens or len(clause_tokens) > max_clause_tokens:
        return start, end

    new_start = clause_start
    new_end = clause_end
    clause_str = text[new_start:new_end]

    intro_m = _CLAUSE_INTRO_CUT_RE.match(clause_str)
    if intro_m and (new_start + intro_m.end()) <= start:
        new_start += intro_m.end()
        clause_str = text[new_start:new_end]

    filler_m = _LEADING_FILLER_RE.match(clause_str)
    if filler_m and (new_start + filler_m.end()) <= start:
        new_start += filler_m.end()

    # Keep within snapped boundaries
    new_start, new_end = _snap_word_boundaries(text, new_start, new_end)
    if new_start <= start and new_end >= end and (new_end - new_start) > (end - start):
        return new_start, new_end
    return start, end


def _merge_same_label_overlaps(
    text: str,
    spans: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Merge overlapping same-label spans while preserving offsets and raw_text provenance."""
    if not spans:
        return []
    ordered = sorted(spans, key=lambda e: (e["start"], e["end"]))
    merged: List[Dict[str, Any]] = []
    for ent in ordered:
        if not merged or merged[-1]["label"] != ent["label"]:
            merged.append(ent)
            continue
        prev = merged[-1]
        if ent["start"] <= prev["end"]:
            new_start = min(prev["start"], ent["start"])
            new_end = max(prev["end"], ent["end"])
            raw_prev = prev.get("raw_text") or prev["text"]
            prev["start"] = new_start
            prev["end"] = new_end
            prev["text"] = text[new_start:new_end]
            prev["raw_text"] = raw_prev
            prev["repaired"] = bool(
                prev.get("repaired") or ent.get("repaired") or prev["text"] != raw_prev
            )
            prev["confidence"] = round(
                max(
                    float(prev.get("confidence", 0.0)),
                    float(ent.get("confidence", 0.0)),
                ),
                4,
            )
            if ent.get("labels"):
                existing_lbls = list(prev.get("labels") or [prev["label"]])
                for lb in ent["labels"]:
                    if lb not in existing_lbls:
                        existing_lbls.append(lb)
                prev["labels"] = existing_lbls
        else:
            merged.append(ent)
    return merged


def repair_spans(
    text: str,
    entities: List[Dict[str, Any]],
    cfg: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Repair noisy clinical NER spans deterministically and idempotently.

    Order of operations:
        (a) Snap character offsets cleanly to word boundaries.
        (b) Extend spans ending in dangling function words up to clause/scope break.
        (c) Expand <=2-token MENT/CONC bare modifiers inside short clauses (<=14 tokens).
        (d) Enforce sentence boundaries (never cross '. ', '!', or '?').
        (e) Merge overlapping same-label spans.
        (f) Preserve ``raw_text`` and mark ``repaired: True`` on modified spans.

    Args:
        text: Source patient narrative text.
        entities: Raw entity dicts with ``text``, ``label``, ``start``, ``end``.
        cfg: Optional ``inference.span_repair`` config dictionary.

    Returns:
        Sorted list of repaired entity dictionaries with exact ``text[start:end] == span["text"]``.
    """
    if not text or not entities:
        return list(entities or [])

    repair_cfg = dict(cfg or {})
    if not repair_cfg.get("enabled", True):
        return [dict(e) for e in entities]

    max_extend_tokens = int(repair_cfg.get("max_extend_tokens", 8))
    max_clause_tokens = int(repair_cfg.get("bare_modifier_max_clause_tokens", 14))
    dangling_words = {
        str(w).strip().lower()
        for w in repair_cfg.get("dangling_end_words", _DEFAULT_DANGLING_WORDS)
        if str(w).strip()
    }
    bare_modifiers = {
        str(w).strip().lower()
        for w in repair_cfg.get("bare_modifier_words", _DEFAULT_BARE_MODIFIERS)
        if str(w).strip()
    }

    sentences = _sentence_bounds(text)
    clauses = split_clinical_clauses(text)

    repaired_list: List[Dict[str, Any]] = []
    for ent in entities:
        item = dict(ent)
        raw_start = item.get("start")
        raw_end = item.get("end")
        if raw_start is None or raw_end is None:
            # Recover offset from text substring match if absent
            raw_txt = str(item.get("text", "")).strip()
            if not raw_txt:
                continue
            found_idx = text.lower().find(raw_txt.lower())
            if found_idx == -1:
                repaired_list.append(item)
                continue
            raw_start = found_idx
            raw_end = found_idx + len(raw_txt)

        orig_start = int(raw_start)
        orig_end = int(raw_end)
        orig_text = str(
            item.get("raw_text") or item.get("text") or text[orig_start:orig_end]
        )

        # (a) Word boundary snap
        s, e = _snap_word_boundaries(text, orig_start, orig_end)
        if s >= e:
            continue

        # (d) Sentence & clause envelope
        sent_b, clause_b = _find_enclosing_bounds(s, e, sentences, clauses)
        label = str(item.get("label", "MENT")).upper()

        # (b) Extend dangling function-word endings within clause & sentence
        s, e = _extend_dangling_span(
            text,
            s,
            e,
            clause_end=min(sent_b[1], clause_b[1]),
            dangling_words=dangling_words,
            max_extend_tokens=max_extend_tokens,
        )

        # (c) Expand bare <=2-token MENT/CONC modifiers inside short clauses
        s, e = _expand_bare_modifier(
            text,
            s,
            e,
            label=label,
            clause_start=max(sent_b[0], clause_b[0]),
            clause_end=min(sent_b[1], clause_b[1]),
            bare_modifiers=bare_modifiers,
            max_clause_tokens=max_clause_tokens,
        )

        # Final sentence-bound and snap safety clamp
        s = max(sent_b[0], s)
        e = min(sent_b[1], e)
        s, e = _snap_word_boundaries(text, s, e)
        if s >= e:
            continue

        repaired_text = text[s:e]
        was_repaired = bool(item.get("repaired")) or (
            s != orig_start or e != orig_end or repaired_text != orig_text
        )
        item["start"] = s
        item["end"] = e
        item["text"] = repaired_text
        if was_repaired:
            item["raw_text"] = item.get("raw_text") or orig_text
            item["repaired"] = True
        repaired_list.append(item)

    # (e) Merge overlapping same-label spans
    return _merge_same_label_overlaps(text, repaired_list)


def filter_entities_by_confidence(
    entities: List[Dict[str, Any]],
    min_confidence: float = 0.38,
    multi_vote_bypass: int = 2,
) -> List[Dict[str, Any]]:
    """Filter low-confidence single-vote spans unless multi-encoder agreement is present."""
    if not entities:
        return []
    kept: List[Dict[str, Any]] = []
    for ent in entities:
        votes = int(ent.get("votes", 1) or 1)
        raw_conf = ent.get("confidence")
        if votes >= multi_vote_bypass:
            kept.append(ent)
            continue
        if raw_conf is None or float(raw_conf) >= float(min_confidence):
            kept.append(ent)
    return kept
