"""LLaMA 3 post-processor resolving negation, coreference, and assembling 7-dim JSON (Phase 4).

This module ingests messy clinical transcripts and raw NER entity spans, and uses LLaMA 3
(via local Ollama) or deterministic heuristics to resolve:
1. Negation detection (identifying symptoms denied by patient)
2. Coreference resolution (linking pronouns/references to clinical anchors)
3. 7-dimension structuring (Location, Sensation, Modality Agg, Modality Amel, Concomitant, Temporal, Mental)
4. Semantic query generation for dense retrieval in ChromaDB.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from src.chatbot.prompts import (
    RESOLVER_JSON_SCHEMA,
    RESOLVER_SYSTEM_PROMPT,
    RESOLVER_USER_PROMPT,
)
from src.config import get_chromadb_config, get_generation_config
from src.data.bio_tagger import BIOTagger
from src.models.text_rules import (
    extract_first_sentence,
    find_insight_spans,
    find_negated_phrases,
    is_span_negated,
)
from src.search.query_normalizer import (
    is_valid_query_span,
    load_rubric_phrase_map,
    normalize_query_phrase,
)

logger = logging.getLogger("symptom_resolver")


@dataclass
class SymptomProfile:
    """Structured 7-dimensional clinical symptom profile."""

    chief_complaint: str = ""
    location: List[str] = field(default_factory=list)
    sensation: List[str] = field(default_factory=list)
    modality_agg: List[str] = field(default_factory=list)
    modality_amel: List[str] = field(default_factory=list)
    concomitant: List[str] = field(default_factory=list)
    temporal: List[str] = field(default_factory=list)
    mental: List[str] = field(default_factory=list)
    negated: List[str] = field(default_factory=list)
    raw_entities: List[Dict[str, Any]] = field(default_factory=list)
    extraction_mode: str = "mock"

    def to_dict(self) -> Dict[str, Any]:
        """Convert profile to serializable dictionary."""
        return asdict(self)

    def get_search_queries(self) -> List[str]:
        """Generate normalized, deduplicated, priority-ordered queries for ChromaDB search.

        Deterministic priority order:
            mental > modality-linked mental > time-linked > physical
        Skips spans ending in function words or invalid <2-token noise fragments,
        normalizes colloquial speech via ``src.search.query_normalizer``, and caps at
        ``search.max_queries`` (default 24).
        """
        norm_cfg = load_rubric_phrase_map()
        search_cfg = get_chromadb_config().get("search", {}) or {}
        max_queries = int(search_cfg.get("max_queries", 24))

        def _prep(items: List[str]) -> List[str]:
            out: List[str] = []
            for raw in items:
                if not is_valid_query_span(raw, norm_cfg):
                    continue
                norm = normalize_query_phrase(raw, norm_cfg)
                if norm and norm not in out:
                    out.append(norm)
            return out

        locs = _prep(self.location)
        sens_list = _prep(self.sensation)
        loc = " ".join(locs)
        sens = " ".join(sens_list)
        aggs = _prep(self.modality_agg)
        amels = _prep(self.modality_amel)
        times = _prep(self.temporal)
        mentals = _prep(self.mental)
        concs = _prep(self.concomitant)

        mental_queries: List[str] = []
        modality_mental_queries: List[str] = []
        time_linked_queries: List[str] = []
        physical_queries: List[str] = []

        # 1. Mental (highest repertorization priority)
        for m in mentals:
            mental_queries.append(f"mind {m}")

        # 2. Modality-linked mental
        for m in mentals:
            for a in aggs:
                modality_mental_queries.append(f"mind {m} worse from {a}")
            for b in amels:
                modality_mental_queries.append(f"mind {m} better from {b}")

        # 3. Time-linked (mental + physical temporal)
        for t in times:
            if loc or sens:
                time_linked_queries.append(f"{loc} {sens} {t}".strip())
            else:
                time_linked_queries.append(t)
        for m in mentals:
            for t in times:
                time_linked_queries.append(f"mind {m} {t}")

        # 4. Physical (location + sensation + physical modalities + concomitants)
        if loc and sens:
            physical_queries.append(f"{loc} {sens}".strip())
        elif loc:
            physical_queries.append(loc)
        elif sens:
            physical_queries.append(sens)

        for a in aggs:
            q = (
                f"{loc} {sens} worse from {a}".strip()
                if (loc or sens)
                else f"worse from {a}"
            )
            physical_queries.append(q)

        for b in amels:
            q = (
                f"{loc} {sens} better from {b}".strip()
                if (loc or sens)
                else f"better from {b}"
            )
            physical_queries.append(q)

        for c in concs:
            q = f"{loc} with {c}".strip() if loc else c
            physical_queries.append(q)

        ordered_candidates = (
            mental_queries
            + modality_mental_queries
            + time_linked_queries
            + physical_queries
        )

        if not ordered_candidates and self.chief_complaint:
            cc_norm = normalize_query_phrase(self.chief_complaint, norm_cfg)
            if cc_norm:
                ordered_candidates.append(cc_norm)

        # Deduplicate while preserving priority order and enforce max_queries cap
        seen: set[str] = set()
        unique_queries: List[str] = []
        for q in ordered_candidates:
            cleaned = " ".join(q.split())
            if not cleaned:
                continue
            key = cleaned.lower()
            if key not in seen:
                seen.add(key)
                unique_queries.append(cleaned)
                if len(unique_queries) >= max_queries:
                    break

        return unique_queries


class SymptomResolver:
    """Takes ClinicalBERT entity spans and dialogue transcript to produce clean symptom profiles."""

    def __init__(
        self,
        model_name: Optional[str] = None,
        api_base: Optional[str] = None,
        temperature: float = 0.1,
        mock_mode: bool = False,
    ) -> None:
        cfg = get_generation_config()
        gen_cfg = cfg.get("generation", {})

        self.model_name = model_name or gen_cfg.get("model", "llama3:8b")
        self.api_base = api_base or gen_cfg.get("api_base", "http://127.0.0.1:11434")
        self.temperature = temperature
        self.mock_mode = mock_mode
        self.timeout_seconds: float = float(gen_cfg.get("timeout_seconds", 45.0))
        self.health_check_timeout_seconds: float = float(
            gen_cfg.get("health_check_timeout_seconds", 2.0)
        )
        self.num_predict: int = int(gen_cfg.get("num_predict", 1024))
        self._ollama_available: Optional[bool] = None
        self._ollama_failed_at: Optional[float] = None
        self._retry_cooldown_seconds: float = 30.0
        self.last_call_used_llm: bool = False

    def reset_connection_state(self) -> None:
        """Clear cached Ollama reachability state so the next call retries immediately."""
        self._ollama_available = None
        self._ollama_failed_at = None

    def check_health(self) -> bool:
        """Run a short (2s default) connect/health probe against Ollama /api/tags."""
        url = f"{self.api_base.rstrip('/')}/api/tags"
        req = urllib.request.Request(url, method="GET")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=self.health_check_timeout_seconds) as resp:
                ok = int(getattr(resp, "status", 200)) == 200
                self._ollama_available = ok
                if ok:
                    self._ollama_failed_at = None
                return ok
        except Exception:
            self._ollama_available = False
            self._ollama_failed_at = time.monotonic()
            return False

    def _call_ollama(self, prompt: str) -> str:
        """Call Ollama /api/generate with JSON schema fallback to 'json' and cooldown retry."""
        if self._ollama_available is False and self._ollama_failed_at is not None:
            elapsed = time.monotonic() - self._ollama_failed_at
            if elapsed < self._retry_cooldown_seconds:
                return ""

        url = f"{self.api_base.rstrip('/')}/api/generate"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def _post(fmt: Any) -> str:
            payload = {
                "model": self.model_name,
                "system": RESOLVER_SYSTEM_PROMPT,
                "prompt": prompt,
                "format": fmt,
                "stream": False,
                "options": {
                    "temperature": self.temperature,
                    "top_p": 0.9,
                    "num_predict": self.num_predict,
                },
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req, timeout=self.timeout_seconds) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self._ollama_available = True
                self._ollama_failed_at = None
                return data.get("response", "")

        try:
            return _post(RESOLVER_JSON_SCHEMA)
        except urllib.error.HTTPError as http_err:
            # Older Ollama versions reject JSON-schema dicts with HTTP 400 -> retry plain 'json'
            if getattr(http_err, "code", 0) in (400, 422):
                try:
                    return _post("json")
                except Exception as retry_err:
                    logger.warning(
                        "Ollama fallback format='json' failed at %s: %s.",
                        self.api_base,
                        retry_err,
                    )
            else:
                logger.warning("Ollama HTTP error at %s: %s.", self.api_base, http_err)
            self._ollama_available = False
            self._ollama_failed_at = time.monotonic()
            return ""
        except Exception as err:
            if self._ollama_available is None:
                logger.warning(
                    "Ollama unreachable at %s: %s. Using rule-based fallback.",
                    self.api_base,
                    err,
                )
            self._ollama_available = False
            self._ollama_failed_at = time.monotonic()
            return ""

    def _parse_response(self, response_text: str) -> Dict[str, Any]:
        """Safely parse LLM output into a dictionary."""
        if not response_text:
            return {}

        cleaned = response_text.strip()
        # Remove potential markdown code blocks
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
            cleaned = re.sub(r"\s*```$", "", cleaned)

        try:
            return json.loads(cleaned)
        except json.JSONDecodeError as e:
            logger.warning("Failed to decode JSON from resolver output: %s", e)
            # Try to find JSON block via regex
            match = re.search(r"(\{.*\})", cleaned, re.DOTALL)
            if match:
                try:
                    return json.loads(match.group(1))
                except Exception:
                    pass
            return {}

    def _mock_resolve(
        self, transcript: str, raw_entities: Optional[List[Dict[str, Any]]] = None
    ) -> SymptomProfile:
        """Rule-based clause- and offset-aware resolution for testing and fallback."""
        profile = SymptomProfile(
            chief_complaint=extract_first_sentence(transcript) if transcript else "",
            raw_entities=raw_entities or [],
        )

        negated_phrases = set(find_negated_phrases(transcript))

        if raw_entities:
            for ent in raw_entities:
                text = ent.get("text", "").strip()
                labels = [
                    str(lb).strip().upper()
                    for lb in (ent.get("labels") or [ent.get("label", "")])
                    if str(lb).strip()
                ]
                if not text or not labels:
                    continue

                is_neg = is_span_negated(
                    transcript,
                    text,
                    span_start=ent.get("start"),
                    span_end=ent.get("end"),
                )
                if not is_neg and ent.get("start") is None and negated_phrases:
                    low = text.lower()
                    is_neg = any(neg in low or low in neg for neg in negated_phrases)

                if is_neg:
                    if text not in profile.negated:
                        profile.negated.append(text)
                    continue

                for label in labels:
                    if label == "LOC" and text not in profile.location:
                        profile.location.append(text)
                    elif label == "SEN" and text not in profile.sensation:
                        profile.sensation.append(text)
                    elif label == "MOD_AGG" and text not in profile.modality_agg:
                        profile.modality_agg.append(text)
                    elif label == "MOD_AMEL" and text not in profile.modality_amel:
                        profile.modality_amel.append(text)
                    elif label == "CONC" and text not in profile.concomitant:
                        profile.concomitant.append(text)
                    elif label == "TEMP" and text not in profile.temporal:
                        profile.temporal.append(text)
                    elif label == "MENT" and text not in profile.mental:
                        profile.mental.append(text)

        return profile

    def resolve(
        self,
        transcript: str,
        raw_entities: Optional[List[Dict[str, Any]]] = None,
    ) -> SymptomProfile:
        """Produce structured 7-dimension symptom dictionary from transcript and entities.

        Args:
            transcript: Full patient intake narrative or dialogue turns.
            raw_entities: Optional list of entity dicts with keys 'text', 'label', 'start', 'end'.

        Returns:
            Structured SymptomProfile object with resolved dimensions and search queries.
        """
        raw_entities = raw_entities or []
        self.last_call_used_llm = False

        if self.mock_mode:
            return self._mock_resolve(transcript, raw_entities)

        # Format spans for prompt
        spans_text = (
            json.dumps(raw_entities, indent=2) if raw_entities else "None provided."
        )
        user_prompt = RESOLVER_USER_PROMPT.format(
            transcript=transcript,
            spans=spans_text,
        )

        response_text = self._call_ollama(user_prompt)
        parsed = self._parse_response(response_text)

        if not parsed:
            logger.debug("Falling back to deterministic rule-based resolution.")
            fb_profile = self._mock_resolve(transcript, raw_entities)
            fb_profile.extraction_mode = "heuristic_fallback"
            return fb_profile

        self.last_call_used_llm = True

        def _to_list(val: Any) -> List[str]:
            if isinstance(val, list):
                return [str(v).strip() for v in val if str(v).strip()]
            if isinstance(val, str) and val.strip():
                return [val.strip()]
            return []

        tagger = BIOTagger(allow_unknown_labels=True)
        insight_ranges = find_insight_spans(transcript)

        def _verify_span(raw_txt: str, label: str) -> Optional[Dict[str, Any]]:
            clean_t = str(raw_txt).strip()
            if not clean_t:
                return None
            if not transcript:
                return {
                    "text": clean_t,
                    "label": label,
                    "start": None,
                    "end": None,
                    "unverified": False,
                }
            idx = transcript.find(clean_t)
            if idx == -1:
                idx = transcript.lower().find(clean_t.lower())
            if idx != -1:
                end = idx + len(clean_t)
                return {
                    "text": transcript[idx:end],
                    "label": label,
                    "start": idx,
                    "end": end,
                    "origin": "llm",
                    "unverified": False,
                }
            aligned = tagger.align_entity_offsets(
                transcript, {"text": clean_t, "label": label}
            )
            if aligned is not None:
                return {
                    "text": transcript[aligned.start : aligned.end],
                    "label": label,
                    "start": aligned.start,
                    "end": aligned.end,
                    "origin": "llm",
                    "unverified": False,
                }
            return None

        dim_map = {
            "LOC": "location",
            "LOCATION": "location",
            "SEN": "sensation",
            "SENSATION": "sensation",
            "MOD_AGG": "modality_agg",
            "MODALITY_AGG": "modality_agg",
            "MOD_AMEL": "modality_amel",
            "MODALITY_AMEL": "modality_amel",
            "CONC": "concomitant",
            "CONCOMITANT": "concomitant",
            "TEMP": "temporal",
            "TEMPORAL": "temporal",
            "MENT": "mental",
            "MENTAL": "mental",
        }
        code_to_slot = {
            "LOC": "location",
            "SEN": "sensation",
            "MOD_AGG": "modality_agg",
            "MOD_AMEL": "modality_amel",
            "CONC": "concomitant",
            "TEMP": "temporal",
            "MENT": "mental",
        }
        slot_to_code = {v: k for k, v in code_to_slot.items()}

        buckets: Dict[str, List[str]] = {k: [] for k in code_to_slot.values()}
        negated_out: List[str] = []
        verified_entities: List[Dict[str, Any]] = []

        def _append_slot(slot_name: str, val: str) -> None:
            if val not in buckets[slot_name]:
                buckets[slot_name].append(val)

        # 1. Process new structured entities: [{text, dimension, negated, insight}]
        structured_ents = parsed.get("entities")
        if isinstance(structured_ents, list):
            for ent in structured_ents:
                if not isinstance(ent, dict):
                    continue
                raw_txt = str(ent.get("text", "")).strip()
                dim_raw = (
                    str(ent.get("dimension") or ent.get("label") or "").strip().upper()
                )
                slot_name = dim_map.get(dim_raw)
                dim_code = slot_to_code.get(slot_name, dim_raw)
                if not (raw_txt and slot_name):
                    continue
                ver = _verify_span(raw_txt, dim_code)
                if ver is None:
                    continue
                in_insight = bool(ent.get("insight", False)) or any(
                    ins_s <= (ver["start"] or -1) < ins_e
                    for ins_s, ins_e, _ in insight_ranges
                )
                is_neg = bool(ent.get("negated", False)) and not in_insight
                if is_neg:
                    if ver["text"] not in negated_out:
                        negated_out.append(ver["text"])
                else:
                    _append_slot(slot_name, ver["text"])
                    verified_entities.append(ver)

        # 2. Process legacy dimension arrays and negated list with transcript verification
        for slot_name, dim_code in slot_to_code.items():
            for raw_txt in _to_list(parsed.get(slot_name)):
                ver = _verify_span(raw_txt, dim_code)
                if ver is None:
                    continue
                if is_span_negated(
                    transcript,
                    ver["text"],
                    span_start=ver["start"],
                    span_end=ver["end"],
                ):
                    if ver["text"] not in negated_out:
                        negated_out.append(ver["text"])
                    continue
                _append_slot(slot_name, ver["text"])
                if not any(
                    e["start"] == ver["start"]
                    and e["end"] == ver["end"]
                    and e["label"] == dim_code
                    for e in verified_entities
                ):
                    verified_entities.append(ver)

        for neg_txt in _to_list(parsed.get("negated")):
            ver_neg = _verify_span(neg_txt, "NEG")
            if ver_neg is None:
                continue
            in_insight = any(
                ins_s <= (ver_neg["start"] or -1) < ins_e
                for ins_s, ins_e, _ in insight_ranges
            )
            if not in_insight and ver_neg["text"] not in negated_out:
                negated_out.append(ver_neg["text"])

        # Enforce mind-only CONC -> MENT consistency when no LOC/SEN was extracted
        if (
            not buckets["location"]
            and not buckets["sensation"]
            and buckets["concomitant"]
        ):
            for c_val in buckets["concomitant"]:
                _append_slot("mental", c_val)
            buckets["concomitant"] = []

        merged_raw_entities = list(raw_entities)
        for ver in verified_entities:
            if not any(
                e.get("start") == ver["start"]
                and e.get("end") == ver["end"]
                and e.get("label") == ver["label"]
                for e in merged_raw_entities
            ):
                merged_raw_entities.append(ver)

        return SymptomProfile(
            chief_complaint=str(parsed.get("chief_complaint", "")).strip()
            or extract_first_sentence(transcript),
            location=buckets["location"],
            sensation=buckets["sensation"],
            modality_agg=buckets["modality_agg"],
            modality_amel=buckets["modality_amel"],
            concomitant=buckets["concomitant"],
            temporal=buckets["temporal"],
            mental=buckets["mental"],
            negated=negated_out,
            raw_entities=merged_raw_entities,
            extraction_mode="llm",
        )
