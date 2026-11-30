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
from src.models.postprocess import (
    PostprocessResult,
    _content_token_set,
    postprocess_extraction,
    sanitize_dimension_slots,
    slots_to_entities,
)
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
def load_lexicons() -> Dict[str, List[str]]:
    """Load general clinical lexicons (cognitive verbs, physical context cues, ambiguous nouns)."""
    try:
        data = get_extraction_vocabulary()
        return data.get("lexicons", {}) or {}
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
            if model_dir.exists() and (any(model_dir.glob("*.safetensors")) or any(model_dir.glob("*.bin"))):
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
    current_state: Optional[IntakeState] = None,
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
            r"\beas(?:e[sd]?|ing|ier)\b",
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
        float(min_confidence) if min_confidence is not None else float(cfg.get("confidence_threshold", default_floor))
    )

    ner = None
    if orchestrator and getattr(orchestrator, "ner", None) is not None:
        ner = orchestrator.ner
    else:
        ner = get_cached_slot_ner()

    if ner is None or getattr(ner, "mock_mode", False) is True:
        return {}

    found: Dict[str, List[str]] = {}
    try:
        raw_ents = ner.extract_entities(text)
        repair_cfg = get_inference_config().get("span_repair", {})
        pp = postprocess_extraction(
            text,
            raw_ents,
            mode="chat",
            repair=True,
            repair_config=repair_cfg,
            apply_confidence_floor=True,
            min_confidence=conf_threshold,
            multi_vote_bypass=2,
            inject_modalities=False,
            apply_concomitant_rule=False,
            filter_negation=True,
            sanitize_slots=False,
            preserve_case=False,
        )
        for slot_k, vals in pp.dimensions.items():
            for val in vals:
                _append_unique(found, slot_k, val)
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
    num_predict = int(cfg.get("num_predict", min(max_np, max(base_np, word_count * per_word))))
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
            "keep_alive": "10m",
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
                aligned = tagger.align_entity_offsets(user_utterance, {"text": v_str, "label": slot_k.upper()})
                if aligned is None:
                    return
                s_i, e_i = aligned.start, aligned.end
            matched_sub = user_utterance[s_i:e_i]
            if is_span_negated(user_utterance, matched_sub, span_start=s_i, span_end=e_i):
                return
            _append_unique(found, slot_k, matched_sub)

        if isinstance(parsed.get("entities"), list):
            for ent in parsed["entities"]:
                if not isinstance(ent, dict) or bool(ent.get("negated", False)):
                    continue
                slot_k = dim_to_slot.get(str(ent.get("dimension") or "").strip().upper())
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


def sanitize_extracted_slots(slots: Dict[str, List[str]]) -> Dict[str, List[str]]:
    """Clean, deduplicate, and resolve cross-dimension conflicts in extracted symptom slots.

    Delegates directly to `src.models.postprocess.sanitize_dimension_slots`.
    """
    return sanitize_dimension_slots(slots, preserve_case=False)


def extract_all_slots_with_result(
    user_utterance: str,
    current_state: Optional[IntakeState] = None,
    orchestrator: Optional[Any] = None,
    api_base: str = "http://127.0.0.1:11434",
    model_name: str = "llama3:8b",
    mock_mode: bool = False,
    is_llm_online: bool = False,
) -> PostprocessResult:
    """Execute the 3-tier extraction pipeline and return full PostprocessResult (slots, negated, entities)."""
    combined_entities: List[Dict[str, Any]] = []

    # Tier 1: Fast YAML heuristic (<1ms)
    t1 = extract_slots_heuristic(user_utterance, current_state=current_state)
    combined_entities.extend(slots_to_entities(user_utterance, t1, origin="rule", default_confidence=0.65))

    # Tier 2: Bio_ClinicalBERT NER (~0.5-1.5s)
    if not mock_mode:
        t2 = extract_slots_clinicalbert(user_utterance, orchestrator=orchestrator)
        combined_entities.extend(slots_to_entities(user_utterance, t2, origin="encoder", default_confidence=0.60))

    # Tier 3: LLaMA 3 zero-shot JSON extraction (~2-4s)
    if not mock_mode and is_llm_online:
        t3 = extract_slots_llm(
            user_utterance,
            api_base=api_base,
            model_name=model_name,
            current_state=current_state,
        )
        combined_entities.extend(slots_to_entities(user_utterance, t3, origin="llm", default_confidence=0.85))

    chat_cfg = get_inference_config().get("chat_postprocess", {})
    return postprocess_extraction(
        user_utterance,
        combined_entities,
        mode="chat",
        repair=bool(chat_cfg.get("repair", True)),
        apply_confidence_floor=bool(chat_cfg.get("apply_confidence_floor", True)),
        inject_modalities=bool(chat_cfg.get("inject_modalities", True)),
        apply_concomitant_rule=bool(chat_cfg.get("apply_concomitant_rule", True)),
        filter_negation=True,
        sanitize_slots=True,
        preserve_case=False,
    )


def extract_all_slots(
    user_utterance: str,
    current_state: Optional[IntakeState] = None,
    orchestrator: Optional[Any] = None,
    api_base: str = "http://127.0.0.1:11434",
    model_name: str = "llama3:8b",
    mock_mode: bool = False,
    is_llm_online: bool = False,
) -> Dict[str, List[str]]:
    """Execute the 3-tier extraction pipeline and return normalized post-processed slots."""
    return extract_all_slots_with_result(
        user_utterance=user_utterance,
        current_state=current_state,
        orchestrator=orchestrator,
        api_base=api_base,
        model_name=model_name,
        mock_mode=mock_mode,
        is_llm_online=is_llm_online,
    ).dimensions
