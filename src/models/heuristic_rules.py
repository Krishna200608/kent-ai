"""Tier-1 YAML vocabulary, idiom exclusion, and clause-isolated heuristic slot rules."""

from __future__ import annotations

from functools import lru_cache
import logging
import re
from typing import Any, Dict, List, Optional

from src.config import get_extraction_vocabulary
from src.models.modality_rules import extract_modality_and_temporal_spans
from src.models.text_rules import (
    has_unnegated_pattern_match,
    is_span_negated,
    split_clinical_clauses,
)

logger = logging.getLogger("heuristic_rules")


@lru_cache(maxsize=1)
def load_vocab() -> Dict[str, Any]:
    """Load extraction vocabulary from YAML (cached for the process lifetime)."""
    try:
        data = get_extraction_vocabulary()
        return data.get("dimensions", {})
    except FileNotFoundError:
        logger.warning(
            "extraction_vocabulary.yaml not found. Heuristic extractor will produce no results. "
            "ClinicalBERT and LLaMA tiers remain active."
        )
        return {}


_load_vocab = load_vocab


@lru_cache(maxsize=1)
def load_llm_extraction_config() -> Dict[str, Any]:
    """Load LLM slot extraction config from YAML (cached)."""
    try:
        data = get_extraction_vocabulary()
        return data.get("llm_extraction", {})
    except FileNotFoundError:
        return {}


_load_llm_extraction_config = load_llm_extraction_config


@lru_cache(maxsize=1)
def load_generate_button_config() -> Dict[str, Any]:
    """Load generate button unlock config from YAML (cached)."""
    try:
        data = get_extraction_vocabulary()
        return data.get("generate_button", {})
    except FileNotFoundError:
        return {}


_load_generate_button_config = load_generate_button_config


@lru_cache(maxsize=1)
def load_tier2_ner_config() -> Dict[str, Any]:
    """Load Tier 2 transformer NER settings from YAML (cached)."""
    try:
        data = get_extraction_vocabulary()
        return data.get("tier2_ner", {})
    except FileNotFoundError:
        return {}


@lru_cache(maxsize=1)
def load_idiom_exclusions() -> Dict[str, Any]:
    """Load per-dimension idiom exclusion phrases/regexes from YAML (cached)."""
    try:
        data = get_extraction_vocabulary()
        return data.get("idiom_exclusions", {}) or {}
    except FileNotFoundError:
        return {}


@lru_cache(maxsize=1)
def load_dimension_patterns() -> Dict[str, List[str]]:
    """Load per-dimension multi-word phrase patterns from YAML (cached)."""
    try:
        data = get_extraction_vocabulary()
        return data.get("patterns", {}) or {}
    except FileNotFoundError:
        return {}


@lru_cache(maxsize=1)
def load_lexicons() -> Dict[str, List[str]]:
    """Load general clinical lexicons (cognitive verbs, physical context cues, ambiguous nouns)."""
    try:
        data = get_extraction_vocabulary()
        return data.get("lexicons", {}) or {}
    except FileNotFoundError:
        return {}


def get_min_dimensions_to_unlock() -> int:
    """Return the minimum Kent dimensions required to unlock 'Generate Repertorization'."""
    return int(load_generate_button_config().get("min_dimensions_to_unlock", 1))


def _append_unique(slot_map: Dict[str, List[str]], key: str, value: str) -> None:
    v_clean = value.strip().lower()
    if v_clean and v_clean not in slot_map.setdefault(key, []):
        slot_map[key].append(v_clean)


def _excluded_intervals_for_dim(text: str, dim_key: str) -> List[tuple[int, int]]:
    """Collect character [start, end) ranges covered by idiom exclusions for a dimension."""
    ex_cfg = load_idiom_exclusions().get(dim_key, {}) or {}
    intervals: List[tuple[int, int]] = []
    for phrase in ex_cfg.get("phrases", []) or []:
        p = str(phrase).strip()
        if not p:
            continue
        for m in re.finditer(r"\b" + re.escape(p) + r"\b", text, re.IGNORECASE):
            intervals.append((m.start(), m.end()))
    for pat in ex_cfg.get("patterns", []) or []:
        pat_str = str(pat).strip()
        if not pat_str:
            continue
        for m in re.finditer(pat_str, text, re.IGNORECASE):
            intervals.append((m.start(), m.end()))
    return intervals


def _is_in_excluded_interval(start: int, end: int, intervals: List[tuple[int, int]]) -> bool:
    return any(ex_s <= start and end <= ex_e for ex_s, ex_e in intervals)


_EXTERNAL_NOUN_MODIFIED_RE = re.compile(
    r"\b(?:showers?|bath|tea|broth|drink|drinks|water|room|air|breeze|elevator|soup|counter|lights?|doors?|food)\b",
    re.IGNORECASE,
)


def _is_ambiguous_loc_without_physical_context(
    text: str,
    start: int,
    term: str,
    clauses: List[tuple[int, int, str]],
    lexicons: Dict[str, List[str]],
) -> bool:
    """Reject ambiguous body nouns (head/back/heart/hand/eye) in cognitive clauses lacking physical cues."""
    ambiguous = {str(w).strip().lower() for w in lexicons.get("ambiguous_location_nouns", [])}
    if term.strip().lower() not in ambiguous:
        return False
    clause_str = text
    for cs, ce, c_txt in clauses:
        if cs <= start <= ce:
            clause_str = c_txt
            break
    c_low = clause_str.lower()
    cog_verbs = [str(w).strip().lower() for w in lexicons.get("cognitive_verbs", []) if str(w).strip()]
    phys_cues = [str(w).strip().lower() for w in lexicons.get("physical_context_cues", []) if str(w).strip()]
    has_cog = any(re.search(r"\b" + re.escape(cv) + r"\b", c_low) for cv in cog_verbs)
    has_phys = any(re.search(r"\b" + re.escape(pc) + r"\b", c_low) for pc in phys_cues)
    return has_cog and not has_phys


def _is_external_non_bodily_sensation(text: str, start: int, end: int, term: str) -> bool:
    """Skip temperature/texture adjectives like 'hot'/'heavy'/'raw' when modifying non-body nouns."""
    if term.strip().lower() not in {"hot", "heavy", "raw", "cold", "weak"}:
        return False
    tail_window = text[end : end + 28]
    if _EXTERNAL_NOUN_MODIFIED_RE.search(tail_window):
        return True
    head = text[max(0, start - 22) : start].lower()
    if re.search(r"\b(?:counter|wall|floor|table)\s+$", head):
        return True
    return False


def extract_slots_heuristic(
    text: str,
    current_state: Optional[Any] = None,
) -> Dict[str, List[str]]:
    """Tier 1 — Clause-, idiom-, and negation-aware YAML vocabulary + pattern extractor."""
    found: Dict[str, List[str]] = {}
    t_low = text.lower().strip()
    if not t_low:
        return found

    vocab = load_vocab()
    dim_patterns = load_dimension_patterns()
    lexicons = load_lexicons()
    clauses = split_clinical_clauses(text)

    # --- 1. Keyword + phrase-pattern matching with idiom, physical-context, and negation guards ---
    simple_dims = [
        ("location", "location"),
        ("sensation", "sensation"),
        ("concomitant", "concomitant"),
        ("temporal", "temporal"),
        ("mental", "mental"),
    ]
    for yaml_key, slot_key in simple_dims:
        excluded_ranges = _excluded_intervals_for_dim(text, yaml_key)
        for pat_str in dim_patterns.get(yaml_key, []) or []:
            for m in re.finditer(str(pat_str), text, re.IGNORECASE):
                if _is_in_excluded_interval(m.start(), m.end(), excluded_ranges):
                    continue
                phrase = m.group(0).strip()
                if yaml_key == "mental":
                    phrase = re.sub(
                        r"\s+(?:in|inside)\s+(?:my|his|her|their)\s+(?:head|mind)$",
                        "",
                        phrase,
                        flags=re.IGNORECASE,
                    ).strip()
                if phrase and not is_span_negated(text, phrase, span_start=m.start(), span_end=m.end()):
                    _append_unique(found, slot_key, phrase)

        for term in vocab.get(yaml_key, []):
            for m in re.finditer(r"\b" + re.escape(term) + r"\b", text, re.IGNORECASE):
                if _is_in_excluded_interval(m.start(), m.end(), excluded_ranges):
                    continue
                if yaml_key == "location" and _is_ambiguous_loc_without_physical_context(
                    text, m.start(), term, clauses, lexicons
                ):
                    continue
                if yaml_key == "sensation" and _is_external_non_bodily_sensation(text, m.start(), m.end(), term):
                    continue
                if not is_span_negated(text, term, span_start=m.start(), span_end=m.end()):
                    _append_unique(found, slot_key, term)
                    break

    # Also apply phrase patterns for modality dimensions (e.g. 'worse when alone', 'better with ...')
    for yaml_key, slot_key in [
        ("modality_agg", "modality_agg"),
        ("modality_amel", "modality_amel"),
    ]:
        excluded_ranges = _excluded_intervals_for_dim(text, yaml_key)
        for pat_str in dim_patterns.get(yaml_key, []) or []:
            for m in re.finditer(str(pat_str), text, re.IGNORECASE):
                if _is_in_excluded_interval(m.start(), m.end(), excluded_ranges):
                    continue
                phrase = m.group(0).strip()
                if phrase and not is_span_negated(text, phrase, span_start=m.start(), span_end=m.end()):
                    if yaml_key == "modality_amel" and not has_unnegated_pattern_match(
                        text[max(0, m.start() - 28) : m.end()],
                        r"\b(?:better|relie\w*|sooth\w*|eas(?:e[sd]?|ing|ier)|lighter|gentler|calm\w*|relax\w*|loosen\w*|settl\w*|help\w*|at\s+ease)\b",
                    ):
                        continue
                    _append_unique(found, slot_key, phrase)

    # Also integrate natural-speech modality rules (e.g. 'can't tolerate strangers', 'console me it makes me angrier')
    for m_ent in extract_modality_and_temporal_spans(text):
        for lbl in m_ent.get("labels") or [m_ent.get("label", "")]:
            slot_k = {
                "MOD_AGG": "modality_agg",
                "MOD_AMEL": "modality_amel",
                "TEMP": "temporal",
            }.get(str(lbl).upper())
            if slot_k:
                _append_unique(found, slot_k, m_ent["text"])

    # --- 2 & 3. Clause-isolated Modality (Aggravation vs Amelioration) ---
    agg_trigger_patterns = vocab.get(
        "aggravation_trigger_patterns",
        [
            r"\bworse\b",
            r"\baggravat\w*",
            r"\btrigger\w*",
            r"\bamplif\w*",
            r"\bintensif\w*",
            r"\bworsen\w*",
            r"makes?\s+it\s+worse",
        ],
    )
    amel_trigger_patterns = vocab.get(
        "amelioration_trigger_patterns",
        [
            r"\bbetter\b",
            r"\brelie\w*",
            r"\bsooth\w*",
            r"\beas(?:e[sd]?|ing|ier)\b",
            r"\bimprov\w*",
            r"\bhelp\w*",
            r"\bcalm\w*",
            r"\bcomfort\w*",
            r"makes?\s+it\s+better",
            r"brings?\s+relief",
        ],
    )
    state_val = getattr(current_state, "value", current_state)
    is_in_modality_state = str(state_val).lower() == "modality"

    for c_start, c_end, clause in split_clinical_clauses(text):
        c_low = clause.lower()
        clause_is_agg = any(has_unnegated_pattern_match(c_low, p) for p in agg_trigger_patterns)
        clause_is_amel = any(has_unnegated_pattern_match(c_low, p) for p in amel_trigger_patterns)

        if (clause_is_agg or is_in_modality_state) and not clause_is_amel:
            for agg_term in vocab.get("modality_agg", []):
                for m in re.finditer(r"\b" + re.escape(agg_term) + r"\b", clause, re.IGNORECASE):
                    if not is_span_negated(
                        text,
                        agg_term,
                        span_start=c_start + m.start(),
                        span_end=c_start + m.end(),
                    ):
                        _append_unique(found, "modality_agg", agg_term)
                        break

        if clause_is_agg:
            m_x_worse = re.search(
                r"\b([a-zA-Z][a-zA-Z\s]{2,48}?)\s+(?:makes?\s+it\s+worse|aggravates?|triggers?|worsens?|amplifies?)",
                c_low,
            )
            if m_x_worse:
                phrase = re.sub(
                    r"^(?:that|this|it|which|and|but|also|though|although|while)\s+",
                    "",
                    m_x_worse.group(1).strip(),
                )
                abs_s = c_start + m_x_worse.start(1)
                abs_e = c_start + m_x_worse.end(1)
                if phrase and not is_span_negated(text, phrase, span_start=abs_s, span_end=abs_e):
                    _append_unique(found, "modality_agg", phrase)

        if clause_is_amel:
            for amel_term in vocab.get("modality_amel", []):
                for m in re.finditer(r"\b" + re.escape(amel_term) + r"\b", clause, re.IGNORECASE):
                    if not is_span_negated(
                        text,
                        amel_term,
                        span_start=c_start + m.start(),
                        span_end=c_start + m.end(),
                    ):
                        _append_unique(found, "modality_amel", amel_term)
                        break

            m_x_better = re.search(
                r"\b([a-zA-Z][a-zA-Z\s]{2,48}?)\s+(?:makes?\s+it\s+better|soothes?|relieves?|helps?|eases?|relaxes?|loosens?(?:\s+me)?|settles?(?:\s+me)?|calms?(?:\s+(?:me|it|my\s+\w+)))",
                c_low,
            )
            if m_x_better:
                phrase = re.sub(
                    r"^(?:that|this|it|which|and|but|also|though|although|while)\s+",
                    "",
                    m_x_better.group(1).strip(),
                )
                abs_s = c_start + m_x_better.start(1)
                abs_e = c_start + m_x_better.end(1)
                if (
                    phrase
                    and phrase not in {"nothing", "none", "nobody", "little", "it"}
                    and not is_span_negated(text, phrase, span_start=abs_s, span_end=abs_e)
                ):
                    _append_unique(found, "modality_amel", phrase)

    return found
