"""Tests for WP10 read-only training-data span quality audit."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.audit_span_quality import audit_records, format_audit_report, main


def test_audit_exits_zero_when_jsonl_files_absent(tmp_path: Path, capsys):
    """Missing processed JSONL splits must exit cleanly with code 0."""
    rc = main(["--data-dir", str(tmp_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "No processed JSONL files found" in out


def test_audit_reports_metrics_and_recommendations_on_short_and_dangling_spans(
    tmp_path: Path, capsys
):
    """Audit detects short MENT spans, dangling endings, and can't-clauses and prints recommendations."""
    sample_records = [
        {
            "case_id": "c1",
            "narrative": "I can't sit still and am afraid of the dark.",
            "entities": [
                {"text": "afraid of", "label": "MENT", "start": 27, "end": 36},
                {"text": "sit still", "label": "MENT", "start": 8, "end": 17},
                {"text": "can't sit still", "label": "MENT", "start": 2, "end": 17},
            ],
        },
        {
            "case_id": "c2",
            "narrative": "Shivering followed by heat in chest.",
            "entities": [
                {"text": "followed by", "label": "TEMP", "start": 10, "end": 21},
                {"text": "chest", "label": "LOC", "start": 30, "end": 35},
            ],
        },
    ]
    train_path = tmp_path / "train.jsonl"
    train_path.write_text(
        "\n".join(json.dumps(rec) for rec in sample_records) + "\n",
        encoding="utf-8",
    )

    rc = main(["--data-dir", str(tmp_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Training-data span audit (train.jsonl)" in out
    assert "MENT" in out
    assert "Recommendations" in out
    assert "clause-level span" in out
    assert "case_generator.py" in out

    summary = audit_records(sample_records)
    assert summary["per_label"]["MENT"]["median_tokens"] == 2.0
    assert summary["per_label"]["MENT"]["cant_negated_count"] == 2
    assert summary["per_label"]["MENT"]["function_word_endings"] == 1
    assert summary["per_label"]["TEMP"]["function_word_endings"] == 1
    report = format_audit_report([train_path], summary)
    assert "case_generator.py" in report
