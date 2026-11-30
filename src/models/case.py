"""Backward-compatible re-export shim for typed ClinicalCase schema."""

from __future__ import annotations

from src.data.case_schema import CANONICAL_DIMENSIONS, ClinicalCase

__all__ = ["CANONICAL_DIMENSIONS", "ClinicalCase"]
