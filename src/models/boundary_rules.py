"""Boundary normalization and clause/anatomy span deduplication for clinical NER."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple

from src.config import get_inference_config
from src.models.span_repair import repair_spans
from src.models.text_rules import split_clinical_clauses

_LABEL_KEYS: Tuple[str, ...] = (
    "LOC",
    "SEN",
    "MOD_AGG",
    "MOD_AMEL",
    "CONC",
    "TEMP",
    "MENT",
)

_SUBSUMPTION_STOPWORDS: frozenset[str] = frozenset(
    {
        "i",
        "feel",
        "am",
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
        "on",
        "when",
        "it",
        "is",
        "are",
        "was",
        "be",
        "being",
        "my",
        "me",
        "and",
        "or",
        "over",
        "around",
        "that",
        "as",
    }
)

_LEADING_BOUNDARY_CONJ_RE = re.compile(
    r"^(?:and|but|or|so|then|to|yet|although|though)\b\s*",
    re.IGNORECASE,
)

_TRIGGER_STOP_RE = re.compile(
    r"\b(?:when|whenever|where|while|because|since|although|though|unless|if|until|"
    r"but|however|so|then|as\s+if)\b|"
    r"\b(?:and|or)\s+(?:i|it|they|he|she|we|you|my|the|get|got|feel|felt|have|had|am|was|keep|kept|become|became|start|started|react|try|lack|prefer|rather|don't|didn't)\b|"
    r"\bi\s+(?:feel|felt|have|had|am|was|get|got|keep|kept|can't|cannot|don't|do)\b",
    re.IGNORECASE,
)

_NON_LOC_PARTICIPLES: Set[str] = {
    "extending",
    "radiating",
    "spreading",
    "moving",
    "passing",
    "going",
    "coming",
    "lasting",
    "occurring",
    "throbbing",
    "pressing",
    "aching",
    "burning",
    "pulsating",
    "stabbing",
}

_BARE_NUMBER_WORDS_RE = re.compile(
    r"^(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\d{1,2})$",
    re.IGNORECASE,
)

_DURATION_TAIL_RE = re.compile(
    r"^(?:\s+(?:to\s+(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\d{1,2})\s+)?)?(?:hours?|days?|weeks?|months?|years?|minutes?)\b",
    re.IGNORECASE,
)

_DEFAULT_FUNCTION_WORDS: Set[str] = {
    "of",
    "to",
    "the",
    "a",
    "an",
    "with",
    "at",
    "in",
    "on",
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
    "as",
    "than",
    "if",
    "when",
    "or",
    "and",
    "but",
    "so",
}

_DEFAULT_BARE_TRIGGERS: Set[str] = {
    "afraid",
    "scared",
    "frightened",
    "terrified",
    "fear",
    "fearful",
    "dread",
    "worry",
    "worried",
    "anxious",
    "apprehensive",
    "poor",
    "weak",
    "low",
    "blank",
    "check",
    "count",
    "rearrange",
    "worse",
    "better",
    "unable",
    "can't",
    "cannot",
    "bear",
    "stand",
    "tolerate",
    "dislike",
    "hate",
}

_DEFAULT_ANATOMICAL_HIERARCHY: Dict[str, List[str]] = {
    "head": ["forehead", "temple", "temples", "scalp", "occiput", "vertex", "jaw"],
    "back": ["shoulder blade", "spine", "lumbar"],
    "eye": ["eyelid", "pupil"],
    "hand": ["palm", "finger", "wrist", "nail", "nails"],
    "foot": ["heel", "sole", "ankle", "toe"],
}


def _content_token_set(phrase: str) -> Set[str]:
    """Extract normalized content tokens for strict token-subset subsumption."""
    raw_toks = re.findall(r"[a-z0-9']+", phrase.lower())
    content = [t for t in raw_toks if t not in _SUBSUMPTION_STOPWORDS] or raw_toks
    return {t[:-4] if (t.endswith("ness") and len(t) > 5) else t for t in content}


def _strip_edge_boundaries(text: str, start: int, end: int) -> Tuple[int, int]:
    """Advance/trim [start, end) to remove leading conj/prep tokens and edge punctuation."""
    n = len(text)
    s = max(0, min(int(start), n))
    e = max(s, min(int(end), n))
    changed = True
    while changed and s < e:
        changed = False
        while s < e and (text[s].isspace() or text[s] in ",.;:!?()"):
            s += 1
            changed = True
        while e > s and (text[e - 1].isspace() or text[e - 1] in ",.;:!?()"):
            e -= 1
            changed = True
        if s < e:
            m = _LEADING_BOUNDARY_CONJ_RE.match(text[s:e])
            if m:
                s += m.end()
                changed = True
    return s, e


def _recover_text_offsets(text: str, raw_txt: str) -> Optional[Tuple[int, int]]:
    """Recover exact [start, end) character offsets in text for raw_txt when missing."""
    if not text or not raw_txt:
        return None
    m = re.search(r"\b" + re.escape(raw_txt) + r"\b", text, re.IGNORECASE)
    if m:
        return m.start(), m.end()
    idx = text.lower().find(raw_txt.lower())
    if idx != -1:
        return idx, idx + len(raw_txt)
    return None


def _extend_bare_trigger_forward(
    text: str,
    start: int,
    end: int,
    bare_triggers: Set[str],
    function_words: Set[str],
    max_tokens: int = 8,
) -> Tuple[int, int]:
    """Extend a single-token bare trigger span to its syntactic complement within the clause."""
    toks = re.findall(r"[a-zA-Z']+", text[start:end].lower())
    if len(toks) != 1 or toks[0] not in bare_triggers:
        return start, end

    clauses = split_clinical_clauses(text)
    clause_end = len(text)
    for cs, ce, _ in clauses:
        if cs <= start <= ce:
            clause_end = ce
            break

    sent_m = re.search(r"[.!?;:]", text[end:clause_end])
    if sent_m:
        clause_end = min(clause_end, end + sent_m.start())

    tail = text[end:clause_end]
    stop_m = _TRIGGER_STOP_RE.search(tail)
    if stop_m:
        clause_end = end + stop_m.start()

    tail_toks = list(re.finditer(r"[a-zA-Z0-9]+(?:['’\-][a-zA-Z0-9]+)*", text[end:clause_end]))
    if not tail_toks:
        return start, end

    limit = min(len(tail_toks), max(1, int(max_tokens)))
    new_end = end + tail_toks[limit - 1].end()
    trimmed_toks = list(re.finditer(r"[a-zA-Z']+", text[start:new_end].lower()))
    while len(trimmed_toks) > 1 and trimmed_toks[-1].group(0) in function_words:
        trimmed_toks.pop()
        new_end = start + trimmed_toks[-1].end()

    if new_end <= end:
        return start, end
    return _strip_edge_boundaries(text, start, new_end)


def _realign_mismatched_offsets(
    text: str,
    raw_txt: str,
    s_val: int,
    e_val: int,
) -> Optional[Tuple[int, int]]:
    """Return verified [start, end) for raw_txt when provided offsets do not match text[start:end]."""
    s_c = max(0, min(len(text), int(s_val)))
    e_c = max(s_c, min(len(text), int(e_val)))
    slice_low = re.sub(r"\s+", " ", text[s_c:e_c]).strip(" ,.;:!?()").lower()
    raw_low = re.sub(r"\s+", " ", raw_txt).strip(" ,.;:!?()").lower()
    if not raw_low or slice_low == raw_low:
        return s_c, e_c

    clean = raw_txt.strip()
    matches = list(re.finditer(r"\b" + re.escape(clean) + r"\b", text, re.IGNORECASE))
    if not matches:
        matches = list(re.finditer(re.escape(clean), text, re.IGNORECASE))
    if matches:
        best = min(matches, key=lambda m: abs(m.start() - s_c))
        return best.start(), best.end()
    return None


def _normalize_span_boundaries(
    text: str,
    entities: List[Dict[str, Any]],
    repair_cfg: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Trim leading conj/prep, extend-or-drop dangling function endings, and verify text[start:end]."""
    if not text:
        return [dict(e) for e in entities if isinstance(e, dict) and str(e.get("text", "")).strip()]

    cfg = dict(repair_cfg if repair_cfg is not None else get_inference_config().get("span_repair", {}))
    fw_cfg = list(cfg.get("function_words") or cfg.get("dangling_end_words") or _DEFAULT_FUNCTION_WORDS)
    function_words = {str(w).strip().lower() for w in fw_cfg if str(w).strip()} | _DEFAULT_FUNCTION_WORDS
    bare_triggers = {
        str(w).strip().lower() for w in cfg.get("bare_trigger_words", _DEFAULT_BARE_TRIGGERS) if str(w).strip()
    }
    extend_cfg = dict(cfg)
    extend_cfg["enabled"] = True
    extend_cfg["dangling_end_words"] = sorted(function_words)

    normalized: List[Dict[str, Any]] = []
    for ent in entities:
        if not isinstance(ent, dict):
            continue
        item = dict(ent)
        raw_txt = str(item.get("text", "") or "").strip()
        if not raw_txt:
            continue

        s_val = item.get("start")
        e_val = item.get("end")
        if s_val is not None and e_val is not None:
            aligned = _realign_mismatched_offsets(text, raw_txt, int(s_val), int(e_val))
            if aligned is not None:
                s_val, e_val = aligned
            else:
                s_val, e_val = None, None
        else:
            rec = _recover_text_offsets(text, raw_txt)
            if rec is not None:
                s_val, e_val = rec

        if s_val is not None and e_val is not None:
            s_i, e_i = int(s_val), int(e_val)
            while s_i > 0 and s_i < len(text) and text[s_i - 1].isalnum() and text[s_i].isalnum():
                s_i -= 1
            while e_i > s_i and e_i < len(text) and text[e_i - 1].isalnum() and text[e_i].isalnum():
                e_i += 1
            s_i, e_i = _strip_edge_boundaries(text, s_i, e_i)
            if e_i <= s_i:
                continue
            s_i, e_i = _extend_bare_trigger_forward(
                text,
                s_i,
                e_i,
                bare_triggers=bare_triggers,
                function_words=function_words,
                max_tokens=int(cfg.get("max_extend_tokens", 8)),
            )
            if e_i <= s_i:
                continue
            item["start"] = s_i
            item["end"] = e_i
            item["text"] = text[s_i:e_i]
        else:
            cleaned_txt = _LEADING_BOUNDARY_CONJ_RE.sub("", raw_txt.strip(" ,.;:!?()")).strip(" ,.;:!?()")
            if not cleaned_txt:
                continue
            item["text"] = cleaned_txt

        alpha_toks = re.findall(r"[a-zA-Z']+", item["text"].lower())
        if not alpha_toks:
            continue
        if alpha_toks[-1] in function_words:
            if item.get("start") is not None and item.get("end") is not None:
                extended = repair_spans(text, [item], extend_cfg)
                if not extended:
                    continue
                item = dict(extended[0])
                s_i, e_i = _strip_edge_boundaries(text, int(item["start"]), int(item["end"]))
                if e_i <= s_i:
                    continue
                item["start"] = s_i
                item["end"] = e_i
                item["text"] = text[s_i:e_i]
                alpha_toks = re.findall(r"[a-zA-Z']+", item["text"].lower())
            if not alpha_toks or alpha_toks[-1] in function_words:
                continue

        raw_lbls = item.get("labels") or [item.get("label", "")]
        lbls = [str(lb).strip().upper() for lb in raw_lbls if str(lb).strip()]
        if not lbls:
            continue
        item["labels"] = list(dict.fromkeys(lbls))
        item["label"] = item["labels"][0]
        normalized.append(item)

    return normalized


def deduplicate_clause_and_anatomy_spans(
    text: str,
    entities: List[Dict[str, Any]],
    repair_cfg: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Prefer fuller clause complements over bare triggers and collapse coarse vs specific LOC spans."""
    if not entities:
        return []

    cfg = repair_cfg if repair_cfg is not None else get_inference_config().get("span_repair", {})
    bare_triggers = {
        str(w).strip().lower() for w in cfg.get("bare_trigger_words", _DEFAULT_BARE_TRIGGERS) if str(w).strip()
    }
    raw_hier = cfg.get("anatomical_hierarchy", _DEFAULT_ANATOMICAL_HIERARCHY) or _DEFAULT_ANATOMICAL_HIERARCHY
    anat_map: Dict[str, Set[str]] = {
        str(parent).strip().lower(): {str(sub).strip().lower() for sub in subs if str(sub).strip()}
        for parent, subs in raw_hier.items()
    }

    clauses = split_clinical_clauses(text or "")

    def _clause_idx(pos: Optional[int]) -> int:
        if pos is None:
            return -1
        for idx, (cs, ce, _) in enumerate(clauses):
            if cs <= pos <= ce:
                return idx
        return -1

    working = [dict(e) for e in entities]
    for e in working:
        e["labels"] = list(
            dict.fromkeys([str(lb).upper() for lb in (e.get("labels") or [e.get("label", "")]) if str(lb).strip()])
        )

    drop_labels: List[Set[str]] = [set() for _ in working]

    for dim in _LABEL_KEYS:
        dim_idxs = [i for i, e in enumerate(working) if dim in e["labels"]]
        if len(dim_idxs) <= 1:
            continue

        for j in dim_idxs:
            ej = working[j]
            j_low = ej["text"].lower()
            j_toks = re.findall(r"[a-z0-9']+", j_low)
            j_ctoks = _content_token_set(ej["text"])
            j_cidx = _clause_idx(ej.get("start"))

            for i in dim_idxs:
                if i == j:
                    continue
                ei = working[i]
                i_low = ei["text"].lower()
                if i_low == j_low:
                    if i < j:
                        drop_labels[j].add(dim)
                        break
                    continue

                i_toks = re.findall(r"[a-z0-9']+", i_low)
                i_ctoks = _content_token_set(ei["text"])
                i_cidx = _clause_idx(ei.get("start"))

                if dim == "LOC":
                    sub_parts = anat_map.get(j_low, set())
                    if any(sub in i_low for sub in sub_parts):
                        drop_labels[j].add(dim)
                        break
                    if len(i_toks) > len(j_toks) and j_toks and set(j_toks).issubset(set(i_toks)):
                        drop_labels[j].add(dim)
                        break

                same_clause = j_cidx != -1 and j_cidx == i_cidx
                contained_span = (
                    ej.get("start") is not None
                    and ei.get("start") is not None
                    and int(ej["start"]) >= int(ei["start"])
                    and int(ej["end"]) <= int(ei["end"])
                )
                is_bare_j = len(j_toks) == 1 and j_toks[0] in bare_triggers
                if (same_clause or contained_span) and len(i_toks) > len(j_toks):
                    if is_bare_j and (same_clause or contained_span):
                        drop_labels[j].add(dim)
                        break
                    if (contained_span or (j_ctoks and j_ctoks.issubset(i_ctoks))) and len(i_ctoks) > len(j_ctoks):
                        drop_labels[j].add(dim)
                        break

    for idx, item in enumerate(working):
        toks = re.findall(r"[a-z0-9']+", item["text"].lower())
        s_i, e_i = item.get("start"), item.get("end")
        if "LOC" in item["labels"] and len(toks) == 1 and toks[0] in _NON_LOC_PARTICIPLES:
            drop_labels[idx].add("LOC")
        if "TEMP" in item["labels"] and _BARE_NUMBER_WORDS_RE.match(item["text"].strip()):
            tail_txt = text[int(e_i) :] if (text and e_i is not None) else ""
            head_txt = text[max(0, int(s_i) - 18) : int(s_i)] if (text and s_i is not None) else ""
            if _DURATION_TAIL_RE.match(tail_txt) or not re.search(
                r"\b(?:at|around|past|before|after)\s*$", head_txt, re.IGNORECASE
            ):
                drop_labels[idx].add("TEMP")
        if "CONC" in item["labels"] and len(toks) == 1 and s_i is not None and e_i is not None:
            for j_idx, other in enumerate(working):
                if j_idx == idx:
                    continue
                if set(other["labels"]) & {"MENT", "MOD_AGG"} and not ({"CONC"} & set(other["labels"])):
                    os_i, oe_i = other.get("start"), other.get("end")
                    if os_i is not None and oe_i is not None and int(os_i) <= int(s_i) and int(e_i) <= int(oe_i):
                        drop_labels[idx].add("CONC")
                        break

    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(working):
        rem = [lb for lb in item["labels"] if lb not in drop_labels[idx]]
        if not rem:
            continue
        item["labels"] = rem
        item["label"] = rem[0]
        if item.get("start") is not None and item.get("end") is not None and text:
            s_i, e_i = int(item["start"]), int(item["end"])
            item["text"] = text[s_i:e_i]
        out.append(item)
    return out


def enforce_boundary_invariant(
    text: str,
    entities: List[Dict[str, Any]],
    repair_cfg: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Apply full F3 output boundary hygiene invariant (strip, extend-or-drop, verify offsets, dedupe)."""
    normalized = _normalize_span_boundaries(text, entities, repair_cfg=repair_cfg)
    return deduplicate_clause_and_anatomy_spans(text, normalized, repair_cfg=repair_cfg)
