"""Clinical symptom phrase normalization for dense Kent Repertory search (WP8)."""

from __future__ import annotations

from functools import lru_cache
import re
from typing import Any, Dict, List, Optional, Set

from src.config import load_config


@lru_cache(maxsize=1)
def load_rubric_phrase_map() -> Dict[str, Any]:
    """Load rubric normalization rules from configs/rubric_phrase_map.yaml (cached)."""
    try:
        return load_config("rubric_phrase_map.yaml")
    except FileNotFoundError:
        return {}


def _clean_tokens(text: str) -> List[str]:
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def is_valid_query_span(
    span: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    """Return False for trailing function-word fragments or noise spans unsuitable for search."""
    cleaned = " ".join((span or "").strip().split())
    if not cleaned:
        return False

    rules = cfg if cfg is not None else load_rubric_phrase_map()
    func_words: Set[str] = {
        str(w).lower() for w in rules.get("function_words", [])
    } or {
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
    skip_single: Set[str] = {
        str(w).lower() for w in rules.get("skip_single_tokens", [])
    } or {
        "poor",
        "weak",
        "bad",
        "low",
        "blank",
        "easily",
        "angrier",
        "worse",
        "better",
    }

    toks = _clean_tokens(cleaned)
    if not toks:
        return False
    if toks[-1] in func_words:
        return False

    content_toks = [t for t in toks if t not in func_words]
    if not content_toks:
        return False
    if (
        len(toks) > 1
        and len(content_toks) < 2
        and cleaned.lower() not in (rules.get("phrase_map", {}) or {})
    ):
        # Allow two-word phrases containing one clinical noun + preposition only if mapped
        # Exception: clean single clinical concepts preceded by 'very'/'intense' etc. still pass as >=2 words if not filler
        if all(t in func_words or t in skip_single for t in toks):
            return False
        if len(content_toks) < 1:
            return False
    if len(toks) == 1 and (toks[0] in func_words or toks[0] in skip_single):
        return False
    return True


def normalize_query_phrase(
    phrase: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> str:
    """Map colloquial patient wording to clean Kentian repertory search phrasing.

    Strips first-person filler prefixes and auxiliary verbs, checks curated
    phrase_map mappings, applies lightweight lemmatisation, and passes unknown
    phrases through cleanly without empty output.
    """
    raw = " ".join((phrase or "").strip().split())
    if not raw:
        return ""

    rules = cfg if cfg is not None else load_rubric_phrase_map()
    phrase_map: Dict[str, str] = {
        str(k).strip().lower(): str(v).strip()
        for k, v in (rules.get("phrase_map", {}) or {}).items()
    }
    low = raw.lower()
    if low in phrase_map:
        return phrase_map[low]

    stripped = low
    for pref in sorted((rules.get("filler_prefixes", []) or []), key=len, reverse=True):
        p_low = str(pref).strip().lower()
        if stripped.startswith(p_low + " "):
            stripped = stripped[len(p_low) + 1 :].strip()
            break

    if stripped in phrase_map:
        return phrase_map[stripped]

    aux_words = {str(w).lower() for w in (rules.get("aux_verbs", []) or [])}
    lemmas = {
        str(k).lower(): str(v).lower()
        for k, v in (rules.get("lemmas", {}) or {}).items()
    }
    func_words = {str(w).lower() for w in (rules.get("function_words", []) or [])}

    toks = _clean_tokens(stripped)
    out_toks: List[str] = []
    for tok in toks:
        if tok in aux_words:
            continue
        out_toks.append(lemmas.get(tok, tok))

    while out_toks and out_toks[-1] in func_words:
        out_toks.pop()

    normalized = " ".join(out_toks).strip()
    if not normalized:
        return raw
    return phrase_map.get(normalized, normalized)
