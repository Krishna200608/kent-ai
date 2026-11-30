"""Unit tests for ClinicalBERT NER training and inference (Phase 3)."""

import json
from pathlib import Path
import pytest
import numpy as np

from src.models.trainer import NERTrainer, set_seed
from src.models.symptom_ner import SymptomNER
from src.data.bio_tagger import BIOTagger


def test_ner_trainer_initialization_and_label_mapping():
    """Verify NERTrainer loads BIO schema with 15 tags and bidirectional mappings."""
    trainer = NERTrainer(seed=42)
    assert len(trainer.tags) == 15
    assert "O" in trainer.tags
    assert "B-LOC" in trainer.tags
    assert "I-MENT" in trainer.tags
    assert trainer.id2label[0] == "O"
    assert trainer.label2id["O"] == 0
    assert len(trainer.id2label) == len(trainer.label2id) == 15


def test_ner_trainer_compute_metrics_seqeval():
    """Verify compute_metrics correctly evaluates predictions ignoring -100."""
    trainer = NERTrainer(seed=42)
    # Shape: [batch_size=1, seq_len=4, num_labels=15]
    logits = np.zeros((1, 4, 15))
    # Predict tag at index 1: 'B-LOC'
    logits[0, 0, 1] = 5.0
    # Predict tag at index 2: 'I-LOC'
    logits[0, 1, 2] = 5.0
    # Predict tag at index 0: 'O'
    logits[0, 2, 0] = 5.0
    # Predict tag at index 0: 'O'
    logits[0, 3, 0] = 5.0

    # Ground truth labels matching prediction
    labels = np.array([[1, 2, 0, -100]])  # -100 is ignore_index

    metrics = trainer.compute_metrics((logits, labels))
    assert "f1" in metrics
    assert "precision" in metrics
    assert "recall" in metrics
    assert metrics["f1"] == 1.0
    assert metrics["precision"] == 1.0


def test_symptom_ner_mock_extraction():
    """Verify SymptomNER extracts entities from clinical text in mock mode."""
    ner = SymptomNER(mock_mode=True)
    text = "Severe throbbing in right temple, worse morning, with nausea and anxiety."
    entities = ner.extract_entities(text)

    assert len(entities) >= 4
    labels = {e["label"] for e in entities}
    assert "SEN" in labels  # throbbing
    assert "TEMP" in labels  # morning
    assert "CONC" in labels  # nausea
    assert "MENT" in labels  # anxiety

    for e in entities:
        assert "start" in e and "end" in e
        assert text[e["start"] : e["end"]].lower() == e["text"].lower()
        assert 0.0 <= e["confidence"] <= 1.0


def test_symptom_ner_empty_text():
    """Verify SymptomNER gracefully handles empty string or whitespace."""
    ner = SymptomNER(mock_mode=True)
    assert ner.extract_entities("") == []
    assert ner.extract_entities("   \n\t  ") == []


def test_trainer_prepare_dataset_synthetic(tmp_path):
    """Verify prepare_dataset_from_jsonl reads cases and produces valid tokenized Hugging Face Dataset."""
    dummy_cases = [
        {
            "case_id": "TEST-001",
            "transcript": "Patient feels anxious in the morning.",
            "entities": [
                {"text": "anxious", "label": "MENT", "start": 14, "end": 21},
                {"text": "morning", "label": "TEMP", "start": 29, "end": 36},
            ],
        },
        {
            "case_id": "TEST-002",
            "transcript": "Headache worse cold.",
            "entities": [
                {"text": "worse cold", "label": "MOD_AGG", "start": 9, "end": 19},
            ],
        },
    ]

    jsonl_file = tmp_path / "test_cases.jsonl"
    with open(jsonl_file, "w", encoding="utf-8") as f:
        for c in dummy_cases:
            f.write(json.dumps(c) + "\n")

    trainer = NERTrainer(seed=42)
    dataset = trainer.prepare_dataset_from_jsonl(jsonl_file)

    assert len(dataset) == 2
    assert "input_ids" in dataset.column_names
    assert "attention_mask" in dataset.column_names
    assert "labels" in dataset.column_names
    assert len(dataset[0]["input_ids"]) == trainer.max_seq_length
    assert len(dataset[0]["labels"]) == trainer.max_seq_length



class TestSymptomNERBoundaryAndChunkingFixes:
    """TDD tests for subword word-boundary snapping, orphan I- repair, and >256-token chunking."""

    def test_decode_snaps_midword_subword_and_promotes_orphan_i_and_merges_adjacent(self):
        """Ensure subword 'perpet' snaps to 'perpetual', orphan I- promotes, and adjacent TEMP merges."""
        import numpy as np
        from src.models.symptom_ner import LABEL2ID, SymptomNER

        ner = SymptomNER(mock_mode=True)
        text = "My perpetual headache gets worse at night."
        # Tokens/offsets simulating: "My"(0,2), "perpet"(3,9), "headache"(13,21), "at"(33,35), "night"(36,41)
        offsets = [(0, 2), (3, 9), (9, 12), (13, 21), (22, 26), (27, 32), (33, 35), (36, 41), (41, 42)]
        tags = ["O", "B-MENT", "O", "I-LOC", "O", "O", "B-TEMP", "B-TEMP", "O"]
        confs = [0.99, 0.52, 0.55, 0.81, 0.90, 0.90, 0.61, 0.59, 0.99]

        pred_indices = np.array([LABEL2ID[t] for t in tags])
        conf_scores = np.array(confs)

        entities = ner._decode_token_sequence(text, offsets, pred_indices, conf_scores)
        texts_by_label = [(e["text"], e["label"]) for e in entities]

        # 1. 'perpet' must snap to full word 'perpetual'
        assert ("perpetual", "MENT") in texts_by_label
        assert not any(e["text"] == "perpet" for e in entities)
        # 2. Orphan 'I-LOC' on 'headache' must be promoted rather than dropped
        assert ("headache", "LOC") in texts_by_label
        # 3. Adjacent same-label 'at' + 'night' separated by whitespace merges into 'at night'
        assert ("at night", "TEMP") in texts_by_label

    def test_sliding_window_predicts_entities_beyond_256_tokens(self):
        """Ensure >256-token narratives are chunked via stride instead of truncated at token 256."""
        import torch
        from src.models.symptom_ner import ID2LABEL, LABEL2ID, SymptomNER

        ner = SymptomNER(mock_mode=True)
        ner.mock_mode = False
        ner.device = "cpu"
        ner.id2label = ID2LABEL

        # Build >300-word transcript with target symptom near the very end
        filler = " ".join([f"word{i}" for i in range(280)])
        tail_phrase = "severe photophobia"
        text = f"{filler} and {tail_phrase} at night."
        tail_start = text.index("photophobia")
        tail_end = tail_start + len("photophobia")

        class FakeBatch(dict):
            pass

        class FakeTokenizer:
            is_fast = True

            def __call__(self, txt, **kwargs):
                # Word-level character offsets splitting txt by spaces
                import re
                matches = list(re.finditer(r"\S+", txt))
                max_len = kwargs.get("max_length", 256)
                stride = kwargs.get("stride", 64)
                use_overflow = kwargs.get("return_overflowing_tokens", False)
                eff_max = max_len - 2

                windows_ids = []
                windows_mask = []
                windows_off = []
                if use_overflow and len(matches) > eff_max:
                    step = max(1, eff_max - stride)
                    starts = list(range(0, len(matches), step))
                else:
                    starts = [0]

                for s in starts:
                    chunk = matches[s : s + eff_max]
                    pad_len = max_len - (len(chunk) + 2)
                    ids = [101] + [1000 + s + i for i in range(len(chunk))] + [102] + [0] * max(0, pad_len)
                    mask = [1] * (len(chunk) + 2) + [0] * max(0, pad_len)
                    off = [(0, 0)] + [(m.start(), m.end()) for m in chunk] + [(0, 0)] + [(0, 0)] * max(0, pad_len)
                    windows_ids.append(ids[:max_len])
                    windows_mask.append(mask[:max_len])
                    windows_off.append(off[:max_len])
                    if s + eff_max >= len(matches):
                        break

                batch = FakeBatch(
                    input_ids=torch.tensor(windows_ids, dtype=torch.long),
                    attention_mask=torch.tensor(windows_mask, dtype=torch.long),
                    offset_mapping=torch.tensor(windows_off, dtype=torch.long),
                )
                return batch

        class FakeModel(torch.nn.Module):
            def forward(self, input_ids, attention_mask=None):
                bsz, seqlen = input_ids.shape
                logits = torch.full((bsz, seqlen, len(LABEL2ID)), -5.0)
                logits[:, :, LABEL2ID["O"]] = 5.0
                # Tag the late token containing 'photophobia' (word index 282 -> id 1282)
                target_id = 1000 + 282
                for b in range(bsz):
                    for t in range(seqlen):
                        if input_ids[b, t].item() == target_id:
                            logits[b, t, LABEL2ID["B-CONC"]] = 8.0
                return type("Out", (), {"logits": logits})()

        ner.tokenizer = FakeTokenizer()
        ner.model = FakeModel()

        entities = ner.predict_entities(text)
        assert any(
            e["text"] == "photophobia" and e["label"] == "CONC" and e["start"] == tail_start and e["end"] == tail_end
            for e in entities
        )

    def test_checkpoint_nan_validation_rejects_corrupted_weights(self):
        """Ensure _validate_model_finite flags NaN/Inf model parameters."""
        import torch
        from src.models.symptom_ner import SymptomNER

        ner = SymptomNER(mock_mode=True)
        bad_model = torch.nn.Linear(4, 2)
        with torch.no_grad():
            bad_model.weight.fill_(float("nan"))
        ner.model = bad_model

        assert ner.has_finite_weights() is False
        with pytest.raises(ValueError, match="NaN|Inf|non-finite"):
            ner._assert_finite_weights()
