"""Canonical dimension metadata, terminology mappings, and pluralization helpers.

Re-exports domain dimension metadata from `src.data.dimensions` alongside
dashboard formatting helpers.
"""

from __future__ import annotations

from src.data.dimensions import (
    DIMENSION_MAP,
    KENT_DIMENSIONS_ORDERED,
    RECOMMENDED_DIMENSIONS,
    DimensionMeta,
    get_dimension,
    get_dimension_by_code,
)

__all__ = [
    "DimensionMeta",
    "DIMENSION_MAP",
    "KENT_DIMENSIONS_ORDERED",
    "RECOMMENDED_DIMENSIONS",
    "get_dimension",
    "get_dimension_by_code",
    "get_engine_dimensions_summary",
    "pluralize",
]


def get_engine_dimensions_summary() -> str:
    """Return formatted list of the 7 backend-extracted dimensions for Engine description."""
    labels = [d.label for d in KENT_DIMENSIONS_ORDERED]
    if len(labels) > 1:
        return ", ".join(labels[:-1]) + ", and " + labels[-1]
    return labels[0] if labels else ""


def pluralize(count: int, singular: str, plural: str, include_count: bool = True) -> str:
    """Format count with correct singular/plural inflection.

    Examples:
        pluralize(1, "remedy", "remedies") -> "1 remedy"
        pluralize(5, "remedy", "remedies") -> "5 remedies"
        pluralize(1, "rubric", "rubrics", include_count=False) -> "rubric"
        pluralize(0, "rubric", "rubrics", include_count=True) -> "0 rubrics"
    """
    word = singular if count == 1 else plural
    return f"{count} {word}" if include_count else word
