"""WP7 unit tests: LLM timeout/token config, schema fallback, span verification, extraction_mode."""

from __future__ import annotations

import json
import urllib.error
from typing import Any, Dict

from src.chatbot.prompts import RESOLVER_JSON_SCHEMA, RESOLVER_SYSTEM_PROMPT
from src.chatbot.slot_extractor import extract_slots_llm, load_llm_extraction_config
from src.config import get_generation_config
from src.models.case import ClinicalCase
from src.models.resolver import SymptomResolver
from src.pipeline.orchestrator import PipelineOrchestrator


class TestWP7LLNHardeningAndVerification:
    """Verify V6, V7, and V13 fixes offline via stubbed HTTP transport."""

    def test_resolver_config_defaults_and_health_check(self, monkeypatch):
        gen_cfg = get_generation_config().get("generation", {})
        expected_timeout = float(gen_cfg.get("timeout_seconds", 45.0))
        expected_health_timeout = float(gen_cfg.get("health_check_timeout_seconds", 2.0))
        expected_num_predict = int(gen_cfg.get("num_predict", 1024))

        resolver = SymptomResolver(mock_mode=False)
        assert resolver.timeout_seconds == expected_timeout
        assert resolver.timeout_seconds >= 45.0
        assert resolver.health_check_timeout_seconds == expected_health_timeout
        assert resolver.num_predict == expected_num_predict

        captured_timeouts: list[float] = []

        class FailingOpener:
            def open(self, req, timeout=None):
                captured_timeouts.append(float(timeout))
                raise OSError("connection refused")

        monkeypatch.setattr("urllib.request.build_opener", lambda *args: FailingOpener())
        assert resolver.check_health() is False
        assert captured_timeouts == [2.0]

    def test_resolver_prompt_has_definitions_examples_and_inability_rules(self):
        prompt_low = RESOLVER_SYSTEM_PROMPT.lower()
        for tok in ("loc", "sen", "mod_agg", "mod_amel", "conc", "temp", "ment"):
            assert tok in prompt_low
        assert "verbatim" in prompt_low
        assert "can't" in prompt_low
        assert "inability" in prompt_low
        assert "insight" in prompt_low
        assert "example 1" in prompt_low and "example 3" in prompt_low
        assert "entities" in RESOLVER_JSON_SCHEMA["properties"]

    def test_resolver_falls_back_from_schema_http400_to_json_and_verifies_spans(self, monkeypatch):
        resolver = SymptomResolver(mock_mode=False)
        formats_sent: list[Any] = []

        transcript = (
            "I can't tolerate strangers and I felt someone standing behind me "
            "even though I knew nobody was there. Hallucination excluded."
        )
        llm_payload = {
            "chief_complaint": "anxiety with paranoia",
            "entities": [
                {
                    "text": "strangers",
                    "dimension": "MOD_AGG",
                    "negated": False,
                    "insight": False,
                },
                {
                    "text": "someone standing behind me",
                    "dimension": "MENT",
                    "negated": False,
                    "insight": False,
                },
                {
                    "text": "nobody was there",
                    "dimension": "MENT",
                    "negated": True,
                    "insight": True,
                },
                {
                    "text": "phantom chest tightness never said",
                    "dimension": "SEN",
                    "negated": False,
                    "insight": False,
                },
            ],
            "negated": ["invented denial"],
        }

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"response": json.dumps(llm_payload)}).encode("utf-8")

        class SchemaFallbackOpener:
            def open(self, req, timeout=None):
                body = json.loads(req.data.decode("utf-8"))
                formats_sent.append(body["format"])
                assert timeout == resolver.timeout_seconds
                assert body["options"]["num_predict"] == resolver.num_predict
                if isinstance(body["format"], dict):
                    raise urllib.error.HTTPError(req.full_url, 400, "unsupported format schema", {}, None)
                return Resp()

        monkeypatch.setattr("urllib.request.build_opener", lambda *args: SchemaFallbackOpener())
        profile = resolver.resolve(transcript, raw_entities=[])

        assert isinstance(formats_sent[0], dict)
        assert formats_sent[1] == "json"
        assert profile.extraction_mode == "llm"
        assert "strangers" in profile.modality_agg
        assert "someone standing behind me" in profile.mental
        assert "nobody was there" in profile.mental
        # Unverified hallucinated strings must be dropped
        assert not profile.sensation
        assert profile.negated == []
        # Exact character offsets precomputed
        verified = [e for e in profile.raw_entities if e.get("origin") == "llm"]
        assert any(e["text"] == "strangers" and transcript[e["start"] : e["end"]] == "strangers" for e in verified)

    def test_extract_slots_llm_scales_num_predict_and_verifies_spans(self, monkeypatch):
        utterance = " ".join(["word"] * 120) + " throbbing pain in forehead and no nausea"
        seen_options: Dict[str, Any] = {}

        class ChatResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "entities": [
                                        {
                                            "text": "throbbing pain",
                                            "dimension": "SEN",
                                            "negated": False,
                                            "insight": False,
                                        },
                                        {
                                            "text": "hallucinated vertigo",
                                            "dimension": "CONC",
                                            "negated": False,
                                            "insight": False,
                                        },
                                    ],
                                    "location": ["forehead"],
                                    "concomitant": ["nausea"],
                                }
                            )
                        }
                    }
                ).encode("utf-8")

        class ChatOpener:
            def open(self, req, timeout=None):
                body = json.loads(req.data.decode("utf-8"))
                seen_options["timeout"] = timeout
                seen_options["num_predict"] = body["options"]["num_predict"]
                return ChatResp()

        monkeypatch.setattr("urllib.request.build_opener", lambda *args: ChatOpener())
        slots = extract_slots_llm(utterance, api_base="http://127.0.0.1:11434", model_name="llama3:8b")

        expected_chat_timeout = float(load_llm_extraction_config().get("timeout_seconds", 45.0))
        assert seen_options["timeout"] == expected_chat_timeout
        assert seen_options["timeout"] >= 45.0
        assert seen_options["num_predict"] >= 256
        assert "throbbing pain" in slots.get("sensation", [])
        assert "forehead" in slots.get("location", [])
        # Unverified & negated entries excluded
        assert "hallucinated vertigo" not in slots.get("concomitant", [])
        assert "nausea" not in slots.get("concomitant", [])

    def test_orchestrator_sets_extraction_mode_on_fallback_and_persists_on_case(self, monkeypatch):
        class RealLookingNER:
            mock_mode = False

            def extract_entities(self, text: str):
                s = text.index("anxiety")
                return [
                    {
                        "text": "anxiety",
                        "label": "MENT",
                        "start": s,
                        "end": s + 7,
                        "confidence": 0.9,
                    }
                ]

        resolver = SymptomResolver(mock_mode=False)

        class OfflineOpener:
            def open(self, req, timeout=None):
                raise OSError("offline")

        monkeypatch.setattr("urllib.request.build_opener", lambda *args: OfflineOpener())
        orch = PipelineOrchestrator(ner=RealLookingNER(), resolver=resolver, mock_mode=False)
        prof = orch.extract_profile("I have severe anxiety every evening.")
        assert prof.extraction_mode == "encoder_only"

        case = ClinicalCase(case_id="MODE-001")
        case.replace_text_extracted_items(
            {"mental": [{"text": "anxiety", "confidence": 0.9, "start": 14, "end": 21}]},
            source="paste",
            extraction_mode=prof.extraction_mode,
        )
        assert case.extraction_meta["extraction_mode"] == "encoder_only"
