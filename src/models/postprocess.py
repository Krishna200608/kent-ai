"""Unified extraction post-processing pipeline (WP11, V12).

Consolidates span repair, confidence gating, modality/temporal rule merging,
mind-only concomitant arbitration, clause-scoped negation filtering, and
slot sanitization/subsumption behind one shared `postprocess_extraction`
entrypoint used by both the narrative pipeline and the chat slot extractor.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from src.config import get_inference_config
from src.models.boundary_rules import (
    _content_token_set,
    _extend_bare_trigger_forward,
    _normalize_span_boundaries,
    _realign_mismatched_offsets,
    _recover_text_offsets,
    _strip_edge_boundaries,
    deduplicate_clause_and_anatomy_spans,
    enforce_boundary_invariant,
)
from src.models.modality_rules import extract_modality_and_temporal_spans
from src.models.span_repair import filter_entities_by_confidence, repair_spans
from src.models.span_rules import (
    apply_mind_only_concomitant_rule,
    merge_modality_and_model_spans,
    union_model_and_rule_spans,
)
from src.models.text_rules import (
    find_negated_phrases,
    is_span_negated,
)

CANONICAL_DIM_KEYS: Tuple[str, ...] = (
    "location",
    "sensation",
    "modality_agg",
    "modality_amel",
    "concomitant",
    "temporal",
    "mental",
)

LABEL_TO_DIM_KEY: Dict[str, str] = {
    "LOC": "location",
    "SEN": "sensation",
    "MOD_AGG": "modality_agg",
    "MOD_AMEL": "modality_amel",
    "CONC": "concomitant",
    "TEMP": "temporal",
    "MENT": "mental",
}

DIM_KEY_TO_LABEL: Dict[str, str] = {v: k for k, v in LABEL_TO_DIM_KEY.items()}

_STOPWORDS: Set[str] = {
    "worse than",
    "worse than that",
    "than that",
    "actually",
    "it's",
    "it is",
    "yes",
    "no",
    "yeah",
    "yep",
    "not really",
    "that's it",
    "nothing else",
    "i feel",
    "i have",
    "patient has",
    "doctor",
    "please",
    "help",
    "thank you",
    "everything",
    "covers it",
    "all of it",
    "that is all",
    "it",
    "that",
    "this",
    "more",
    "much",
    "very",
    "severe",
    "increasing",
    "escalating",
    "terrible",
    "bad",
}

_SENSATION_INDICATORS: Set[str] = {
    "sharp",
    "stab",
    "stabbing",
    "stabs",
    "electric",
    "throbbing",
    "pounding",
    "burning",
    "splitting",
    "pulsating",
    "pulsing",
    "stitching",
    "heavy",
    "tight",
}

_AMEL_MISLABELED_RE = re.compile(
    r"\b(?:better\s+(?:with|from|by|when|after)|reliev\w*\s+by|sooth\w*\s+by|ameliorat\w*)\b",
    re.IGNORECASE,
)


def sanitize_dimension_slots(
    slots: Dict[str, List[str]],
    *,
    preserve_case: bool = False,
) -> Dict[str, List[str]]:
    """Clean, deduplicate, and resolve cross-dimension conflicts in extracted symptom slots.

    Args:
        slots: Mapping of canonical dimension keys to lists of raw symptom phrases.
        preserve_case: If True, retains original casing of surviving items while performing
            all comparisons case-insensitively. If False (default for chat), lowercases items.

    Returns:
        Normalized dictionary across all 7 canonical dimension keys.
    """
    if not slots:
        return {k: [] for k in CANONICAL_DIM_KEYS}

    cleaned: Dict[str, List[str]] = {}
    for k in CANONICAL_DIM_KEYS:
        vals: List[str] = []
        for item in slots.get(k, []):
            raw_str = str(item).strip()
            if not raw_str:
                continue
            vals.append(raw_str if preserve_case else raw_str.lower())
        cleaned[k] = vals

    # 1. Conversational stopword removal
    for k in cleaned:
        cleaned[k] = [v for v in cleaned[k] if v.lower() not in _STOPWORDS and len(v) >= 2]

    # 2. Sensation vs Aggravation & Amelioration vs Aggravation resolution
    existing_sen_low = {s.lower() for s in cleaned["sensation"]}
    existing_amel_low = {s.lower() for s in cleaned["modality_amel"]}
    filtered_agg: List[str] = []
    for term in cleaned["modality_agg"]:
        t_low = term.lower()
        # Only re-route pure sensation descriptors that lack explicit aggravation cues
        has_agg_cue = bool(
            re.search(
                r"\b(?:worse|aggravat\w*|trigger\w*|can't\s+(?:stand|tolerate|bear)|makes?\s+(?:it|me))\b",
                t_low,
            )
        )
        is_sensation = not has_agg_cue and any(
            re.search(r"\b" + re.escape(si) + r"\b", t_low) for si in _SENSATION_INDICATORS
        )
        if is_sensation:
            if t_low not in existing_sen_low:
                cleaned["sensation"].append(term)
                existing_sen_low.add(t_low)
        elif _AMEL_MISLABELED_RE.search(t_low) and "worse" not in t_low:
            if t_low not in existing_amel_low:
                cleaned["modality_amel"].append(term)
                existing_amel_low.add(t_low)
        else:
            filtered_agg.append(term)
    cleaned["modality_agg"] = filtered_agg

    # 3. 'worse alone' vs bare 'alone' resolution
    agg_lows = [a.lower() for a in cleaned["modality_agg"]]
    has_worse_alone = any("worse alone" in a or "alone" in a for a in agg_lows)
    if has_worse_alone:
        if any("worse alone" == a for a in agg_lows):
            cleaned["modality_agg"] = [a for a in cleaned["modality_agg"] if a.lower() != "alone"]
        cleaned["mental"] = [m for m in cleaned["mental"] if m.lower() != "alone"]

    # 4. Token-subset subsumption within each dimension (preserves original relative order after rich selection)
    for k in cleaned:
        seen_low: Set[str] = set()
        unique_vals: List[str] = []
        for val in cleaned[k]:
            v_low = val.lower()
            if v_low not in seen_low:
                seen_low.add(v_low)
                unique_vals.append(val)
        if len(unique_vals) <= 1:
            cleaned[k] = unique_vals
            continue

        sorted_by_richness = sorted(
            unique_vals,
            key=lambda s: (len(_content_token_set(s)), len(s)),
            reverse=True,
        )
        pruned: List[str] = []
        pruned_tokens: List[Set[str]] = []
        for item in sorted_by_richness:
            item_toks = _content_token_set(item)
            if any(item_toks and item_toks.issubset(k_toks) for k_toks in pruned_tokens):
                continue
            pruned.append(item)
            pruned_tokens.append(item_toks)
        cleaned[k] = pruned

    return cleaned


def filter_negated_entities(
    text: str,
    entities: List[Dict[str, Any]],
    *,
    check_global_phrases: bool = False,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Partition entities into non-negated active spans and unique negated text strings."""
    raw_negated_phrases = find_negated_phrases(text) if (check_global_phrases and text) else []
    negated_phrases = set(raw_negated_phrases)
    active: List[Dict[str, Any]] = []
    negated: List[str] = []
    neg_seen: Set[str] = set()

    for ent in entities:
        ent_text = str(ent.get("text", "") or "").strip()
        if not ent_text:
            continue
        is_neg = is_span_negated(
            text,
            ent_text,
            span_start=ent.get("start"),
            span_end=ent.get("end"),
        )
        if not is_neg and check_global_phrases and ent.get("start") is None and negated_phrases:
            low = ent_text.lower()
            is_neg = any(neg in low or low in neg for neg in negated_phrases)

        if is_neg:
            low_key = ent_text.lower()
            if low_key not in neg_seen:
                neg_seen.add(low_key)
                negated.append(ent_text)
        else:
            active.append(ent)

    if check_global_phrases and raw_negated_phrases:
        for neg_phrase in raw_negated_phrases:
            low_key = str(neg_phrase).strip().lower()
            if not low_key:
                continue
            if any(low_key == k or low_key in k or k in low_key for k in neg_seen):
                continue
            neg_seen.add(low_key)
            negated.append(str(neg_phrase).strip())

    return active, negated


def entities_to_dimension_slots(
    entities: List[Dict[str, Any]],
    *,
    preserve_case: bool = True,
    sanitize: bool = True,
) -> Dict[str, List[str]]:
    """Map entity span dicts (including multi-label spans) into canonical 7-dim slot lists."""
    dims: Dict[str, List[str]] = {k: [] for k in CANONICAL_DIM_KEYS}
    seen_per_dim: Dict[str, Set[str]] = {k: set() for k in CANONICAL_DIM_KEYS}

    for ent in entities:
        raw_text = str(ent.get("text", "") or "").strip()
        if not raw_text:
            continue
        out_text = raw_text if preserve_case else raw_text.lower()
        low_text = raw_text.lower()
        raw_labels = ent.get("labels") or [ent.get("label", "")]
        labels = [str(lb).strip().upper() for lb in raw_labels if str(lb).strip()]
        for label in labels:
            dim_key = LABEL_TO_DIM_KEY.get(label)
            if dim_key and low_text not in seen_per_dim[dim_key]:
                seen_per_dim[dim_key].add(low_text)
                dims[dim_key].append(out_text)

    if sanitize:
        return sanitize_dimension_slots(dims, preserve_case=preserve_case)
    return dims


def slots_to_entities(
    text: str,
    slots: Dict[str, List[str]],
    *,
    origin: str = "rule",
    default_confidence: float = 0.85,
) -> List[Dict[str, Any]]:
    """Convert dimension slot dict into candidate entity dicts with verified text offsets."""
    text_low = (text or "").lower()
    out: List[Dict[str, Any]] = []
    for dim_key, phrases in (slots or {}).items():
        label = DIM_KEY_TO_LABEL.get(dim_key)
        if not label:
            continue
        for phrase in phrases or []:
            clean = str(phrase).strip()
            if not clean:
                continue
            start: Optional[int] = None
            end: Optional[int] = None
            resolved_text = clean
            if text_low:
                wb_match = re.search(r"\b" + re.escape(clean) + r"\b", text, re.IGNORECASE)
                if wb_match:
                    start = wb_match.start()
                    end = wb_match.end()
                    resolved_text = text[start:end]
                else:
                    idx = text_low.find(clean.lower())
                    if idx != -1:
                        start = idx
                        end = idx + len(clean)
                        resolved_text = text[start:end]
            out.append(
                {
                    "text": resolved_text,
                    "label": label,
                    "labels": [label],
                    "start": start,
                    "end": end,
                    "confidence": default_confidence,
                    "origin": origin,
                }
            )
    return out


@dataclass
class PostprocessResult:
    """Output bundle returned by `postprocess_extraction`."""

    entities: List[Dict[str, Any]] = field(default_factory=list)
    active_entities: List[Dict[str, Any]] = field(default_factory=list)
    negated: List[str] = field(default_factory=list)
    dimensions: Dict[str, List[str]] = field(default_factory=lambda: {k: [] for k in CANONICAL_DIM_KEYS})

    def to_label_dict(self) -> Dict[str, List[str]]:
        """Return slot lists keyed by BIO label ('LOC', 'SEN', ..., 'MENT')."""
        return {
            DIM_KEY_TO_LABEL[dim_k]: list(vals) for dim_k, vals in self.dimensions.items() if dim_k in DIM_KEY_TO_LABEL
        }


def _collect_rule_union_entities(text: str) -> List[Dict[str, Any]]:
    """Collect F4/F5 rule spans with origin='rule', confidence=0.50, and dual modality labels."""
    if not text or not text.strip():
        return []
    from src.models.heuristic_rules import extract_slots_heuristic

    heuristic_slots = extract_slots_heuristic(text)
    heuristic_ents = slots_to_entities(
        text,
        heuristic_slots,
        origin="rule",
        default_confidence=0.50,
    )
    mod_ents = extract_modality_and_temporal_spans(text)
    for m in mod_ents:
        m["origin"] = "rule"
        m["confidence"] = 0.50
    merged_rules = merge_modality_and_model_spans(text, heuristic_ents, mod_ents)
    for ent in merged_rules:
        ent["origin"] = "rule"
        ent["confidence"] = 0.50
    return merged_rules


def postprocess_extraction(
    text: str,
    entities: List[Dict[str, Any]],
    mode: str = "pipeline",
    *,
    repair_config: Optional[Dict[str, Any]] = None,
    min_confidence: Optional[float] = None,
    multi_vote_bypass: Optional[int] = None,
    repair: Optional[bool] = None,
    apply_confidence_floor: Optional[bool] = None,
    inject_modalities: Optional[bool] = None,
    apply_concomitant_rule: Optional[bool] = None,
    union_rules: Optional[bool] = None,
    filter_negation: bool = True,
    sanitize_slots: Optional[bool] = None,
    preserve_case: Optional[bool] = None,
    check_global_negation: Optional[bool] = None,
) -> PostprocessResult:
    """Run unified extraction post-processing across pipeline, hybrid, arbitrate, and chat modes.

    Args:
        text: Raw patient narrative or conversational utterance.
        entities: Candidate entity dicts from encoders, ensemble, rules, or LLM.
        mode: Preset selector in {'pipeline', 'hybrid', 'arbitrate', 'chat'}.
        repair_config: Optional override dict for `repair_spans`.
        min_confidence: Optional confidence floor override.
        multi_vote_bypass: Optional ensemble vote bypass count override.
        repair: Override whether span repair runs.
        apply_confidence_floor: Override whether low-confidence gating runs.
        inject_modalities: Override whether rule-based modality/temporal spans are merged.
        apply_concomitant_rule: Override whether mind-only CONC->MENT arbitration runs.
        filter_negation: Whether negated spans are separated into `negated`.
        sanitize_slots: Override whether `sanitize_dimension_slots` runs on output slots.
        preserve_case: Override whether surviving dimension strings keep original casing.
        check_global_negation: Override whether un-offset spans check global negated phrase match.

    Returns:
        PostprocessResult containing prepared entities, non-negated active entities,
        negated phrase strings, and sanitized 7-dimension slots.
    """
    mode_norm = (mode or "pipeline").strip().lower()
    if mode_norm not in {"pipeline", "hybrid", "arbitrate", "chat"}:
        raise ValueError(f"Unsupported postprocess mode: {mode!r}")

    inf_cfg = get_inference_config()
    chat_cfg = inf_cfg.get("chat_postprocess", {}) if mode_norm == "chat" else {}
    cfg_union_rules = bool(inf_cfg.get("union_rules", True))
    defaults = {
        "pipeline": (True, True, True, True, cfg_union_rules, True, True, True),
        "hybrid": (True, False, True, True, cfg_union_rules, True, True, False),
        "arbitrate": (False, False, False, True, False, True, True, True),
        "chat": (
            bool(chat_cfg.get("repair", True)),
            bool(chat_cfg.get("apply_confidence_floor", True)),
            bool(chat_cfg.get("inject_modalities", True)),
            bool(chat_cfg.get("apply_concomitant_rule", True)),
            False,
            True,
            False,
            False,
        ),
    }[mode_norm]
    (
        def_repair,
        def_floor,
        def_mod,
        def_conc,
        def_union,
        def_sanitize,
        def_case,
        def_glob_neg,
    ) = defaults

    do_repair = def_repair if repair is None else bool(repair)
    do_floor = def_floor if apply_confidence_floor is None else bool(apply_confidence_floor)
    do_mod = def_mod if inject_modalities is None else bool(inject_modalities)
    do_conc = def_conc if apply_concomitant_rule is None else bool(apply_concomitant_rule)
    do_union = def_union if union_rules is None else bool(union_rules)
    do_sanitize = def_sanitize if sanitize_slots is None else bool(sanitize_slots)
    do_case = def_case if preserve_case is None else bool(preserve_case)
    do_glob_neg = def_glob_neg if check_global_negation is None else bool(check_global_negation)

    eff_repair_cfg = repair_config if repair_config is not None else inf_cfg.get("span_repair", {})
    eff_min_conf = float(min_confidence) if min_confidence is not None else float(inf_cfg.get("min_confidence", 0.38))
    eff_bypass = int(multi_vote_bypass) if multi_vote_bypass is not None else int(inf_cfg.get("multi_vote_bypass", 2))

    working: List[Dict[str, Any]] = [dict(e) for e in (entities or []) if isinstance(e, dict)]

    if do_repair:
        working = repair_spans(text, working, eff_repair_cfg)

    dropped_subfloor: List[Dict[str, Any]] = []
    if do_floor:
        before_floor = list(working)
        working = filter_entities_by_confidence(
            working,
            min_confidence=eff_min_conf,
            multi_vote_bypass=eff_bypass,
        )
        kept_keys = {(e.get("start"), e.get("end"), str(e.get("label", "")).upper()) for e in working}
        dropped_subfloor = [
            e for e in before_floor if (e.get("start"), e.get("end"), str(e.get("label", "")).upper()) not in kept_keys
        ]

    if do_union:
        rule_entities = _collect_rule_union_entities(text)
        working = union_model_and_rule_spans(
            text,
            working,
            rule_entities,
            min_confidence=eff_min_conf,
            blocked_spans=dropped_subfloor,
        )
    elif do_mod:
        mod_entities = extract_modality_and_temporal_spans(text)
        for m_ent in mod_entities:
            m_ent.setdefault("origin", "rule")
        working = merge_modality_and_model_spans(text, working, mod_entities)

    if do_conc:
        working = apply_mind_only_concomitant_rule(working)

    # Enforce F3 boundary normalization before negation split, then clause/anatomy dedupe on active spans
    working = _normalize_span_boundaries(text, working, repair_cfg=eff_repair_cfg)

    if filter_negation:
        active, negated = filter_negated_entities(text, working, check_global_phrases=do_glob_neg)
    else:
        active = list(working)
        negated = []

    active = deduplicate_clause_and_anatomy_spans(text, active, repair_cfg=eff_repair_cfg)
    dimensions = entities_to_dimension_slots(active, preserve_case=do_case, sanitize=do_sanitize)

    return PostprocessResult(
        entities=working,
        active_entities=active,
        negated=negated,
        dimensions=dimensions,
    )
