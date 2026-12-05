"""Unit and regression tests for Week 3 Ensemble & Hybrid Pipeline (Phase 9/10)."""

from __future__ import annotations

import pytest

from src.models.ensemble import EnsembleEntity, EnsembleNER
from src.pipeline.hybrid_orchestrator import HybridArbitrationResult, HybridPipelineOrchestrator
from src.pipeline.orchestrator import PatientReport


def test_ensemble_entity_dataclass():
    ent = EnsembleEntity(
        text="throbbing headache",
        label="SEN",
        start=0,
        end=18,
        confidence=0.85,
        votes=3,
        total_models=4,
        supporting_models=["biolinkbert", "pubmedbert", "clinicalbert"],
        is_unanimous=False,
    )
    d = ent.to_dict()
    assert d["text"] == "throbbing headache"
    assert d["label"] == "SEN"
    assert d["votes"] == 3
    assert d["confidence"] == 0.85
    assert not d["is_unanimous"]


def test_ensemble_ner_mock_initialization():
    ensemble = EnsembleNER(mock_mode=True)
    assert len(ensemble.models) >= 1
    # Check normalized weights sum to ~1.0
    total_weight = sum(ensemble.weights.values())
    assert pytest.approx(total_weight, abs=1e-4) == 1.0


def test_ensemble_ner_extraction_clustering():
    ensemble = EnsembleNER(mock_mode=True)
    transcript = "Patient reports severe anxiety in morning with violent headache."
    entities = ensemble.extract_entities(transcript, min_votes=1)

    assert isinstance(entities, list)
    assert len(entities) > 0
    first = entities[0]
    assert "text" in first
    assert "label" in first
    assert "confidence" in first
    assert "votes" in first


def test_hybrid_pipeline_arbitration():
    orchestrator = HybridPipelineOrchestrator(mock_mode=True)
    narrative = "Patient suffers from severe anxiety in morning, but denies nausea or fever."

    mock_candidates = [
        {
            "text": "severe anxiety",
            "label": "MENT",
            "start": 21,
            "end": 35,
            "confidence": 0.95,
            "votes": 4,
            "total_models": 4,
            "is_unanimous": True,
        },
        {
            "text": "morning",
            "label": "TEMP",
            "start": 39,
            "end": 46,
            "confidence": 0.70,
            "votes": 3,
            "total_models": 4,
            "is_unanimous": False,
        },
        {
            "text": "nausea",
            "label": "SEN",
            "start": 59,
            "end": 65,
            "confidence": 0.60,
            "votes": 2,
            "total_models": 4,
            "is_unanimous": False,
        },
    ]

    result = orchestrator.arbitrate_candidates(narrative, mock_candidates)
    assert isinstance(result, HybridArbitrationResult)
    assert len(result.unanimous_entities) == 1
    assert len(result.contested_entities) == 2

    # Check that "nausea" was identified as negated due to "denies nausea"
    assert "nausea" in result.negated_entities
    assert "nausea" not in result.arbitrated_profile["SEN"]

    # Check that positive symptoms are in final profile
    assert "severe anxiety" in result.arbitrated_profile["MENT"]
    assert "morning" in result.arbitrated_profile["TEMP"]


def test_hybrid_pipeline_process_transcript():
    orchestrator = HybridPipelineOrchestrator(mock_mode=True)
    assert orchestrator.vector_store.in_memory is True
    assert orchestrator.vector_store.embedder.mock_mode is True
    transcript = "Patient has severe despair of recovery and restlessness in evening, no fever."
    report = orchestrator.process_transcript(transcript, patient_id="TEST-HYBRID-01")

    assert isinstance(report, PatientReport)
    assert report.patient_id == "TEST-HYBRID-01"
    assert report.transcript == transcript
    assert "MENT" in report.dimensions
    assert "mental" in report.dimensions
    assert "negated" in report.dimensions
    assert len(report.search_queries) > 0
    sims = [float(r.get("similarity", 0.0)) for r in report.matched_rubrics]
    assert sims == sorted(sims, reverse=True)


class TestEnsembleHealthAndSoftVoting:
    """TDD tests verifying corrupted DeBERTa exclusion, weight renormalization, and soft prob voting."""

    def test_default_weights_exclude_corrupted_deberta(self):
        """DeBERTa NaN checkpoint must not dilute healthy encoder weights."""
        from src.models.ensemble import DEFAULT_MODEL_WEIGHTS

        assert DEFAULT_MODEL_WEIGHTS.get("deberta_homeoNER", 0.0) == 0.0
        healthy_sum = sum(w for k, w in DEFAULT_MODEL_WEIGHTS.items() if k != "deberta_homeoNER")
        assert abs(healthy_sum - 1.0) < 1e-5

    def test_ensemble_skips_nonfinite_model_and_renormalizes_weights(self, tmp_path):
        """Corrupted non-finite NER models passed explicitly are skipped and remaining weights sum to 1.0."""
        import torch
        from src.models.ensemble import EnsembleNER
        from src.models.symptom_ner import ID2LABEL, SymptomNER

        healthy = SymptomNER(mock_mode=True)
        healthy.mock_mode = False
        healthy.id2label = ID2LABEL
        healthy.model = torch.nn.Linear(4, 15)

        corrupted = SymptomNER(mock_mode=True)
        corrupted.mock_mode = False
        corrupted.id2label = ID2LABEL
        bad_lin = torch.nn.Linear(4, 15)
        with torch.no_grad():
            bad_lin.weight.fill_(float("nan"))
        corrupted.model = bad_lin

        ens = EnsembleNER(
            models={"biolinkbert_homeoNER": healthy, "deberta_homeoNER": corrupted},
            weights={"biolinkbert_homeoNER": 0.5, "deberta_homeoNER": 0.5},
            mock_mode=False,
        )
        assert "deberta_homeoNER" not in ens.models
        assert "biolinkbert_homeoNER" in ens.models
        assert abs(sum(ens.weights.values()) - 1.0) < 1e-6

    def test_ensemble_soft_probability_voting_recovers_consensus(self):
        """Verify weighted softmax probability averaging resolves split sub-votes cleanly."""
        import numpy as np
        from src.models.ensemble import EnsembleNER
        from src.models.symptom_ner import ID2LABEL, LABEL2ID

        class StubDistNER:
            mock_mode = False

            def __init__(self, probs_by_word):
                self._probs = probs_by_word

            def has_finite_weights(self):
                return True

            def predict_word_distributions(self, text):
                return self._probs

            def predict_entities(self, text):
                return []

        text = "throbbing pain"
        words = [("throbbing", 0, 9), ("pain", 10, 14)]

        # Model A strongly backs B-SEN on 'throbbing', mild I-SEN on 'pain'
        p_a = np.zeros((2, len(ID2LABEL)), dtype=float)
        p_a[0, LABEL2ID["B-SEN"]] = 0.80
        p_a[0, LABEL2ID["O"]] = 0.20
        p_a[1, LABEL2ID["I-SEN"]] = 0.55
        p_a[1, LABEL2ID["O"]] = 0.45

        # Model B backs B-SEN on 'throbbing', slightly leans O on 'pain' (0.51 vs 0.49)
        p_b = np.zeros((2, len(ID2LABEL)), dtype=float)
        p_b[0, LABEL2ID["B-SEN"]] = 0.70
        p_b[0, LABEL2ID["O"]] = 0.30
        p_b[1, LABEL2ID["I-SEN"]] = 0.49
        p_b[1, LABEL2ID["O"]] = 0.51

        # Weighted avg on 'pain': I-SEN = 0.52 > O = 0.48 -> full span 'throbbing pain' recovered!
        dist_a = {"words": words, "probs": p_a}
        dist_b = {"words": words, "probs": p_b}

        ens = EnsembleNER(
            models={"m1": StubDistNER(dist_a), "m2": StubDistNER(dist_b)},
            weights={"m1": 0.5, "m2": 0.5},
            mock_mode=False,
        )
        entities = ens.extract_entities(text, min_votes=1, min_confidence=0.2)
        assert len(entities) == 1
        assert entities[0]["text"] == "throbbing pain"
        assert entities[0]["label"] == "SEN"
        assert entities[0]["votes"] == 2
