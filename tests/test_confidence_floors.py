"""WP3 unit tests: config-driven confidence floors, multi-vote bypass, and contested flags."""

from __future__ import annotations

from typing import Any, Dict, List

from src.config import get_inference_config
from src.models.ensemble import EnsembleNER
from src.models.hybrid_pipeline import HybridPipelineOrchestrator
from src.models.span_repair import filter_entities_by_confidence
from src.pipeline.orchestrator import PipelineOrchestrator


class TestWP3ConfidenceFloorsAndContestedSpans:
    """Verify V5 fixes: paste confidence floor, multi-vote bypass, and visible contested spans."""

    def test_inference_config_loaded_from_model_yaml(self):
        inf_cfg = get_inference_config()
        assert inf_cfg["min_confidence"] == 0.38
        assert inf_cfg["min_votes"] == 1
        assert inf_cfg["multi_vote_bypass"] == 2
        assert "span_repair" in inf_cfg

    def test_paste_path_drops_low_conf_single_vote_but_keeps_multi_vote(self):
        text = "Pain in forehead; I feel anxious and irritable with dizziness."

        class MixedConfNER:
            mock_mode = False

            def extract_entities(self, _text: str) -> List[Dict[str, Any]]:
                return [
                    {
                        "text": "forehead",
                        "label": "LOC",
                        "start": _text.index("forehead"),
                        "end": _text.index("forehead") + 8,
                        "confidence": 0.90,
                        "votes": 2,
                    },
                    {
                        "text": "anxious",
                        "label": "MENT",
                        "start": _text.index("anxious"),
                        "end": _text.index("anxious") + 7,
                        "confidence": 0.25,
                        "votes": 1,
                    },
                    {
                        "text": "irritable",
                        "label": "MENT",
                        "start": _text.index("irritable"),
                        "end": _text.index("irritable") + 9,
                        "confidence": 0.30,
                        "votes": 2,
                    },
                    {
                        "text": "dizziness",
                        "label": "CONC",
                        "start": _text.index("dizziness"),
                        "end": _text.index("dizziness") + 9,
                        "confidence": 0.65,
                        "votes": 1,
                    },
                ]

        orch = PipelineOrchestrator(ner=MixedConfNER(), mock_mode=True)
        profile = orch.extract_profile(text)
        ment_low = [m.lower() for m in profile.mental]
        conc_low = [c.lower() for c in profile.concomitant]

        assert "anxious" not in ment_low
        assert "irritable" in ment_low
        assert "dizziness" in conc_low

    def test_hybrid_keeps_contested_spans_visible_with_flag(self):
        class StubModel:
            mock_mode = True

            def __init__(self, ents: List[Dict[str, Any]]):
                self._ents = ents

            def has_finite_weights(self) -> bool:
                return True

            def extract_entities(self, _text: str) -> List[Dict[str, Any]]:
                return self._ents

        text = "Forehead pain with restlessness and mild palpitations."
        m1_ents = [
            {
                "text": "Forehead",
                "label": "LOC",
                "start": 0,
                "end": 8,
                "confidence": 0.90,
            },
            {
                "text": "restlessness",
                "label": "MENT",
                "start": text.index("restlessness"),
                "end": text.index("restlessness") + 12,
                "confidence": 0.72,
            },
        ]
        m2_ents = [
            {
                "text": "Forehead",
                "label": "LOC",
                "start": 0,
                "end": 8,
                "confidence": 0.88,
            },
            {
                "text": "restlessness",
                "label": "MENT",
                "start": text.index("restlessness"),
                "end": text.index("restlessness") + 12,
                "confidence": 0.68,
            },
            {
                "text": "palpitations",
                "label": "CONC",
                "start": text.index("palpitations"),
                "end": text.index("palpitations") + 12,
                "confidence": 0.22,
            },
        ]
        ens = EnsembleNER(
            models={"m1": StubModel(m1_ents), "m2": StubModel(m2_ents)},
            weights={"m1": 0.75, "m2": 0.25},
            mock_mode=True,
        )
        hybrid = HybridPipelineOrchestrator(ensemble=ens, mock_mode=True)
        profile = hybrid.extract_profile(text)

        assert "restlessness" in [m.lower() for m in profile.mental]
        assert "palpitations" in [c.lower() for c in profile.concomitant]
        contested_flags = {
            e["text"].lower(): e.get("contested") for e in profile.raw_entities
        }
        assert contested_flags["restlessness"] is False
        assert contested_flags["palpitations"] is True

        # Direct helper test
        filtered = filter_entities_by_confidence(
            [
                {"text": "a", "confidence": 0.30, "votes": 1},
                {"text": "b", "confidence": 0.30, "votes": 2},
                {"text": "c", "confidence": 0.40, "votes": 1},
            ],
            min_confidence=0.38,
            multi_vote_bypass=2,
        )
        assert [x["text"] for x in filtered] == ["b", "c"]
