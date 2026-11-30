"""Multi-Model Transformer Ensemble for Kent-AI Clinical NER (Week 3 Plan).

Implements Paradigm 1: Confidence-Weighted Majority Voting and Softmax Averaging
across specialized biomedical encoders (BioLinkBERT, PubMedBERT, Bio_ClinicalBERT, DeBERTa-v3).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np
import torch

from src.config import get_inference_config, get_model_config, get_project_root
from src.models.symptom_ner import ID2LABEL, LABEL_LIST, SymptomNER

logger = logging.getLogger("ensemble_ner")

# Default empirical weights derived from held-out validation BIO F1 scores.
# deberta_homeoNER is disabled (0.0) until retrained cleanly due to NaN weights on disk.
DEFAULT_MODEL_WEIGHTS: Dict[str, float] = {
    "biolinkbert_homeoNER": 0.38,
    "pubmedbert_homeoNER": 0.38,
    "clinicalbert_homeoNER": 0.24,
    "deberta_homeoNER": 0.0,
}


@dataclass
class EnsembleEntity:
    """Represents a clinical entity resolved across ensemble models."""

    text: str
    label: str
    start: int
    end: int
    confidence: float
    votes: int
    total_models: int
    supporting_models: List[str] = field(default_factory=list)
    is_unanimous: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Convert entity to serializable dictionary."""
        return {
            "text": self.text,
            "label": self.label,
            "start": self.start,
            "end": self.end,
            "confidence": round(self.confidence, 4),
            "votes": self.votes,
            "total_models": self.total_models,
            "supporting_models": self.supporting_models,
            "is_unanimous": self.is_unanimous,
            "contested": not self.is_unanimous,
        }


class EnsembleNER:
    """Ensemble of fine-tuned biomedical transformer encoders for robust symptom NER."""

    def __init__(
        self,
        model_paths: Optional[List[Union[str, Path]]] = None,
        weights: Optional[Dict[str, float]] = None,
        mock_mode: bool = False,
        device: Optional[str] = None,
        models: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Initialize the ensemble with multiple SymptomNER backends.

        Args:
            model_paths: List of directory paths to model checkpoints.
            weights: Optional dictionary mapping model directory name to its ensemble weight.
            mock_mode: If True, operates all sub-models in deterministic mock mode.
            device: Computing device ('cuda', 'cpu', or auto-detect).
            models: Optional pre-instantiated mapping of model name to NER predictor.
        """
        self.mock_mode = mock_mode
        self.root = get_project_root()
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")

        raw_weights = weights or DEFAULT_MODEL_WEIGHTS
        self.models: Dict[str, Any] = {}

        if models is not None:
            self.model_paths = []
            for name, ner in models.items():
                if (
                    not mock_mode
                    and hasattr(ner, "has_finite_weights")
                    and not ner.has_finite_weights()
                ):
                    logger.warning(
                        "Skipping corrupted/non-finite ensemble model: %s", name
                    )
                    continue
                if raw_weights.get(name, 1.0) <= 0.0 and name in raw_weights:
                    logger.info("Skipping disabled model %s (weight <= 0).", name)
                    continue
                self.models[name] = ner
        else:
            if model_paths is None:
                default_candidates = [
                    self.root / "data" / "models" / "biolinkbert_homeoNER",
                    self.root / "data" / "models" / "pubmedbert_homeoNER",
                    self.root / "data" / "models" / "clinicalbert_homeoNER",
                ]
                self.model_paths = [p for p in default_candidates if p.exists()]
                if not self.model_paths:
                    self.model_paths = [
                        self.root / "data" / "models" / "clinicalbert_homeoNER"
                    ]
            else:
                self.model_paths = [Path(p) for p in model_paths]

            loaded_candidates: Dict[str, SymptomNER] = {}
            for path in self.model_paths:
                name = path.name
                try:
                    ner = SymptomNER(
                        model_path=path, mock_mode=mock_mode, device=self.device
                    )
                    if getattr(ner, "weights_corrupted", False) or (
                        not mock_mode and not ner.has_finite_weights()
                    ):
                        logger.warning(
                            "Excluding corrupted model '%s' from ensemble.", name
                        )
                        continue
                    loaded_candidates[name] = ner
                except Exception as err:
                    logger.warning("Failed to initialize model %s: %s", name, err)

            # In real mode, drop any missing-weights mock fallback if at least one real model loaded
            if not mock_mode and any(
                not getattr(m, "mock_mode", False) for m in loaded_candidates.values()
            ):
                self.models = {
                    n: m
                    for n, m in loaded_candidates.items()
                    if not getattr(m, "mock_mode", False)
                }
            else:
                self.models = loaded_candidates

        if not self.models:
            logger.warning(
                "No healthy models loaded; initializing mock ensemble fallback."
            )
            self.models["mock_homeoNER"] = SymptomNER(mock_mode=True, device="cpu")

        # Normalize weights over active healthy models so weights always sum to 1.0
        active_raw = {m: max(0.0, float(raw_weights.get(m, 1.0))) for m in self.models}
        total_w = sum(active_raw.values())
        if total_w > 0:
            self.weights = {m: w / total_w for m, w in active_raw.items()}
        else:
            equal_w = 1.0 / len(self.models)
            self.weights = {m: equal_w for m in self.models}

        logger.info(
            "Initialized EnsembleNER with %d models on %s. Normalized weights: %s",
            len(self.models),
            self.device,
            {k: round(v, 3) for k, v in self.weights.items()},
        )

    def extract_entities_per_model(self, text: str) -> Dict[str, List[Dict[str, Any]]]:
        """Run extraction across all ensemble models independently."""
        results: Dict[str, List[Dict[str, Any]]] = {}
        for name, model in self.models.items():
            try:
                results[name] = model.extract_entities(text)
            except Exception as err:
                logger.error("Extraction error in sub-model %s: %s", name, err)
                results[name] = []
        return results

    def _extract_via_soft_voting(
        self,
        text: str,
        min_votes: int,
        min_confidence: float,
        multi_vote_bypass: int = 2,
    ) -> Optional[List[Dict[str, Any]]]:
        """Aggregate canonical word-level softmax distributions across healthy encoders."""
        if self.mock_mode or not self.models:
            return None

        dist_map: Dict[str, Dict[str, Any]] = {}
        ref_words: Optional[List[Tuple[str, int, int]]] = None
        for name, model in self.models.items():
            if not hasattr(model, "predict_word_distributions") or getattr(
                model, "mock_mode", False
            ):
                return None
            dist = model.predict_word_distributions(text)
            words = dist.get("words") or []
            probs = dist.get("probs")
            if not words or probs is None or len(probs) != len(words):
                return None
            if ref_words is None:
                ref_words = words
            elif len(words) != len(ref_words):
                return None
            dist_map[name] = dist

        if not ref_words or not dist_map:
            return None

        num_words = len(ref_words)
        num_labels = len(LABEL_LIST)
        ens_probs = np.zeros((num_words, num_labels), dtype=np.float64)
        for name, dist in dist_map.items():
            w = self.weights.get(name, 0.0)
            ens_probs += w * np.asarray(dist["probs"], dtype=np.float64)

        pred_indices = np.argmax(ens_probs, axis=-1)
        conf_scores = np.max(ens_probs, axis=-1)
        word_offsets = [(w[1], w[2]) for w in ref_words]

        decoder = next(iter(self.models.values()))
        if hasattr(decoder, "_decode_token_sequence"):
            decoded_spans = decoder._decode_token_sequence(
                text=text,
                offset_mapping=word_offsets,
                pred_indices=pred_indices,
                confidence_scores=conf_scores,
                id2label=ID2LABEL,
            )
        else:
            helper = SymptomNER(mock_mode=True)
            decoded_spans = helper._decode_token_sequence(
                text=text,
                offset_mapping=word_offsets,
                pred_indices=pred_indices,
                confidence_scores=conf_scores,
                id2label=ID2LABEL,
            )

        # Count per-model support for each decoded consensus entity
        total_models = len(self.models)
        b_tag_idx = {
            tag[2:]: idx for idx, tag in ID2LABEL.items() if tag.startswith("B-")
        }
        i_tag_idx = {
            tag[2:]: idx for idx, tag in ID2LABEL.items() if tag.startswith("I-")
        }

        consensus_entities: List[EnsembleEntity] = []
        for span in decoded_spans:
            s_start, s_end, s_label = span["start"], span["end"], span["label"]
            matching_word_indices = [
                i
                for i, (_, w_s, w_e) in enumerate(ref_words)
                if w_s < s_end and w_e > s_start
            ]
            target_tags = {
                idx
                for idx in (b_tag_idx.get(s_label), i_tag_idx.get(s_label))
                if idx is not None
            }

            supporting_models: List[str] = []
            for name, dist in dist_map.items():
                m_preds = np.argmax(np.asarray(dist["probs"]), axis=-1)
                if any(int(m_preds[wi]) in target_tags for wi in matching_word_indices):
                    supporting_models.append(name)

            votes = len(supporting_models)
            vote_weight = sum(self.weights.get(m, 0.0) for m in supporting_models)
            confidence = max(vote_weight, float(span.get("confidence", 0.0)))
            if votes < min_votes:
                continue
            if confidence < min_confidence and votes < multi_vote_bypass:
                continue

            consensus_entities.append(
                EnsembleEntity(
                    text=span["text"],
                    label=s_label,
                    start=s_start,
                    end=s_end,
                    confidence=confidence,
                    votes=votes,
                    total_models=total_models,
                    supporting_models=supporting_models,
                    is_unanimous=(votes == total_models),
                )
            )

        consensus_entities.sort(key=lambda e: (e.start, e.end))
        return [e.to_dict() for e in consensus_entities]

    def extract_entities(
        self,
        text: str,
        min_votes: Optional[int] = None,
        min_confidence: Optional[float] = None,
        iou_threshold: float = 0.40,
    ) -> List[Dict[str, Any]]:
        """Extract consensus clinical entities via soft-probability voting with span-IoU fallback.

        Args:
            text: Input patient narrative or clinical sentence.
            min_votes: Minimum number of models that must agree on the span (reads config if None).
            min_confidence: Minimum weighted confidence threshold (reads config if None).
            iou_threshold: Minimum character Intersection-over-Union (IoU) to cluster spans.

        Returns:
            List of consensus entity dictionaries.
        """
        if not text or not text.strip():
            return []

        inf_cfg = get_inference_config()
        resolved_min_votes = (
            int(inf_cfg.get("min_votes", 1)) if min_votes is None else int(min_votes)
        )
        resolved_min_conf = (
            float(inf_cfg.get("min_confidence", 0.38))
            if min_confidence is None
            else float(min_confidence)
        )
        multi_vote_bypass = int(inf_cfg.get("multi_vote_bypass", 2))

        soft_result = self._extract_via_soft_voting(
            text=text,
            min_votes=resolved_min_votes,
            min_confidence=resolved_min_conf,
            multi_vote_bypass=multi_vote_bypass,
        )
        if soft_result is not None:
            return soft_result

        model_predictions = self.extract_entities_per_model(text)
        total_models = len(self.models)

        # Collect all individual predictions into a pool (snapped to word boundaries)
        pool: List[Dict[str, Any]] = []
        for model_name, entities in model_predictions.items():
            for ent in entities:
                raw_start = int(ent.get("start", 0))
                raw_end = int(ent.get("end", 0))
                snap_s, snap_e = SymptomNER._snap_span_to_word_boundaries(
                    text, raw_start, raw_end
                )
                span_text = (
                    text[snap_s:snap_e] if snap_e > snap_s else ent.get("text", "")
                )
                pool.append(
                    {
                        "text": span_text,
                        "label": ent.get("label", "MENT"),
                        "start": snap_s if snap_e > snap_s else raw_start,
                        "end": snap_e if snap_e > snap_s else raw_end,
                        "model": model_name,
                        "weight": self.weights.get(
                            model_name, 1.0 / max(1, total_models)
                        ),
                    }
                )

        if not pool:
            return []

        # Cluster overlapping candidate entities
        clusters: List[List[Dict[str, Any]]] = []
        for candidate in pool:
            assigned = False
            for cluster in clusters:
                exemplar = cluster[0]
                if candidate["label"] == exemplar["label"]:
                    inter_start = max(candidate["start"], exemplar["start"])
                    inter_end = min(candidate["end"], exemplar["end"])
                    intersection = max(0, inter_end - inter_start)
                    union = max(candidate["end"], exemplar["end"]) - min(
                        candidate["start"], exemplar["start"]
                    )
                    iou = intersection / union if union > 0 else 0.0

                    if iou >= iou_threshold:
                        cluster.append(candidate)
                        assigned = True
                        break
            if not assigned:
                clusters.append([candidate])

        # Resolve each cluster into a consensus EnsembleEntity
        consensus_entities: List[EnsembleEntity] = []
        for cluster in clusters:
            supporting_models = list({c["model"] for c in cluster})
            votes = len(supporting_models)
            confidence = sum(self.weights.get(m, 0.0) for m in supporting_models)

            if votes < resolved_min_votes:
                continue
            if confidence < resolved_min_conf and votes < multi_vote_bypass:
                continue

            cluster.sort(key=lambda c: (c["end"] - c["start"]), reverse=True)
            best_span = cluster[0]
            consensus_entities.append(
                EnsembleEntity(
                    text=best_span["text"],
                    label=best_span["label"],
                    start=best_span["start"],
                    end=best_span["end"],
                    confidence=confidence,
                    votes=votes,
                    total_models=total_models,
                    supporting_models=supporting_models,
                    is_unanimous=(votes == total_models),
                )
            )

        consensus_entities.sort(key=lambda e: (e.start, e.end))
        return [e.to_dict() for e in consensus_entities]
