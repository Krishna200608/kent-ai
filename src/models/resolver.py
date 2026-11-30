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
from typing import Any, Dict, List, Optional

from src.config import get_generation_config, get_inference_config
from src.data.bio_tagger import BIOTagger
from src.models.postprocess import (
    enforce_boundary_invariant,
    postprocess_extraction,
)
from src.models.resolver_prompts import (
    RESOLVER_JSON_SCHEMA,
    RESOLVER_SYSTEM_PROMPT,
    RESOLVER_USER_PROMPT,
)
from src.models.span_rules import _spans_match_or_contain
from src.models.symptom_profile import (
    SymptomProfile,
    _refine_compound_llm_entities,
)
from src.models.text_rules import (
    extract_first_sentence,
    find_insight_spans,
    is_span_negated,
    split_clinical_clauses,
)

logger = logging.getLogger("symptom_resolver")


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
        self.health_check_timeout_seconds: float = float(gen_cfg.get("health_check_timeout_seconds", 2.0))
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
                "keep_alive": "10m",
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
                except Exception as err:
                    logger.debug("Regex JSON recovery failed for resolver output: %s", err)
            return {}

    def _mock_resolve(self, transcript: str, raw_entities: Optional[List[Dict[str, Any]]] = None) -> SymptomProfile:
        """Rule-based clause- and offset-aware resolution via shared postprocess."""
        pp = postprocess_extraction(transcript, raw_entities or [], mode="arbitrate")
        dims = pp.dimensions
        return SymptomProfile(
            chief_complaint=extract_first_sentence(transcript) if transcript else "",
            location=list(dims.get("location", [])),
            sensation=list(dims.get("sensation", [])),
            modality_agg=list(dims.get("modality_agg", [])),
            modality_amel=list(dims.get("modality_amel", [])),
            concomitant=list(dims.get("concomitant", [])),
            temporal=list(dims.get("temporal", [])),
            mental=list(dims.get("mental", [])),
            negated=list(pp.negated),
            raw_entities=list(pp.entities),
        )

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

        # Format compact spans for prompt (strip internal offsets/votes metadata to minimize tokens)
        if raw_entities:
            compact_spans = [
                {
                    "text": str(e.get("text", "")),
                    "label": str(e.get("label", "")),
                }
                for e in raw_entities
                if str(e.get("text", "")).strip()
            ]
            spans_text = json.dumps(compact_spans, separators=(",", ":")) if compact_spans else "None provided."
        else:
            spans_text = "None provided."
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
            aligned = tagger.align_entity_offsets(transcript, {"text": clean_t, "label": label})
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
                dim_raw = str(ent.get("dimension") or ent.get("label") or "").strip().upper()
                slot_name = dim_map.get(dim_raw)
                dim_code = slot_to_code.get(slot_name, dim_raw)
                if not (raw_txt and slot_name):
                    continue
                ver = _verify_span(raw_txt, dim_code)
                if ver is None:
                    continue
                in_insight = bool(ent.get("insight", False)) or any(
                    ins_s <= (ver["start"] or -1) < ins_e for ins_s, ins_e, _ in insight_ranges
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
                    e["start"] == ver["start"] and e["end"] == ver["end"] and e["label"] == dim_code
                    for e in verified_entities
                ):
                    verified_entities.append(ver)

        for neg_txt in _to_list(parsed.get("negated")):
            ver_neg = _verify_span(neg_txt, "NEG")
            if ver_neg is None:
                continue
            in_insight = any(ins_s <= (ver_neg["start"] or -1) < ins_e for ins_s, ins_e, _ in insight_ranges)
            if not in_insight and ver_neg["text"] not in negated_out:
                negated_out.append(ver_neg["text"])

        # Enforce F3 boundary hygiene invariant on LLM-verified entities
        for item in verified_entities:
            item.setdefault("confidence", 0.90)
        cleaned_verified = enforce_boundary_invariant(transcript, verified_entities)

        # Preserve non-negated Stage 1 rule spans and high-confidence/consensus model spans
        # when the LLM omits them, instead of silently dropping Stage 1 recall.
        min_conf_floor = float(get_inference_config().get("min_confidence", 0.38))
        negated_lows = {n.strip().lower() for n in negated_out if n.strip()}
        trusted_stage1: List[Dict[str, Any]] = []
        for raw_ent in enforce_boundary_invariant(transcript, list(raw_entities)):
            raw_txt = str(raw_ent.get("text", "")).strip()
            if not raw_txt:
                continue
            s_i, e_i = raw_ent.get("start"), raw_ent.get("end")
            in_insight = any(ins_s <= (s_i or -1) < ins_e for ins_s, ins_e, _ in insight_ranges)
            r_low = raw_txt.lower()
            is_llm_negated = (not in_insight) and any(
                r_low == n_low or r_low in n_low or n_low in r_low for n_low in negated_lows
            )
            if is_llm_negated or (
                not in_insight and is_span_negated(transcript, raw_txt, span_start=s_i, span_end=e_i)
            ):
                if not in_insight and raw_txt not in negated_out:
                    negated_out.append(raw_txt)
                continue

            origin_val = str(raw_ent.get("origin", "model") or "model").lower()
            conf_val = float(raw_ent.get("confidence", 0.5) or 0.0)
            votes_val = int(raw_ent.get("votes", 1) or 1)
            is_contested = bool(raw_ent.get("contested", False))
            if origin_val == "rule" or not is_contested or (votes_val >= 2 and conf_val >= max(min_conf_floor, 0.65)):
                trusted_stage1.append(raw_ent)

        combined_entities: List[Dict[str, Any]] = _refine_compound_llm_entities(
            transcript,
            cleaned_verified,
            trusted_stage1,
        )
        for s1_ent in trusted_stage1:
            s1_item = dict(s1_ent)
            s1_lbls = [
                str(lb).upper() for lb in (s1_item.get("labels") or [s1_item.get("label", "")]) if str(lb).strip()
            ]
            if not s1_lbls:
                continue
            s1_item["labels"] = list(dict.fromkeys(s1_lbls))
            s1_item["label"] = s1_item["labels"][0]

            match_idx = -1
            for idx, existing in enumerate(combined_entities):
                if _spans_match_or_contain(existing, s1_item, jaccard_threshold=0.5):
                    match_idx = idx
                    break
            if match_idx == -1:
                combined_entities.append(s1_item)
            else:
                existing = combined_entities[match_idx]
                ex_lbls = [
                    str(lb).upper() for lb in (existing.get("labels") or [existing.get("label", "")]) if str(lb).strip()
                ]
                merged_lbls = list(dict.fromkeys(ex_lbls + s1_item["labels"]))
                ex_toks = len(str(existing.get("text", "")).split())
                s1_toks = len(str(s1_item.get("text", "")).split())
                # Keep richer enclosing phrase if Stage 1 spans strictly more of the same clause (e.g. rule frame)
                ex_s, ex_e = existing.get("start"), existing.get("end")
                s1_s, s1_e = s1_item.get("start"), s1_item.get("end")
                encloses_existing = (
                    None not in (ex_s, ex_e, s1_s, s1_e)
                    and int(s1_s) <= int(ex_s)
                    and int(ex_e) <= int(s1_e)
                    and s1_toks > ex_toks
                    and bool(set(ex_lbls) & set(s1_item["labels"]))
                )
                winner = dict(s1_item if encloses_existing else existing)
                winner["labels"] = merged_lbls
                winner["label"] = merged_lbls[0]
                combined_entities[match_idx] = winner

        pp_final = postprocess_extraction(
            transcript,
            combined_entities,
            mode="arbitrate",
            apply_concomitant_rule=True,
            filter_negation=False,
            sanitize_slots=True,
            preserve_case=True,
        )
        buckets = pp_final.dimensions
        merged_raw_entities = pp_final.active_entities

        return SymptomProfile(
            chief_complaint=str(parsed.get("chief_complaint", "")).strip() or extract_first_sentence(transcript),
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
