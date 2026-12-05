"""Single source of truth for Kent-AI clinical decision-support constants (Phase 14 & UI Overhaul).

Holds:
- 7 canonical dimensions (key, label, hint, order, recommended flag, paramount flag)
- Repertory grade weights and typography conventions
- Repertory scope definitions and rubric counts
- Configured LLM model display name and git version
- Formatting helpers for breadcrumbs and labels
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
import re
import subprocess
from typing import Any, Dict, List, Optional

from src.config import get_chatbot_config

logger = logging.getLogger("dashboard.constants")

# -----------------------------------------------------------------------------
# App Version & Git Short SHA
# -----------------------------------------------------------------------------
APP_VERSION = "2.0.0"


def _get_git_sha() -> str:
    """Retrieve current git short SHA or fallback to fixed release tag."""
    try:
        root = Path(__file__).resolve().parent.parent.parent
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(root),
            stderr=subprocess.DEVNULL,
            timeout=1.0,
        )
        return out.decode("ascii").strip()
    except Exception:
        return "81da876"


GIT_SHA = _get_git_sha()


# -----------------------------------------------------------------------------
# Configured Model Display Name (derived from configs/chatbot.yaml)
# -----------------------------------------------------------------------------
def _load_model_display_name() -> str:
    """Derive clean human-readable model name from configured chatbot.yaml."""
    model_raw = "llama3:8b"
    try:
        data = get_chatbot_config() or {}
        model_raw = data.get("chatbot", {}).get("model", model_raw)
    except Exception as err:
        logger.warning("Failed to load chatbot.yaml for model display name: %s", err)

    # Normalize e.g. "llama3:8b" -> "Llama 3 8B", "llama3.1:8b" -> "Llama 3.1 8B"
    if "llama3.1" in model_raw.lower():
        return "Llama 3.1 8B"
    elif "llama3" in model_raw.lower():
        return "Llama 3 8B"
    elif "biomistral" in model_raw.lower():
        return "BioMistral 7B"
    elif "qwen" in model_raw.lower():
        return "Qwen 2.5 7B"
    return model_raw.replace(":", " ").title()


MODEL_DISPLAY_NAME = _load_model_display_name()


# -----------------------------------------------------------------------------
# Repertory Grade Weights & Repertory Conventions
# Grade 3 = bold, Grade 2 = italic, Grade 1 = roman
# -----------------------------------------------------------------------------
GRADE_WEIGHTS: Dict[int, float] = {
    3: 3.0,
    2: 2.0,
    1: 1.0,
}

GRADE_LABELS: Dict[int, str] = {
    3: "Grade 3 (Bold · Confirmed)",
    2: "Grade 2 (Italic · Qualified)",
    1: "Grade 1 (Roman · Observed)",
}


# -----------------------------------------------------------------------------
# Evaluation Benchmark Metrics (Single Source of Truth)
# -----------------------------------------------------------------------------
EVALUATION_METRICS: Dict[str, Dict[str, str]] = {
    "token_f1": {
        "label": "Strict Token BIO F1 (BioLinkBERT, N=1,973)",
        "value": "34.86%",
        "plain_explanation": "Exact SeqEval span + dimension F1 across 1,973 held-out test cases (BioLinkBERT 34.86%, PubMedBERT 34.72%, ClinicalBERT 33.40%).",
    },
    "set_f1": {
        "label": "7-Dim Set F1 (Ensemble / BioMistral-7B)",
        "value": "46.1% / 47.6%",
        "plain_explanation": "Jaccard >= 0.50 entity-set F1 across 1,973 held-out cases (Multi-Model Ensemble 46.10% at 100% grounding; BioMistral-7B QLoRA 47.59%).",
    },
    "recall_at_20": {
        "label": "Top-20 MIND Rubric Recall (N=1,973)",
        "value": "41.56%",
        "plain_explanation": "How often the ground-truth MIND rubric is retrieved within the top 20 results from extracted symptoms (PubMedBERT 41.56%, BioLinkBERT 41.46%, BioMistral-7B 37.66%).",
    },
    "mrr": {
        "label": "Mean Reciprocal Rank (MRR, N=1,973)",
        "value": "0.190",
        "plain_explanation": "Average reciprocal rank of the ground-truth rubric over 1,973 held-out queries (BioMistral-7B 0.1904, PubMedBERT 0.1815, BioLinkBERT 0.1798).",
    },
}


# -----------------------------------------------------------------------------
# Scope Definitions (Single Source of Truth)
# -----------------------------------------------------------------------------
SCOPE_MIND = "MIND focus"
SCOPE_ALL = "All chapters"

SCOPE_MIND_COUNT = 4933
SCOPE_ALL_COUNT = 74513

SCOPE_DEFINITIONS: Dict[str, Dict[str, Any]] = {
    SCOPE_MIND: {
        "label": "MIND focus",
        "short_label": "MIND",
        "count": SCOPE_MIND_COUNT,
        "caption": "4,933 rubrics",
        "full_label": "MIND Chapter Focus (4,933 rubrics)",
        "chapter_id": 1,
    },
    SCOPE_ALL: {
        "label": "All chapters",
        "short_label": "All Chapters",
        "count": SCOPE_ALL_COUNT,
        "caption": "74,513 rubrics",
        "full_label": "All 37 Chapters (74,513 rubrics)",
        "chapter_id": None,
    },
}


# -----------------------------------------------------------------------------
# Specificity Tag Thresholds
# -----------------------------------------------------------------------------
SPECIFICITY_SPECIFIC_MAX = 20
SPECIFICITY_BROAD_MIN = 80


def get_rubric_specificity(remedy_count: int) -> str:
    """Classify rubric specificity based on cataloged remedy count."""
    if remedy_count <= SPECIFICITY_SPECIFIC_MAX:
        return "Specific"
    elif remedy_count >= SPECIFICITY_BROAD_MIN:
        return "Broad"
    return "Moderate"


# -----------------------------------------------------------------------------
# 7 Canonical Symptom Dimensions
# -----------------------------------------------------------------------------
@dataclass(frozen=True)
class CanonicalDimension:
    """Canonical clinical symptom dimension specification."""

    key: str
    label: str
    hint: str
    code: str
    internal_key: str
    is_recommended: bool = False
    is_paramount: bool = False


# Canonical Dimension Master Reference
CANONICAL_DIMENSIONS_ORDERED: List[CanonicalDimension] = [
    CanonicalDimension(
        key="mental",
        label="Mental/Emotional",
        hint="Mood, fears, behaviour",
        code="MENT",
        internal_key="mental",
        is_recommended=True,
        is_paramount=True,
    ),
    CanonicalDimension(
        key="location",
        label="Location",
        hint="Where in the body",
        code="LOC",
        internal_key="location",
        is_recommended=False,
    ),
    CanonicalDimension(
        key="sensation",
        label="Sensation",
        hint="What it feels like",
        code="SEN",
        internal_key="sensation",
        is_recommended=False,
    ),
    CanonicalDimension(
        key="worse",
        label="Worse from",
        hint="What aggravates it",
        code="MOD_AGG",
        internal_key="modality_agg",
        is_recommended=False,
    ),
    CanonicalDimension(
        key="better",
        label="Better from",
        hint="What relieves it",
        code="MOD_AMEL",
        internal_key="modality_amel",
        is_recommended=True,
    ),
    CanonicalDimension(
        key="concomitant",
        label="Concomitants",
        hint="Accompanying symptoms",
        code="CONC",
        internal_key="concomitant",
        is_recommended=False,
    ),
    CanonicalDimension(
        key="time",
        label="Time pattern",
        hint="When it occurs",
        code="TEMP",
        internal_key="temporal",
        is_recommended=True,
    ),
]

# Quick key-to-dimension mapping
CANONICAL_DIMENSION_MAP: Dict[str, CanonicalDimension] = {d.key: d for d in CANONICAL_DIMENSIONS_ORDERED}
INTERNAL_TO_CANONICAL: Dict[str, str] = {d.internal_key: d.key for d in CANONICAL_DIMENSIONS_ORDERED}
CANONICAL_TO_INTERNAL: Dict[str, str] = {d.key: d.internal_key for d in CANONICAL_DIMENSIONS_ORDERED}
# Map legacy/internal database keys to canonical dimensions
for d in CANONICAL_DIMENSIONS_ORDERED:
    CANONICAL_DIMENSION_MAP[d.internal_key] = d


def get_canonical_dimensions(scope: str = SCOPE_MIND) -> List[CanonicalDimension]:
    """Return ordered canonical dimensions according to repertory scope.

    When scope is MIND, Mental/Emotional is ordered first and marked paramount.
    When scope is All Chapters, anatomical/physical order is used.
    """
    is_mind = "mind" in str(scope).lower()
    if is_mind:
        # Mental/Emotional first, then physical and modalities
        return CANONICAL_DIMENSIONS_ORDERED
    else:
        # Standard physical-generals sequence: Location, Sensation, Worse, Better, Concomitant, Time, Mental
        order = [
            "location",
            "sensation",
            "worse",
            "better",
            "concomitant",
            "time",
            "mental",
        ]
        return [CANONICAL_DIMENSION_MAP[k] for k in order]


# -----------------------------------------------------------------------------
# Rubric Hierarchy Path Formatter
# Resolves breadcrumbs with ' › ' and repairs dropped trailing dot (e.g. '4 a.m' -> '4 a.m.')
# -----------------------------------------------------------------------------
_TIME_ABBR_RE = re.compile(r"\b([0-9]{1,2}(?::[0-9]{2})?\s*(?:a\.m|p\.m))\b(?!\.)", re.IGNORECASE)


def format_rubric_path(path: str) -> str:
    """Format repertory hierarchy path with ' › ' breadcrumbs and repair OCR trailing time dots.

    Does not mutate underlying database or data objects; runs solely at render time.
    Examples:
    - 'MIND > ANXIETY > night > 4 a.m' -> 'MIND › ANXIETY › night › 4 a.m.'
    - 'HEAD > PAIN > forehead' -> 'HEAD › PAIN › forehead'
    """
    if not path:
        return ""

    p = str(path).strip()
    # Normalize chevron separators
    p = p.replace(" > ", " › ").replace(">", " › ")
    # Clean redundant spaces around breadcrumb
    p = re.sub(r"\s*›\s*", " › ", p)

    # Repair dropped trailing dot on time abbreviations e.g. "4 a.m" -> "4 a.m."
    p = _TIME_ABBR_RE.sub(r"\1.", p)

    return p


# -----------------------------------------------------------------------------
# Kent Printed Page Provenance Helper (Read-only UI lookup cache)
# -----------------------------------------------------------------------------
_SECTION_PAGE_CACHE: Dict[str, Dict[int, tuple[int, int]]] = {}
_RUBRIC_PAGE_CACHE: Dict[tuple[str, int], str] = {}


def get_rubric_page_label(
    db: Any,
    rubric_id: Any,
    rubric: Optional[Dict[str, Any]] = None,
) -> str:
    """Resolve printed Kent Repertory page citation (e.g. 'Kent p. 42') without mutating DAL."""
    if isinstance(rubric, dict):
        if rubric.get("printed_page"):
            return f"Kent p. {rubric['printed_page']}"
        if rubric.get("page_label"):
            return str(rubric["page_label"])

    if db is None or rubric_id is None:
        return ""

    try:
        r_id = int(str(rubric_id).replace("rubric_", "").strip())
    except (ValueError, TypeError):
        return ""

    db_key = str(getattr(db, "db_path", id(db)))
    cache_key = (db_key, r_id)
    if cache_key in _RUBRIC_PAGE_CACHE:
        return _RUBRIC_PAGE_CACHE[cache_key]

    try:
        if db_key not in _SECTION_PAGE_CACHE and hasattr(db, "get_sections"):
            sec_map: Dict[int, tuple[int, int]] = {}
            for sec in db.get_sections() or []:
                s_id = sec.get("id")
                p_start = sec.get("printed_start")
                pdf_start = sec.get("pdf_start")
                if s_id is not None and p_start is not None and pdf_start is not None:
                    sec_map[int(s_id)] = (int(p_start), int(pdf_start))
            _SECTION_PAGE_CACHE[db_key] = sec_map

        row = rubric if (isinstance(rubric, dict) and rubric.get("start_pdf_page") is not None) else None
        if row is None and hasattr(db, "get_rubric_by_id"):
            row = db.get_rubric_by_id(r_id)

        if not isinstance(row, dict):
            _RUBRIC_PAGE_CACHE[cache_key] = ""
            return ""

        start_pdf = row.get("start_pdf_page")
        if start_pdf is None:
            _RUBRIC_PAGE_CACHE[cache_key] = ""
            return ""

        end_pdf = row.get("end_pdf_page") or start_pdf
        sec_id = row.get("section_id")
        sec_offsets = _SECTION_PAGE_CACHE.get(db_key, {})

        if sec_id is not None and int(sec_id) in sec_offsets:
            printed_start, pdf_start = sec_offsets[int(sec_id)]
            p1 = printed_start + (int(start_pdf) - pdf_start)
            p2 = printed_start + (int(end_pdf) - pdf_start)
            label = f"Kent pp. {p1}-{p2}" if p2 > p1 else f"Kent p. {p1}"
        else:
            label = f"PDF p. {int(start_pdf)}"

        _RUBRIC_PAGE_CACHE[cache_key] = label
        return label
    except Exception as err:
        logger.debug("Failed to resolve rubric page label for %s: %s", rubric_id, err)
        return ""
