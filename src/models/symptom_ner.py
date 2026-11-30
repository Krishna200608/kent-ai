"""Bio_ClinicalBERT wrapper for HomeoNER token classification and inference (Phase 3).

Extracts 7-dimension symptom spans (LOC, SEN, MOD_AGG, MOD_AMEL, CONC, TEMP, MENT)
from raw clinical patient narratives.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import torch

from src.config import get_model_config, get_project_root

logger = logging.getLogger("symptom_ner")

LABEL_LIST: List[str] = [
    "O",
    "B-LOC",
    "I-LOC",
    "B-SEN",
    "I-SEN",
    "B-MOD_AGG",
    "I-MOD_AGG",
    "B-MOD_AMEL",
    "I-MOD_AMEL",
    "B-CONC",
    "I-CONC",
    "B-TEMP",
    "I-TEMP",
    "B-MENT",
    "I-MENT",
]
ID2LABEL: Dict[int, str] = {i: tag for i, tag in enumerate(LABEL_LIST)}
LABEL2ID: Dict[str, int] = {tag: i for i, tag in enumerate(LABEL_LIST)}
_WORD_SPAN_RE = re.compile(r"\b[ap]\.m\.|\w+(?:[-']\w+)*", re.IGNORECASE)


class SymptomNER:
    """Named Entity Recognizer fine-tuned on homeopathic symptom narratives."""

    def __init__(
        self,
        model_path: Optional[Union[str, Path]] = None,
        config: Optional[Dict[str, Any]] = None,
        mock_mode: bool = False,
        device: Optional[str] = None,
    ) -> None:
        """Initialize symptom NER model or deterministic mock mode.

        Args:
            model_path: Directory containing fine-tuned model weights and tokenizer.
            config: Model configuration dictionary.
            mock_mode: If True or if model weights are absent, operates in rule-based mock mode.
            device: Computing device ('cuda', 'cpu', or None for auto-detection).
        """
        self.config = config or get_model_config()
        self.mock_mode = mock_mode
        self.weights_corrupted = False

        root = get_project_root()
        default_dir = root / self.config.get("model", {}).get(
            "output_dir", "data/models/clinicalbert_homeoNER"
        )
        self.model_path = Path(model_path or default_dir)

        self.tags = self.config.get("labels", {}).get("tags", list(LABEL_LIST))
        self.id2label = {i: tag for i, tag in enumerate(self.tags)}
        self.label2id = {tag: i for i, tag in enumerate(self.tags)}

        # Auto-detect device
        if device:
            self.device = torch.device(device)
        else:
            self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

        self.tokenizer = None
        self.model = None

        # Check if fine-tuned weights exist
        weights_exist = self.model_path.exists() and (
            any(self.model_path.glob("*.bin"))
            or any(self.model_path.glob("*.safetensors"))
        )

        if not self.mock_mode and weights_exist:
            try:
                from transformers import AutoModelForTokenClassification, AutoTokenizer

                logger.info(
                    "Loading fine-tuned NER model from %s on %s...",
                    self.model_path,
                    self.device,
                )
                self.tokenizer = AutoTokenizer.from_pretrained(
                    str(self.model_path), use_fast=True
                )
                self.model = AutoModelForTokenClassification.from_pretrained(
                    str(self.model_path)
                )
                self.model.to(self.device)
                self.model.eval()
                self._assert_finite_weights()
            except Exception as err:
                logger.warning(
                    "Failed to load valid fine-tuned model (%s). Falling back to mock extractor.",
                    err,
                )
                self.model = None
                self.tokenizer = None
                self.mock_mode = True
                if "NaN" in str(err) or "Inf" in str(err) or "non-finite" in str(err):
                    self.weights_corrupted = True
        else:
            self.mock_mode = True
            logger.info(
                "SymptomNER initialized in mock mode (fine-tuned model not found at %s).",
                self.model_path,
            )

    def has_finite_weights(self) -> bool:
        """Return True if all loaded model parameters and buffers are finite."""
        if self.model is None:
            return bool(self.mock_mode) and not self.weights_corrupted
        for param in self.model.parameters():
            if param.is_floating_point() and not torch.isfinite(param).all():
                return False
        for buf in self.model.buffers():
            if buf.is_floating_point() and not torch.isfinite(buf).all():
                return False
        return True

    def _assert_finite_weights(self) -> None:
        """Raise ValueError if loaded model weights contain NaN or Inf tensors."""
        if not self.has_finite_weights():
            raise ValueError(
                f"Model weights at '{self.model_path}' contain non-finite (NaN/Inf) tensors."
            )

    @staticmethod
    def _snap_span_to_word_boundaries(text: str, start: int, end: int) -> Tuple[int, int]:
        """Expand mid-word subword boundaries to enclosing whole-word character offsets."""
        n = len(text)
        start = max(0, min(start, n))
        end = max(start, min(end, n))
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if start >= end:
            return start, end
        # Expand only across contiguous alphanumeric word characters to preserve punctuation
        while start > 0 and text[start - 1].isalnum() and text[start].isalnum():
            start -= 1
        while end < n and text[end].isalnum() and text[end - 1].isalnum():
            end += 1
        return start, end

    @staticmethod
    def _merge_adjacent_entities(
        text: str, entities: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Deduplicate overlapping spans and merge whitespace-separated same-label fragments."""
        if not entities:
            return []
        ordered = sorted(entities, key=lambda e: (e["start"], e["end"]))
        merged: List[Dict[str, Any]] = []
        for ent in ordered:
            start, end = SymptomNER._snap_span_to_word_boundaries(text, ent["start"], ent["end"])
            if start >= end:
                continue
            cleaned = {
                "text": text[start:end],
                "label": ent["label"],
                "start": start,
                "end": end,
                "confidence": float(ent.get("confidence", 0.0)),
            }
            if not cleaned["text"].strip():
                continue
            if merged and merged[-1]["label"] == cleaned["label"]:
                prev = merged[-1]
                gap = text[prev["end"] : cleaned["start"]] if cleaned["start"] >= prev["end"] else ""
                is_overlap = cleaned["start"] <= prev["end"]
                is_adjacent_words = (
                    cleaned["start"] > prev["end"]
                    and len(gap) <= 2
                    and gap.strip() == ""
                )
                if is_overlap or is_adjacent_words:
                    new_end = max(prev["end"], cleaned["end"])
                    prev["end"] = new_end
                    prev["text"] = text[prev["start"] : new_end]
                    prev["confidence"] = round(
                        float(0.5 * (prev["confidence"] + cleaned["confidence"])), 4
                    )
                    continue
            merged.append(cleaned)
        return merged

    def _align_probs_to_canonical(self, model_probs: np.ndarray) -> np.ndarray:
        """Align probability array columns from checkpoint id2label order to canonical LABEL_LIST."""
        num_tokens, num_cls = model_probs.shape
        if (
            num_cls == len(LABEL_LIST)
            and all(self.id2label.get(i) == tag for i, tag in enumerate(LABEL_LIST))
        ):
            return model_probs
        aligned = np.zeros((num_tokens, len(LABEL_LIST)), dtype=np.float32)
        for src_idx in range(num_cls):
            tag = self.id2label.get(src_idx, "O")
            dst_idx = LABEL2ID.get(tag, 0)
            aligned[:, dst_idx] += model_probs[:, src_idx]
        return aligned

    def _infer_windowed_token_probs(
        self, text: str
    ) -> Tuple[List[Tuple[int, int]], np.ndarray]:
        """Run sliding-window transformer inference and blend overlapping chunk probabilities."""
        tok_cfg = self.config.get("tokenizer", {})
        max_length = int(tok_cfg.get("max_length", 256))
        stride = int(tok_cfg.get("stride", 64))

        try:
            inputs = self.tokenizer(
                text,
                return_tensors="pt",
                return_offsets_mapping=True,
                return_overflowing_tokens=True,
                stride=stride,
                max_length=max_length,
                padding=True,
                truncation=True,
            )
        except TypeError:
            inputs = self.tokenizer(
                text,
                return_tensors="pt",
                return_offsets_mapping=True,
                truncation=True,
                max_length=max_length,
            )

        inputs.pop("overflow_to_sample_mapping", None)
        offset_tensor = inputs.pop("offset_mapping")
        offset_mapping = offset_tensor.cpu().numpy()
        if offset_mapping.ndim == 2:
            offset_mapping = offset_mapping[None, :, :]

        input_ids = inputs["input_ids"].to(self.device)
        if input_ids.ndim == 1:
            input_ids = input_ids.unsqueeze(0)
        attention_mask = inputs.get("attention_mask")
        if attention_mask is not None:
            attention_mask = attention_mask.to(self.device)
            if attention_mask.ndim == 1:
                attention_mask = attention_mask.unsqueeze(0)
            mask_np = attention_mask.cpu().numpy()
        else:
            mask_np = np.ones(input_ids.shape, dtype=np.int64)

        with torch.no_grad():
            outputs = self.model(input_ids=input_ids, attention_mask=attention_mask)
            logits = outputs.logits
            if logits.ndim == 2:
                logits = logits.unsqueeze(0)
            probs_all = torch.softmax(logits, dim=-1).cpu().numpy()

        probs_all = np.nan_to_num(probs_all, nan=0.0, posinf=0.0, neginf=0.0)
        prob_acc: Dict[Tuple[int, int], np.ndarray] = {}
        weight_acc: Dict[Tuple[int, int], float] = {}

        num_windows = offset_mapping.shape[0]
        for w in range(num_windows):
            w_offsets = offset_mapping[w]
            w_mask = mask_np[w]
            w_probs = self._align_probs_to_canonical(probs_all[w])

            valid_positions = [
                i
                for i, (off, m) in enumerate(zip(w_offsets, w_mask))
                if int(m) == 1 and int(off[1]) > int(off[0]) >= 0
            ]
            if not valid_positions:
                continue

            span_len = len(valid_positions)
            for rank_pos, tok_idx in enumerate(valid_positions):
                start_char = int(w_offsets[tok_idx][0])
                end_char = int(w_offsets[tok_idx][1])
                key = (start_char, end_char)

                if num_windows == 1:
                    weight = 1.0
                else:
                    # Down-weight chunk boundary tokens where left/right context is truncated
                    edge_dist = min(rank_pos + 1, span_len - rank_pos)
                    weight = max(0.15, float(edge_dist) / max(1.0, span_len / 2.0))

                if key not in prob_acc:
                    prob_acc[key] = weight * w_probs[tok_idx]
                    weight_acc[key] = weight
                else:
                    prob_acc[key] = prob_acc[key] + weight * w_probs[tok_idx]
                    weight_acc[key] += weight

        if not prob_acc:
            return [], np.zeros((0, len(LABEL_LIST)), dtype=np.float32)

        sorted_keys = sorted(prob_acc.keys(), key=lambda k: (k[0], k[1]))
        merged_probs = np.stack(
            [prob_acc[k] / max(1e-8, weight_acc[k]) for k in sorted_keys],
            axis=0,
        )
        return sorted_keys, merged_probs

    def predict_word_distributions(self, text: str) -> Dict[str, Any]:
        """Compute canonical word-aligned softmax BIO distributions for ensemble soft voting."""
        if not text or not text.strip():
            return {"words": [], "probs": np.zeros((0, len(LABEL_LIST)), dtype=np.float32)}
        if self.mock_mode or self.model is None or self.tokenizer is None:
            return {"words": [], "probs": np.zeros((0, len(LABEL_LIST)), dtype=np.float32)}

        words = [(m.group(0), m.start(), m.end()) for m in _WORD_SPAN_RE.finditer(text)]
        if not words:
            return {"words": [], "probs": np.zeros((0, len(LABEL_LIST)), dtype=np.float32)}

        tok_offsets, tok_probs = self._infer_windowed_token_probs(text)
        word_probs = np.zeros((len(words), len(LABEL_LIST)), dtype=np.float32)
        word_probs[:, 0] = 1.0  # Default to 'O' if unmapped

        if len(tok_offsets) == 0:
            return {"words": words, "probs": word_probs}

        # Align each canonical word to its first overlapping subword (matches training label alignment)
        t_idx = 0
        num_toks = len(tok_offsets)
        for w_idx, (_, w_start, w_end) in enumerate(words):
            while t_idx < num_toks and tok_offsets[t_idx][1] <= w_start:
                t_idx += 1
            if t_idx < num_toks and tok_offsets[t_idx][0] < w_end:
                word_probs[w_idx] = tok_probs[t_idx]

        return {"words": words, "probs": word_probs}

    def _decode_token_sequence(
        self,
        text: str,
        offset_mapping: Sequence[Tuple[int, int]],
        pred_indices: Sequence[int],
        confidence_scores: Sequence[float],
        id2label: Optional[Dict[int, str]] = None,
    ) -> List[Dict[str, Any]]:
        """Decode BIO tags with orphan I- promotion, word snapping, and adjacent repair."""
        tag_map = id2label or ID2LABEL
        entities: List[Dict[str, Any]] = []
        current_label: Optional[str] = None
        current_start: Optional[int] = None
        current_end: Optional[int] = None
        current_confs: List[float] = []

        def _flush() -> None:
            nonlocal current_label, current_start, current_end, current_confs
            if current_label and current_start is not None and current_end is not None:
                entities.append(
                    {
                        "text": text[current_start:current_end],
                        "label": current_label,
                        "start": current_start,
                        "end": current_end,
                        "confidence": (
                            float(sum(current_confs) / len(current_confs))
                            if current_confs
                            else 1.0
                        ),
                    }
                )
            current_label = None
            current_start = None
            current_end = None
            current_confs = []

        for (start_char, end_char), pred_idx, conf in zip(
            offset_mapping, pred_indices, confidence_scores
        ):
            start_i, end_i = int(start_char), int(end_char)
            if start_i == end_i or start_i < 0:
                continue

            tag = tag_map.get(int(pred_idx), "O")
            if tag.startswith("B-"):
                _flush()
                current_label = tag[2:]
                current_start = start_i
                current_end = end_i
                current_confs = [float(conf)]
            elif tag.startswith("I-"):
                ent_label = tag[2:]
                if current_label == ent_label:
                    current_end = end_i
                    current_confs.append(float(conf))
                else:
                    # Promote orphan or label-mismatched I- tag to a valid entity span
                    _flush()
                    current_label = ent_label
                    current_start = start_i
                    current_end = end_i
                    current_confs = [float(conf)]
            else:
                _flush()

        _flush()
        return self._merge_adjacent_entities(text, entities)

    def extract_entities(self, text: str) -> List[Dict[str, Any]]:
        """Extract labeled clinical symptom spans from input text using sliding windows.

        Args:
            text: Patient transcript or clinical narrative sentence.

        Returns:
            List of entity dictionaries with keys:
            - 'text': Extracted entity text substring
            - 'label': Dimension code ('LOC', 'SEN', 'MOD_AGG', etc.)
            - 'start': Character start offset in input text
            - 'end': Character end offset in input text
            - 'confidence': Softmax probability (0.0 to 1.0)
        """
        if not text or not text.strip():
            return []

        if self.mock_mode or self.model is None or self.tokenizer is None:
            return self._mock_extract(text)

        offsets, probs = self._infer_windowed_token_probs(text)
        if not offsets:
            return []

        pred_indices = np.argmax(probs, axis=-1)
        conf_scores = np.max(probs, axis=-1)
        return self._decode_token_sequence(
            text=text,
            offset_mapping=offsets,
            pred_indices=pred_indices,
            confidence_scores=conf_scores,
            id2label=ID2LABEL,
        )

    predict_entities = extract_entities

    def _mock_extract(self, text: str) -> List[Dict[str, Any]]:
        """Deterministic keyword-based entity extraction for testing without fine-tuned weights."""
        patterns = {
            "LOC": [
                "head",
                "forehead",
                "temple",
                "stomach",
                "chest",
                "throat",
                "right side",
                "left side",
            ],
            "SEN": [
                "throbbing",
                "burning",
                "stitching",
                "pressing",
                "sharp pain",
                "dull ache",
                "heaviness",
            ],
            "MOD_AGG": [
                "worse morning",
                "worse alone",
                "worse cold",
                "worse motion",
                "worse night",
                "worse dark",
            ],
            "MOD_AMEL": [
                "better rest",
                "better pressure",
                "better fresh air",
                "better open air",
                "better warm",
            ],
            "TEMP": [
                "morning",
                "night",
                "midnight",
                "evening",
                "twilight",
                "afternoon",
            ],
            "MENT": [
                "anxiety",
                "fear",
                "restless",
                "weeping",
                "irritable",
                "absent-minded",
                "depressed",
                "grief",
            ],
            "CONC": ["nausea", "vertigo", "chills", "sweat", "trembling"],
        }

        extracted: List[Dict[str, Any]] = []
        text_lower = text.lower()

        for label, keywords in patterns.items():
            for kw in keywords:
                start_idx = 0
                while True:
                    idx = text_lower.find(kw, start_idx)
                    if idx == -1:
                        break
                    extracted.append(
                        {
                            "text": text[idx : idx + len(kw)],
                            "label": label,
                            "start": idx,
                            "end": idx + len(kw),
                            "confidence": 0.95,
                        }
                    )
                    start_idx = idx + len(kw)

        # Sort by character start offset
        extracted.sort(key=lambda e: e["start"])
        return extracted
