"""Record real GPU encoder predictions across gold, dev, and held-out splits (F1).

Run on the GPU workstation where fine-tuned weights exist under `data/models/`:
    python scripts/record_encoder_outputs.py --engine biolinkbert
    python scripts/record_encoder_outputs.py --engine pubmedbert
    python scripts/record_encoder_outputs.py --engine ensemble
    python scripts/record_encoder_outputs.py --engine hybrid
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Sequence

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.score_extraction import ReplayNER, SPLIT_TO_FIXTURE, load_gold_cases
from src.config import get_project_root
from src.models.ensemble import EnsembleNER
from src.pipeline.hybrid_orchestrator import HybridPipelineOrchestrator
from src.models.symptom_ner import SymptomNER

SUPPORTED_ENGINES = ("biolinkbert", "pubmedbert", "ensemble", "hybrid")


def _build_engine(engine: str) -> Any:
    """Instantiate real non-mock encoder or ensemble for recording raw stage-1 entities."""
    root = get_project_root()
    models_dir = root / "data" / "models"
    eng = engine.strip().lower()

    if eng == "biolinkbert":
        ner = SymptomNER(model_path=models_dir / "biolinkbert_homeoNER", mock_mode=False)
        if getattr(ner, "mock_mode", True):
            raise RuntimeError("biolinkbert_homeoNER weights could not be loaded (mock_mode fell back True).")
        return ner

    if eng == "pubmedbert":
        ner = SymptomNER(model_path=models_dir / "pubmedbert_homeoNER", mock_mode=False)
        if getattr(ner, "mock_mode", True):
            raise RuntimeError("pubmedbert_homeoNER weights could not be loaded (mock_mode fell back True).")
        return ner

    if eng == "ensemble":
        ens = EnsembleNER(mock_mode=False)
        if getattr(ens, "mock_mode", True):
            raise RuntimeError("EnsembleNER could not load healthy checkpoints (mock_mode fell back True).")
        return ens

    if eng == "hybrid":
        hybrid = HybridPipelineOrchestrator(mock_mode=False)
        if getattr(hybrid.ensemble, "mock_mode", True):
            raise RuntimeError("HybridPipelineOrchestrator ensemble weights failed to load.")
        return hybrid.ensemble

    raise ValueError(f"Unsupported engine {engine!r}. Choose one of {SUPPORTED_ENGINES}.")


def record_outputs(
    engine: str,
    splits: Sequence[str] = ("gold", "dev", "heldout"),
    output_dir: Optional[Path] = None,
) -> Path:
    """Run selected real encoder over fixture narratives and write replay JSON."""
    extractor = _build_engine(engine)
    out_dir = output_dir or (get_project_root() / "tests" / "fixtures" / "encoder_replays")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{engine.lower()}.json"

    records: Dict[str, Dict[str, Any]] = {}
    for split in splits:
        for case in load_gold_cases(split=split):
            text = case["narrative"]
            key = ReplayNER.hash_narrative(text)
            raw_ents = extractor.extract_entities(text)
            cleaned: List[Dict[str, Any]] = []
            for ent in raw_ents:
                cleaned.append(
                    {
                        "text": str(ent.get("text", "")),
                        "label": str(ent.get("label", "MENT")).upper(),
                        "start": ent.get("start"),
                        "end": ent.get("end"),
                        "confidence": round(float(ent.get("confidence", 0.0)), 6),
                        "votes": int(ent.get("votes", 1)),
                    }
                )
            records[key] = {
                "case_id": case["id"],
                "split": split,
                "narrative": text,
                "entities": cleaned,
            }

    payload = {
        "engine": engine.lower(),
        "schema_version": "1.0",
        "num_records": len(records),
        "records": records,
    }
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    return out_path


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint for recording GPU encoder outputs for offline replay."""
    parser = argparse.ArgumentParser(description="Record real encoder outputs for offline replay evaluation.")
    parser.add_argument(
        "--engine",
        choices=SUPPORTED_ENGINES,
        required=True,
        help="Encoder or ensemble engine to record.",
    )
    parser.add_argument(
        "--splits",
        nargs="+",
        choices=sorted(SPLIT_TO_FIXTURE.keys()),
        default=["gold", "dev", "heldout"],
        help="Fixture splits to include in replay JSON.",
    )
    parser.add_argument("--output-dir", type=Path, default=None, help="Override destination directory.")
    args = parser.parse_args(argv)

    out_path = record_outputs(engine=args.engine, splits=args.splits, output_dir=args.output_dir)
    print(f"Recorded replay for '{args.engine}' -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
