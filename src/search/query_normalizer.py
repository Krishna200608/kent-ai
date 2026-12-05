"""Backward-compatible re-export shim for clinical phrase normalization (WP8)."""

from __future__ import annotations

from src.models.query_normalizer import (
    is_valid_query_span,
    load_rubric_phrase_map,
    normalize_query_phrase,
)

__all__ = [
    "load_rubric_phrase_map",
    "is_valid_query_span",
    "normalize_query_phrase",
]
