"""Multi-tier clinical slot extraction pipeline for Kent-AI (Phase 6).

3-Tier Architecture:
    Tier 1 (fast, <1ms):    YAML-backed regex heuristic (configs/extraction_vocabulary.yaml)
    Tier 2 (primary, ~0.5-1.5s): Fine-tuned Bio_ClinicalBERT NER (when weights available)
    Tier 3 (LLM, ~2-4s):   LLaMA 3 structured JSON slot extraction
"""

from __future__ import annotations

import json
from functools import lru_cache
import logging
import re
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from src.chatbot.state_machine import IntakeState
from src.config import get_inference_config
from src.models.span_repair import repair_spans
from src.models.text_rules import (
    has_unnegated_pattern_match,
    is_span_negated,
    split_clinical_clauses,
)

try:
    from src.config import get_chatbot_config, get_extraction_vocabulary
except ImportError:
    import importlib
    import src.config as _config_mod

    importlib.reload(_config_mod)
    try:
        from src.config import get_chatbot_config, get_extraction_vocabulary
    except ImportError:
        from src.config import get_chatbot_config, load_config

        def get_extraction_vocabulary(filepath: Optional[str] = None) -> Dict[str, Any]:
            return load_config("extraction_vocabulary.yaml")


logger = logging.getLogger("slot_extractor")

# Minimum word count in a patient utterance to justify ClinicalBERT inference.
_MIN_WORDS_FOR_BERT = 2

# Minimum word count in a patient utterance to justify LLaMA slot extraction call.
_MIN_WORDS_FOR_LLM_EXTRACTION = 4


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
def get_cached_slot_ner() -> Optional[Any]:
    """Return a singleton fine-tuned NER encoder (prefers healthy BioLinkBERT) or None."""
    try:
        from src.config import get_project_root
        from src.models.symptom_ner import SymptomNER

        root = get_project_root()
        candidates = [
            root / "data" / "models" / "biolinkbert_homeoNER",
            root / "data" / "models" / "pubmedbert_homeoNER",
            root / "data" / "models" / "clinicalbert_homeoNER",
        ]
        for model_dir in candidates:
            if model_dir.exists() and (
                any(model_dir.glob("*.safetensors")) or any(model_dir.glob("*.bin"))
            ):
                ner = SymptomNER(model_path=model_dir, mock_mode=False)
                if not getattr(ner, "mock_mode", True) and ner.has_finite_weights():
                    return ner
        ner = SymptomNER(mock_mode=False)
        if not getattr(ner, "mock_mode", True) and ner.has_finite_weights():
            return ner
    except Exception as err:
        logger.debug("Could not initialize cached Tier 2 NER: %s", err)
    return None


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


def _is_in_excluded_interval(
    start: int, end: int, intervals: List[tuple[int, int]]
) -> bool:
    return any(ex_s <= start and end <= ex_e for ex_s, ex_e in intervals)


def extract_slots_heuristic(
    text: str,
    current_state: Optional[IntakeState] = None,
) -> Dict[str, List[str]]:
    """Tier 1 — Clause-, idiom-, and negation-aware YAML vocabulary + pattern extractor."""
    found: Dict[str, List[str]] = {}
    t_low = text.lower().strip()
    if not t_low:
        return found

    vocab = load_vocab()
    dim_patterns = load_dimension_patterns()

    # --- 1. Keyword + phrase-pattern matching with idiom and negation guards ---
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
                if phrase and not is_span_negated(
                    text, phrase, span_start=m.start(), span_end=m.end()
                ):
                    _append_unique(found, slot_key, phrase)

        for term in vocab.get(yaml_key, []):
            for m in re.finditer(r"\b" + re.escape(term) + r"\b", text, re.IGNORECASE):
                if _is_in_excluded_interval(m.start(), m.end(), excluded_ranges):
                    continue
                if not is_span_negated(
                    text, term, span_start=m.start(), span_end=m.end()
                ):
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
                if phrase and not is_span_negated(
                    text, phrase, span_start=m.start(), span_end=m.end()
                ):
                    if yaml_key == "modality_amel" and not has_unnegated_pattern_match(
                        text[max(0, m.start() - 28) : m.end()],
                        r"\b(?:better|relie\w*|sooth\w*|eas\w*)\b",
                    ):
                        continue
                    _append_unique(found, slot_key, phrase)

    # Also integrate natural-speech modality rules (e.g. 'can't tolerate strangers', 'console me it makes me angrier')
    from src.models.modality_rules import extract_modality_and_temporal_spans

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
            r"\beas\w*",
            r"\bimprov\w*",
            r"\bhelp\w*",
            r"\bcalm\w*",
            r"\bcomfort\w*",
            r"makes?\s+it\s+better",
            r"brings?\s+relief",
        ],
    )
    is_in_modality_state = current_state == IntakeState.MODALITY

    for c_start, c_end, clause in split_clinical_clauses(text):
        c_low = clause.lower()
        clause_is_agg = any(
            has_unnegated_pattern_match(c_low, p) for p in agg_trigger_patterns
        )
        clause_is_amel = any(
            has_unnegated_pattern_match(c_low, p) for p in amel_trigger_patterns
        )

        if (clause_is_agg or is_in_modality_state) and not clause_is_amel:
            for agg_term in vocab.get("modality_agg", []):
                for m in re.finditer(
                    r"\b" + re.escape(agg_term) + r"\b", clause, re.IGNORECASE
                ):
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
                r"([a-zA-Z\s]{2,30})\s+(?:makes?\s+it\s+worse|aggravates?|triggers?|worsens?|amplifies?)",
                c_low,
            )
            if m_x_worse:
                phrase = re.sub(
                    r"^(?:that|this|it|which|and|but|also)\s+",
                    "",
                    m_x_worse.group(1).strip(),
                )
                abs_s = c_start + m_x_worse.start(1)
                abs_e = c_start + m_x_worse.end(1)
                if phrase and not is_span_negated(
                    text, phrase, span_start=abs_s, span_end=abs_e
                ):
                    _append_unique(found, "modality_agg", phrase)

        if clause_is_amel:
            for amel_term in vocab.get("modality_amel", []):
                for m in re.finditer(
                    r"\b" + re.escape(amel_term) + r"\b", clause, re.IGNORECASE
                ):
                    if not is_span_negated(
                        text,
                        amel_term,
                        span_start=c_start + m.start(),
                        span_end=c_start + m.end(),
                    ):
                        _append_unique(found, "modality_amel", amel_term)
                        break

            m_x_better = re.search(
                r"([a-zA-Z\s]{2,30})\s+(?:makes?\s+it\s+better|soothes?|relieves?|helps?|eases?|calms?)",
                c_low,
            )
            if m_x_better:
                phrase = re.sub(
                    r"^(?:that|this|it|which|and|but|also)\s+",
                    "",
                    m_x_better.group(1).strip(),
                )
                abs_s = c_start + m_x_better.start(1)
                abs_e = c_start + m_x_better.end(1)
                if phrase and not is_span_negated(
                    text, phrase, span_start=abs_s, span_end=abs_e
                ):
                    _append_unique(found, "modality_amel", phrase)

    return found


def extract_slots_clinicalbert(
    text: str,
    orchestrator: Optional[Any] = None,
    min_confidence: Optional[float] = None,
) -> Dict[str, List[str]]:
    """Tier 2 — Fine-tuned transformer NER extraction with calibrated cutoff and negation filtering."""
    cfg = load_tier2_ner_config()
    min_words = int(cfg.get("min_word_count", _MIN_WORDS_FOR_BERT))
    if len(text.split()) < min_words:
        return {}

    default_floor = float(get_inference_config().get("min_confidence", 0.38))
    conf_threshold = (
        float(min_confidence)
        if min_confidence is not None
        else float(cfg.get("confidence_threshold", default_floor))
    )

    ner = None
    if orchestrator and getattr(orchestrator, "ner", None) is not None:
        ner = orchestrator.ner
    else:
        ner = get_cached_slot_ner()

    if ner is None or getattr(ner, "mock_mode", False) is True:
        return {}

    lbl_map = {
        "LOC": "location",
        "SEN": "sensation",
        "MOD_AGG": "modality_agg",
        "MOD_AMEL": "modality_amel",
        "CONC": "concomitant",
        "TEMP": "temporal",
        "MENT": "mental",
    }
    found: Dict[str, List[str]] = {}
    try:
        raw_ents = ner.extract_entities(text)
        repair_cfg = get_inference_config().get("span_repair", {})
        ner_ents = repair_spans(text, raw_ents, repair_cfg)
        for ent in ner_ents:
            slot_k = lbl_map.get(ent.get("label", "").upper())
            ent_text = ent.get("text", "").strip().lower()
            confidence = float(ent.get("confidence", 0.0))
            if not (slot_k and ent_text and confidence >= conf_threshold):
                continue
            if is_span_negated(
                text,
                ent_text,
                span_start=ent.get("start"),
                span_end=ent.get("end"),
            ):
                continue
            _append_unique(found, slot_k, ent_text)
    except Exception as err:
        logger.debug("Transformer NER extraction failed (Tier 2): %s", err)

    return found


def extract_slots_llm(
    user_utterance: str,
    api_base: str,
    model_name: str,
    current_state: Optional[IntakeState] = None,
) -> Dict[str, List[str]]:
    """Tier 3 — LLaMA 3 structured JSON slot extraction via Ollama with transcript verification."""
    word_count = len(user_utterance.split())
    if word_count < _MIN_WORDS_FOR_LLM_EXTRACTION:
        return {}

    from src.chatbot.prompts import RESOLVER_JSON_SCHEMA, RESOLVER_SYSTEM_PROMPT
    from src.data.bio_tagger import BIOTagger

    cfg = load_llm_extraction_config()
    timeout = float(cfg.get("timeout_seconds", 45.0))
    temperature = float(cfg.get("temperature", 0.0))
    base_np = int(cfg.get("base_num_predict", 256))
    max_np = int(cfg.get("max_num_predict", 1024))
    per_word = int(cfg.get("tokens_per_input_word", 3))
    num_predict = int(
        cfg.get("num_predict", min(max_np, max(base_np, word_count * per_word)))
    )
    if "num_predict" not in cfg:
        num_predict = min(max_np, max(base_np, word_count * per_word))

    state_hint = f" (Focus on: {current_state.value})" if current_state else ""
    user_msg = (
        f'Patient Transcript{state_hint}: "{user_utterance}"\n'
        "Quote verbatim clause-level symptom phrases and return ONLY valid JSON."
    )

    url = f"{api_base.rstrip('/')}/api/chat"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _chat_post(fmt: Any) -> Dict[str, Any]:
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": RESOLVER_SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            "stream": False,
            "format": fmt,
            "options": {
                "temperature": temperature,
                "num_predict": num_predict,
            },
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            raw_content = data.get("message", {}).get("content", "").strip()
            return json.loads(raw_content) if raw_content else {}

    try:
        try:
            parsed = _chat_post(RESOLVER_JSON_SCHEMA)
        except urllib.error.HTTPError as http_err:
            if getattr(http_err, "code", 0) in (400, 422):
                parsed = _chat_post("json")
            else:
                raise
        if not isinstance(parsed, dict) or not parsed:
            return {}

        tagger = BIOTagger(allow_unknown_labels=True)
        valid_keys = {
            "location",
            "sensation",
            "modality_agg",
            "modality_amel",
            "concomitant",
            "temporal",
            "mental",
        }
        dim_to_slot = {
            "LOC": "location",
            "SEN": "sensation",
            "MOD_AGG": "modality_agg",
            "MOD_AMEL": "modality_amel",
            "CONC": "concomitant",
            "TEMP": "temporal",
            "MENT": "mental",
        }
        found: Dict[str, List[str]] = {}

        def _verify_and_add(slot_k: str, raw_val: str) -> None:
            v_str = str(raw_val).strip()
            if not v_str:
                return
            idx = user_utterance.lower().find(v_str.lower())
            if idx != -1:
                s_i, e_i = idx, idx + len(v_str)
            else:
                aligned = tagger.align_entity_offsets(
                    user_utterance, {"text": v_str, "label": slot_k.upper()}
                )
                if aligned is None:
                    return
                s_i, e_i = aligned.start, aligned.end
            matched_sub = user_utterance[s_i:e_i]
            if is_span_negated(
                user_utterance, matched_sub, span_start=s_i, span_end=e_i
            ):
                return
            _append_unique(found, slot_k, matched_sub)

        if isinstance(parsed.get("entities"), list):
            for ent in parsed["entities"]:
                if not isinstance(ent, dict) or bool(ent.get("negated", False)):
                    continue
                slot_k = dim_to_slot.get(
                    str(ent.get("dimension") or "").strip().upper()
                )
                if slot_k:
                    _verify_and_add(slot_k, str(ent.get("text", "")))

        for k, vals in parsed.items():
            if k in valid_keys and isinstance(vals, list):
                for v in vals:
                    _verify_and_add(k, str(v))
        return found
    except Exception as err:
        logger.debug("LLaMA slot extraction skipped or timed out (Tier 3): %s", err)
        return {}


_SUBSUMPTION_STOPWORDS = frozenset(
    {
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


def _content_token_set(phrase: str) -> set[str]:
    """Extract normalized content tokens for strict token-subset subsumption."""
    raw_toks = re.findall(r"[a-z0-9']+", phrase.lower())
    content = [t for t in raw_toks if t not in _SUBSUMPTION_STOPWORDS] or raw_toks
    return {t[:-4] if (t.endswith("ness") and len(t) > 5) else t for t in content}


def sanitize_extracted_slots(slots: Dict[str, List[str]]) -> Dict[str, List[str]]:
    """Clean, deduplicate, and resolve cross-dimension conflicts in extracted symptom slots.

    - Drops conversational stopwords & non-symptoms (e.g. 'actually', 'worse than', 'than that').
    - Resolves sensation vs aggravation conflict (e.g. 'sharp, electric stabs' belongs in sensation, not modality_agg).
    - Resolves 'worse alone' vs 'alone' conflict (removes 'alone' from mental when 'worse alone' is in modality_agg).
    - Performs subsumption deduplication (e.g. keeps 'utterly hopeless', drops redundant 'hopeless' / 'hopelessness').
    """
    if not slots:
        return {
            k: []
            for k in [
                "location",
                "sensation",
                "modality_agg",
                "modality_amel",
                "concomitant",
                "temporal",
                "mental",
            ]
        }

    cleaned: Dict[str, List[str]] = {
        k: [str(item).strip().lower() for item in slots.get(k, []) if str(item).strip()]
        for k in [
            "location",
            "sensation",
            "modality_agg",
            "modality_amel",
            "concomitant",
            "temporal",
            "mental",
        ]
    }

    # 1. Conversational stopword removal
    STOPWORDS = {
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
    for k in cleaned:
        cleaned[k] = [v for v in cleaned[k] if v not in STOPWORDS and len(v) >= 2]

    # 2. Sensation vs Aggravation & Amelioration vs Aggravation resolution
    SENSATION_INDICATORS = {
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
    filtered_agg: List[str] = []
    for term in cleaned["modality_agg"]:
        is_sensation = any(
            re.search(r"\b" + re.escape(si) + r"\b", term)
            for si in SENSATION_INDICATORS
        )
        if is_sensation:
            if term not in cleaned["sensation"]:
                cleaned["sensation"].append(term)
        elif _AMEL_MISLABELED_RE.search(term) and "worse" not in term:
            if term not in cleaned["modality_amel"]:
                cleaned["modality_amel"].append(term)
        else:
            filtered_agg.append(term)
    cleaned["modality_agg"] = filtered_agg

    # 3. 'worse alone' vs 'alone' resolution
    has_worse_alone = any(
        "worse alone" in a or "alone" in a for a in cleaned["modality_agg"]
    )
    if has_worse_alone:
        if (
            "worse alone" in cleaned["modality_agg"]
            and "alone" in cleaned["modality_agg"]
        ):
            cleaned["modality_agg"].remove("alone")
        if "alone" in cleaned["mental"]:
            cleaned["mental"].remove("alone")

    # 4. Token-subset subsumption within the same dimension only
    # (drop item B iff ALL content tokens of B are present in A)
    for k in cleaned:
        unique_vals = list(dict.fromkeys(cleaned[k]))
        if len(unique_vals) <= 1:
            cleaned[k] = unique_vals
            continue

        sorted_by_richness = sorted(
            unique_vals,
            key=lambda s: (len(_content_token_set(s)), len(s)),
            reverse=True,
        )
        pruned: List[str] = []
        pruned_tokens: List[set[str]] = []
        for item in sorted_by_richness:
            item_toks = _content_token_set(item)
            if any(
                item_toks and item_toks.issubset(k_toks) for k_toks in pruned_tokens
            ):
                continue
            pruned.append(item)
            pruned_tokens.append(item_toks)
        cleaned[k] = pruned

    return cleaned


def extract_all_slots(
    user_utterance: str,
    current_state: Optional[IntakeState] = None,
    orchestrator: Optional[Any] = None,
    api_base: str = "http://127.0.0.1:11434",
    model_name: str = "llama3:8b",
    mock_mode: bool = False,
    is_llm_online: bool = False,
) -> Dict[str, List[str]]:
    """Execute the 3-tier extraction pipeline and return newly extracted slots."""
    new_slots: Dict[str, List[str]] = {}

    def _merge_tier(tier_result: Dict[str, List[str]]) -> None:
        for k, vals in tier_result.items():
            for v in vals:
                v_clean = v.strip().lower()
                if v_clean and v_clean not in new_slots.setdefault(k, []):
                    new_slots[k].append(v_clean)

    # Tier 1: Fast YAML heuristic (<1ms)
    t1 = extract_slots_heuristic(user_utterance, current_state=current_state)
    _merge_tier(t1)

    # Tier 2: Bio_ClinicalBERT NER (~0.5-1.5s)
    if not mock_mode:
        t2 = extract_slots_clinicalbert(user_utterance, orchestrator=orchestrator)
        _merge_tier(t2)

    # Tier 3: LLaMA 3 zero-shot JSON extraction (~2-4s)
    if not mock_mode and is_llm_online:
        t3 = extract_slots_llm(
            user_utterance,
            api_base=api_base,
            model_name=model_name,
            current_state=current_state,
        )
        filtered_t3: Dict[str, List[str]] = {}
        for k, vals in t3.items():
            kept = [v for v in vals if not is_span_negated(user_utterance, v)]
            if kept:
                filtered_t3[k] = kept
        _merge_tier(filtered_t3)

    return sanitize_extracted_slots(new_slots)
