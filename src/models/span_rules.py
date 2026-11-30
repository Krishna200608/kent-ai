"""Dimension routing, mind-only CONC arbitration, and rule+model span merging (WP4)."""

from __future__ import annotations

import re
from typing import Any, Dict, List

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
                bool(e_labels & _MODALITY_TEMP_GROUP)
                and bool(r_labels & _MODALITY_TEMP_GROUP)
            )
            if not compatible:
                continue
            e_norm = _tok_norm(existing["text"])
            tp, _, _ = compute_jaccard_set_overlap(
                {e_norm}, {r_norm}, threshold=jaccard_threshold
            )
            char_overlap = (
                existing.get("start") is not None
                and r_item.get("start") is not None
                and min(int(existing["end"]), int(r_item["end"]))
                > max(int(existing["start"]), int(r_item["start"]))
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
