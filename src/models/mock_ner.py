"""Deterministic keyword-based mock entity extractor for offline testing."""

from __future__ import annotations

from typing import Any, Dict, List

_MOCK_ENTITY_PATTERNS: Dict[str, List[str]] = {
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


def mock_extract_entities(text: str) -> List[Dict[str, Any]]:
    """Return deterministic keyword-matched BIO entities without loading transformer weights."""
    extracted: List[Dict[str, Any]] = []
    text_lower = text.lower()

    for label, keywords in _MOCK_ENTITY_PATTERNS.items():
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

    extracted.sort(key=lambda e: e["start"])
    return extracted
