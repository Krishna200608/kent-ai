"""Dimension routing, mind-only CONC arbitration, and rule+model span merging (WP4)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from src.models.text_rules import compute_jaccard_set_overlap

_MODALITY_TEMP_GROUP = {"MOD_AGG", "MOD_AMEL", "TEMP"}


def _tok_norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", text.lower()))


def _get_labels(ent: Dict[str, Any]) -> List[str]:
    raw_lbls = ent.get("labels")
    if isinstance(raw_lbls, list) and raw_lbls:
        return [str(lb).upper() for lb in raw_lbls if str(lb).strip()]
    lbl = str(ent.get("label", "MENT")).strip().upper()
    return [lbl] if lbl else ["MENT"]


def merge_modality_and_model_spans(
    text: str,
    model_entities: List[Dict[str, Any]],
    rule_entities: List[Dict[str, Any]],
    jaccard_threshold: float = 0.5,
) -> List[Dict[str, Any]]:
    """Merge deterministic modality/temporal rule spans with encoder entities cleanly.

    Prefers the longer / higher-confidence span when a rule span and model span match
    by token Jaccard >= threshold on the same dimension or within the {MOD_AGG, MOD_AMEL, TEMP}
    modality/temporal group, and preserves combined primary + secondary labels.
    """
    if not rule_entities:
        out: List[Dict[str, Any]] = []
        for e in model_entities:
            item = dict(e)
            item["labels"] = _get_labels(item)
            item["label"] = item["labels"][0]
            out.append(item)
        return out

    pool: List[Dict[str, Any]] = []
    for e in model_entities:
        item = dict(e)
        item["labels"] = _get_labels(item)
        item["label"] = item["labels"][0]
        pool.append(item)

    for r_ent in rule_entities:
        r_item = dict(r_ent)
        r_item["labels"] = _get_labels(r_item)
        r_item["label"] = r_item["labels"][0]
        r_norm = _tok_norm(r_item["text"])

        match_idx = -1
        for idx, existing in enumerate(pool):
            e_labels = set(existing["labels"])
            r_labels = set(r_item["labels"])
            compatible = bool(e_labels & r_labels) or (
                bool(e_labels & _MODALITY_TEMP_GROUP) and bool(r_labels & _MODALITY_TEMP_GROUP)
            )
            if not compatible:
                continue
            e_norm = _tok_norm(existing["text"])
            tp, _, _ = compute_jaccard_set_overlap({e_norm}, {r_norm}, threshold=jaccard_threshold)
            char_overlap = (
                existing.get("start") is not None
                and r_item.get("start") is not None
                and min(int(existing["end"]), int(r_item["end"])) > max(int(existing["start"]), int(r_item["start"]))
            )
            if tp > 0 or (char_overlap and bool(e_labels & r_labels)):
                match_idx = idx
                break

        if match_idx == -1:
            pool.append(r_item)
            continue

        existing = pool[match_idx]
        merged_labels = list(dict.fromkeys(r_item["labels"] + existing["labels"]))
        r_len = len(r_norm.split())
        e_len = len(_tok_norm(existing["text"]).split())
        r_conf = float(r_item.get("confidence") or 0.0)
        e_conf = float(existing.get("confidence") or 0.0)

        prefer_rule = (r_len > e_len) or (r_len == e_len and r_conf >= e_conf)
        winner = dict(r_item if prefer_rule else existing)
        winner["labels"] = merged_labels
        winner["label"] = merged_labels[0]
        winner["confidence"] = round(max(r_conf, e_conf), 4)
        pool[match_idx] = winner

    pool.sort(key=lambda e: (int(e.get("start") or 0), int(e.get("end") or 0)))
    return pool


def apply_mind_only_concomitant_rule(
    entities: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Remap CONC -> MENT in mind-only narratives (MENT present and no LOC or SEN).

    Concomitants are clinically valid only alongside a physical/other-sphere complaint.
    """
    if not entities:
        return []

    has_physical = any(bool(set(_get_labels(ent)) & {"LOC", "SEN"}) for ent in entities)
    has_mental = any("MENT" in _get_labels(ent) for ent in entities)
    if has_physical or not has_mental:
        return [dict(ent) for ent in entities]

    remapped: List[Dict[str, Any]] = []
    for ent in entities:
        item = dict(ent)
        labels = _get_labels(item)
        if "CONC" in labels:
            new_labels = ["MENT" if lb == "CONC" else lb for lb in labels]
            new_labels = list(dict.fromkeys(new_labels))
            item["labels"] = new_labels
            item["label"] = new_labels[0]
        remapped.append(item)
    return remapped


def _spans_match_or_contain(
    ent_a: Dict[str, Any],
    ent_b: Dict[str, Any],
    jaccard_threshold: float = 0.5,
) -> bool:
    """Return True if two entities overlap conceptually (Jaccard >= threshold or char containment)."""
    la = set(_get_labels(ent_a))
    lb = set(_get_labels(ent_b))
    compatible = bool(la & lb) or (bool(la & _MODALITY_TEMP_GROUP) and bool(lb & _MODALITY_TEMP_GROUP))
    if not compatible:
        return False

    a_s, a_e = ent_a.get("start"), ent_a.get("end")
    b_s, b_e = ent_b.get("start"), ent_b.get("end")
    if a_s is not None and a_e is not None and b_s is not None and b_e is not None:
        if int(a_s) <= int(b_s) and int(b_e) <= int(a_e):
            return True
        if int(b_s) <= int(a_s) and int(a_e) <= int(b_e):
            return True
        if min(int(a_e), int(b_e)) > max(int(a_s), int(b_s)) and bool(la & lb):
            return True

    na = _tok_norm(str(ent_a.get("text", "")))
    nb = _tok_norm(str(ent_b.get("text", "")))
    if not na or not nb:
        return False
    return compute_jaccard_set_overlap({na}, {nb}, threshold=jaccard_threshold)[0] > 0


def _rule_encloses_short_model_fragment(
    existing: Dict[str, Any],
    rule_ent: Dict[str, Any],
    existing_tok_len: int,
    rule_tok_len: int,
) -> bool:
    """Return True if rule_ent supplies fuller clause context enclosing a <=2-token MENT/SEN/LOC fragment."""
    if existing_tok_len > 2 or rule_tok_len < existing_tok_len + 2:
        return False
    shared = set(existing["labels"]) & set(rule_ent["labels"])
    if not (shared & {"MENT", "SEN", "LOC"}):
        return False
    e_s, e_e = existing.get("start"), existing.get("end")
    r_s, r_e = rule_ent.get("start"), rule_ent.get("end")
    if None not in (e_s, e_e, r_s, r_e):
        return int(r_s) <= int(e_s) and int(e_e) <= int(r_e)
    return False


def union_model_and_rule_spans(
    text: str,
    model_entities: List[Dict[str, Any]],
    rule_entities: List[Dict[str, Any]],
    *,
    min_confidence: float = 0.38,
    jaccard_threshold: float = 0.5,
    blocked_spans: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Union F4/F5 rule spans with encoder spans as a recall safety net (F6).

    Deduplicates overlapping/contained same-dimension spans using token-Jaccard >= 0.5 or
    containment: prefers the encoder span when confidence >= min_confidence (unless an enclosing
    rule span rescues a fragmented <=2-token MENT/SEN/LOC span), otherwise keeps the longer
    clause-bounded span. Preserves multi-label annotations and avoids re-injecting spans
    explicitly rejected below the confidence floor.
    """
    pool: List[Dict[str, Any]] = []
    for m_ent in model_entities:
        item = dict(m_ent)
        item["labels"] = _get_labels(item)
        item["label"] = item["labels"][0]
        if not item.get("origin"):
            item["origin"] = "model"
        pool.append(item)

    blocked = list(blocked_spans or [])

    for r_ent in rule_entities:
        r_item = dict(r_ent)
        r_item["labels"] = _get_labels(r_item)
        r_item["label"] = r_item["labels"][0]
        r_item["origin"] = "rule"
        if r_item.get("confidence") is None:
            r_item["confidence"] = 0.50

        r_norm = _tok_norm(str(r_item.get("text", "")))
        r_tok_cnt = len(r_norm.split())

        # Do not override an explicit sub-floor single-vote rejection on the exact/shorter token
        if any(
            _spans_match_or_contain(b_ent, r_item, jaccard_threshold=0.8)
            and r_tok_cnt <= len(_tok_norm(str(b_ent.get("text", ""))).split())
            for b_ent in blocked
        ):
            continue

        match_idx = -1
        for idx, existing in enumerate(pool):
            if _spans_match_or_contain(existing, r_item, jaccard_threshold=jaccard_threshold):
                match_idx = idx
                break

        if match_idx == -1:
            pool.append(r_item)
            continue

        existing = pool[match_idx]
        is_existing_model = str(existing.get("origin", "model")).lower() != "rule"
        m_conf = float(existing.get("confidence") or 0.0)
        m_votes = int(existing.get("votes") or 1)
        e_len = len(_tok_norm(str(existing.get("text", ""))).split())

        # Upgrade <=2-token enclosed encoder fragments (e.g. 'mistakes' inside 'keeps dwelling on past mistakes...')
        upgrade_fragment = is_existing_model and _rule_encloses_short_model_fragment(existing, r_item, e_len, r_tok_cnt)

        # Prefer trusted encoder spans unless upgraded by an enclosing clause rule
        if upgrade_fragment:
            winner = dict(r_item)
            winner["confidence"] = round(max(m_conf, float(r_item.get("confidence") or 0.50)), 4)
            combined_labels = list(dict.fromkeys(r_item["labels"] + existing["labels"]))
        elif is_existing_model and (m_conf >= float(min_confidence) or m_votes >= 2 or e_len > r_tok_cnt):
            winner = dict(existing)
            combined_labels = list(dict.fromkeys(existing["labels"] + r_item["labels"]))
        elif not is_existing_model and e_len > r_tok_cnt:
            winner = dict(existing)
            combined_labels = list(dict.fromkeys(existing["labels"] + r_item["labels"]))
        elif r_tok_cnt > e_len:
            winner = dict(r_item)
            combined_labels = list(dict.fromkeys(r_item["labels"] + existing["labels"]))
        else:
            winner = dict(
                existing if (existing.get("contested") or m_conf >= float(r_item.get("confidence") or 0.50)) else r_item
            )
            combined_labels = list(dict.fromkeys(existing["labels"] + r_item["labels"]))
        if existing.get("contested") and not upgrade_fragment:
            winner["contested"] = True

        winner["labels"] = combined_labels
        winner["label"] = combined_labels[0]
        pool[match_idx] = winner

    pool.sort(key=lambda e: (int(e.get("start") or 0), int(e.get("end") or 0)))
    return pool
