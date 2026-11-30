"""SQLite connection helpers and typed domain records for Kent's Repertory."""

from __future__ import annotations

import contextlib
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Generator, Optional, Union


def get_db_path(explicit_path: Optional[Union[str, Path]] = None) -> Path:
    """Resolve the path to the Kent repertory SQLite database file.

    Search order:
    1. Explicit path parameter (if provided)
    2. KENT_DB_PATH environment variable
    3. data/raw/repertory.sqlite (relative to repository root)
    4. kent_public_edition/repertory.sqlite (relative to repository root)

    Returns:
        Absolute Path to existing repertory.sqlite database.

    Raises:
        FileNotFoundError: If the database cannot be located in standard paths.
    """
    if explicit_path:
        path = Path(explicit_path).resolve()
        if path.is_file():
            return path
        raise FileNotFoundError(f"Specified database file not found: {path}")

    env_path = os.environ.get("KENT_DB_PATH")
    if env_path:
        path = Path(env_path).resolve()
        if path.is_file():
            return path
        raise FileNotFoundError(f"Database from KENT_DB_PATH not found: {path}")

    current = Path(__file__).resolve().parent
    search_dirs = [current] + list(current.parents)
    for directory in search_dirs:
        candidate_raw = directory / "data" / "raw" / "repertory.sqlite"
        if candidate_raw.is_file():
            return candidate_raw.resolve()
        candidate_raw_bundle = directory / "data" / "raw" / "kent_public_edition" / "repertory.sqlite"
        if candidate_raw_bundle.is_file():
            return candidate_raw_bundle.resolve()
        candidate_public = directory / "kent_public_edition" / "repertory.sqlite"
        if candidate_public.is_file():
            return candidate_public.resolve()

    raise FileNotFoundError(
        "Could not find repertory.sqlite in data/raw/ or kent_public_edition/. "
        "Set KENT_DB_PATH environment variable or initialize the data layer."
    )


@contextlib.contextmanager
def get_connection(
    db_path: Optional[Union[str, Path]] = None,
) -> Generator[sqlite3.Connection, None, None]:
    """Provide a read-only SQLite database connection context.

    Args:
        db_path: Optional path override for repertory.sqlite.

    Yields:
        Read-only sqlite3.Connection with Row row_factory and query_only mode.
    """
    resolved_path = get_db_path(db_path)
    uri_path = resolved_path.as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri_path, uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    try:
        yield conn
    finally:
        conn.close()


@dataclass(frozen=True)
class Section:
    """Represents a major anatomical/symptom chapter section in Kent's Repertory."""

    id: int
    name: str
    printed_start: Optional[int]
    printed_end: Optional[int]
    pdf_start: Optional[int]
    pdf_end: Optional[int]
    group_name: Optional[str]
    rubric_count: int


@dataclass(frozen=True)
class Rubric:
    """Represents an individual clinical rubric in the repertory tree."""

    id: int
    parent_id: Optional[int]
    section_id: int
    depth: int
    label: str
    path: str
    text: Optional[str]
    start_pdf_page: Optional[int]
    end_pdf_page: Optional[int]
    order_index: Optional[int]


@dataclass(frozen=True)
class RemedyEntry:
    """Represents a homeopathic remedy associated with a rubric."""

    remedy_id: Optional[int]
    rubric_id: int
    abbreviation: Optional[str]
    full_name: Optional[str]
    normalized: Optional[str]
    grade: int  # 3 = Bold/Caps, 2 = Italic, 1 = Plain/Roman
    grade_basis: Optional[str]
    confidence: Optional[float]
