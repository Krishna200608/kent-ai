"""Multi-tier clinical slot extraction pipeline for Kent-AI (Phase 6).

3-Tier Architecture:
    Tier 1 (fast, <1ms):    YAML-backed regex heuristic (src/models/heuristic_rules.py)
    Tier 2 (primary, ~0.5-1.5s): Fine-tuned Bio_ClinicalBERT NER (when weights available)
    Tier 3 (LLM, ~2-4s):   LLaMA 3 structured JSON slot extraction
"""

from __future__ import annotations

from functools import lru_cache
import json
import logging
from typing import Any, Dict, List, Optional
import urllib.error
import urllib.request

from src.chatbot.prompts import RESOLVER_JSON_SCHEMA, RESOLVER_SYSTEM_PROMPT
from src.chatbot.state_machine import IntakeState
from src.config import get_extraction_vocabulary, get_inference_config, get_project_root
from src.data.bio_tagger import BIOTagger
from src.models.heuristic_rules import (
    _append_unique,
    _excluded_intervals_for_dim,
    _is_ambiguous_loc_without_physical_context,
    _is_external_non_bodily_sensation,
    _is_in_excluded_interval,
    _load_generate_button_config,
    _load_llm_extraction_config,
    _load_vocab,
    extract_slots_heuristic,
    get_min_dimensions_to_unlock,
    load_dimension_patterns,
    load_generate_button_config,
    load_idiom_exclusions,
    load_lexicons,
    load_llm_extraction_config,
    load_tier2_ner_config,
    load_vocab,
)
from src.models.postprocess import (
    PostprocessResult,
    _content_token_set,
    postprocess_extraction,
    sanitize_dimension_slots,
    slots_to_entities,
)
from src.models.text_rules import is_span_negated

logger = logging.getLogger("slot_extractor")

# Minimum word count in a patient utterance to justify ClinicalBERT inference.
_MIN_WORDS_FOR_BERT = 2

# Minimum word count in a patient utterance to justify LLaMA slot extraction call.
_MIN_WORDS_FOR_LLM_EXTRACTION = 4

__all__ = [
    "load_vocab",
    "_load_vocab",
    "load_llm_extraction_config",
    "_load_llm_extraction_config",
    "load_generate_button_config",
    "_load_generate_button_config",
    "load_tier2_ner_config",
    "load_idiom_exclusions",
    "load_dimension_patterns",
    "load_lexicons",
    "get_extraction_vocabulary",
    "get_cached_slot_ner",
    "get_min_dimensions_to_unlock",
    "_append_unique",
    "_excluded_intervals_for_dim",
    "_is_in_excluded_interval",
    "_is_ambiguous_loc_without_physical_context",
    "_is_external_non_bodily_sensation",
    "extract_slots_heuristic",
    "extract_slots_clinicalbert",
    "extract_slots_llm",
    "sanitize_extracted_slots",
    "extract_all_slots_with_result",
    "extract_all_slots",
    "_content_token_set",
]


@lru_cache(maxsize=1)
def get_cached_slot_ner() -> Optional[Any]:
    """Return a singleton fine-tuned NER encoder (prefers healthy BioLinkBERT) or None."""
    try:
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
