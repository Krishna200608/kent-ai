"""Phase 27 robustness tests: Stage 2 LLM+Stage 1 merge, enclosed fragment upgrades, and compositional frames."""

from __future__ import annotations

import json
from typing import Any, Dict, List

from src.models.ensemble import EnsembleNER
from src.models.hybrid_pipeline import HybridPipelineOrchestrator
from src.models.modality_rules import extract_modality_and_temporal_spans
from src.models.postprocess import postprocess_extraction
from src.models.resolver import SymptomResolver
from src.models.span_rules import union_model_and_rule_spans


def test_hybrid_arbitration_merges_stage1_rules_with_llm_instead_of_dropping(monkeypatch):
    """When live LLM returns a partial subset, Stage 1 rules & unanimous spans survive while LLM denials stay dropped."""
    narrative = (
        "Since my problems started, I feel very anxious and get irritated easily, "
        "especially when someone interrupts me. No fever."
    )

    class _StubEnsemble(EnsembleNER):
        def __init__(self) -> None:
            self.mock_mode = False
            self.models = {"biolinkbert": object(), "pubmedbert": object()}

        def extract_entities(
            self,
            text: str,
            min_votes: int = 1,
            min_confidence: float = 0.38,
        ) -> List[Dict[str, Any]]:
            return [
                {
                    "text": "anxious",
                    "label": "MENT",
                    "labels": ["MENT"],
                    "start": text.index("anxious"),
                    "end": text.index("anxious") + len("anxious"),
                    "confidence": 0.91,
                    "votes": 2,
                    "total_models": 2,
                    "is_unanimous": True,
                },
                {
                    "text": "fever",
                    "label": "CONC",
                    "labels": ["CONC"],
                    "start": text.index("fever"),
                    "end": text.index("fever") + len("fever"),
                    "confidence": 0.88,
                    "votes": 2,
                    "total_models": 2,
                    "is_unanimous": True,
                },
            ]

    # LLM only notices 'anxious' and 'fever' (negated), omitting 'irritated' and 'especially when someone interrupts me'
    llm_payload = {
        "chief_complaint": "anxiety and irritability",
        "entities": [
            {"text": "anxious", "dimension": "MENT", "negated": False, "insight": False},
            {"text": "fever", "dimension": "CONC", "negated": True, "insight": False},
        ],
        "location": [],
        "sensation": [],
        "modality_agg": [],
        "modality_amel": [],
        "concomitant": [],
        "temporal": [],
        "mental": ["anxious"],
        "negated": ["fever"],
    }

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"response": json.dumps(llm_payload)}).encode("utf-8")

    class _Opener:
        def open(self, req, timeout=None):
            return _Resp()

    monkeypatch.setattr("urllib.request.build_opener", lambda *args: _Opener())

    hybrid = HybridPipelineOrchestrator(
        ensemble=_StubEnsemble(),
        vector_store=object(),
        ranker=object(),
        mock_mode=False,
    )
    profile = hybrid.extract_profile(narrative)

    assert profile.extraction_mode == "llm"
    ment_lows = [m.lower() for m in profile.mental]
    agg_lows = [a.lower() for a in profile.modality_agg]
    assert "anxious" in ment_lows
    assert any("irritated" in m for m in ment_lows)
    assert any("interrupts me" in a for a in agg_lows)
    assert "fever" in [n.lower() for n in profile.negated]
    assert not profile.concomitant
    # Final entities must include LLM + rule origins with valid offsets
    origins = {e.get("origin") for e in profile.raw_entities}
    assert "llm" in origins
    assert "rule" in origins


def test_union_upgrades_short_enclosed_model_fragments():
    """Enclosing compositional clause rules upgrade <=2-token fragment predictions like 'mistakes' or 'remarks'."""
    text = "I often feel hurt by small remarks and my mind keeps dwelling on past mistakes and unpleasant memories."
    model_spans = [
        {
            "text": "remarks",
            "label": "MENT",
            "labels": ["MENT"],
            "start": text.index("remarks"),
            "end": text.index("remarks") + len("remarks"),
            "confidence": 0.55,
            "votes": 1,
            "origin": "model",
        },
        {
            "text": "mistakes",
            "label": "MENT",
            "labels": ["MENT"],
            "start": text.index("mistakes"),
            "end": text.index("mistakes") + len("mistakes"),
            "confidence": 0.62,
            "votes": 2,
            "origin": "model",
        },
    ]
    pp = postprocess_extraction(text, model_spans, mode="hybrid", filter_negation=False)
    ment_lows = [m.lower() for m in pp.dimensions["mental"]]
    assert "often feel hurt by small remarks" in ment_lows
    assert "keeps dwelling on past mistakes and unpleasant memories" in ment_lows
    assert "remarks" not in ment_lows
    assert "mistakes" not in ment_lows


def test_easily_does_not_suppress_agg_and_amel_context_is_guarded():
    """'easily' must not match relief regex, while preceding amelioration guards 'especially when ...'."""
    agg_text = "I get irritated easily, especially when someone interrupts me."
    agg_spans = extract_modality_and_temporal_spans(agg_text)
    assert any("interrupts me" in s["text"].lower() and "MOD_AGG" in s["labels"] for s in agg_spans)
    assert not any("MOD_AMEL" in s["labels"] for s in agg_spans)

    amel_text = "I feel much better, especially when resting in a quiet room."
    amel_spans = extract_modality_and_temporal_spans(amel_text)
    assert not any("MOD_AGG" in s["labels"] for s in amel_spans)


def test_sleep_difficulty_routes_to_conc_in_physical_case_and_ment_in_mind_only():
    """Sleep trouble remains CONC alongside physical complaints and maps to MENT in mind-only cases."""
    phys_text = "My chest has a tight pain, making it difficult to sleep peacefully."
    phys_pp = postprocess_extraction(phys_text, [], mode="pipeline")
    assert "chest" in [x.lower() for x in phys_pp.dimensions["location"]]
    assert any("difficult to sleep peacefully" in x.lower() for x in phys_pp.dimensions["concomitant"])

    mind_text = "I feel anxious and worried, making it difficult to sleep peacefully."
    mind_pp = postprocess_extraction(mind_text, [], mode="pipeline")
    assert mind_pp.dimensions["concomitant"] == []
    assert any("difficult to sleep peacefully" in x.lower() for x in mind_pp.dimensions["mental"])


def test_resolver_offline_fallback_still_unions_empty_raw_preserving_wp7():
    """Offline SymptomResolver fallback with empty raw_entities leaves location empty on unannotated text."""
    resolver = SymptomResolver(mock_mode=True)
    prof = resolver.resolve("Throbbing temples, no nausea.", raw_entities=[])
    assert prof.location == []


def test_boundary_hygiene_strips_concessive_leading_conjunctions():
    """LLM/rule spans starting with concessive conjunctions ('yet', 'although', 'though') are trimmed cleanly."""
    from src.models.postprocess import enforce_boundary_invariant

    text = "I prefer to stay alone, yet I also feel lonely, although I try to hide these feelings."
    noisy = [
        {
            "text": "yet I also feel lonely",
            "label": "MENT",
            "start": text.index("yet I also feel lonely"),
            "end": text.index("yet I also feel lonely") + len("yet I also feel lonely"),
        },
        {
            "text": "although I try to hide these feelings",
            "label": "MENT",
            "start": text.index("although I try to hide these feelings"),
            "end": text.index("although I try to hide these feelings") + len("although I try to hide these feelings"),
        },
    ]
    cleaned = [e["text"] for e in enforce_boundary_invariant(text, noisy)]
    assert cleaned == ["I also feel lonely", "I try to hide these feelings"]
