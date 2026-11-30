"""Shared constants, regex patterns, and dimension mappings for span post-processing."""

from __future__ import annotations

import re
from typing import Dict, List, Set, Tuple

CANONICAL_DIM_KEYS: Tuple[str, ...] = (
    "location",
    "sensation",
    "modality_agg",
    "modality_amel",
    "concomitant",
    "temporal",
    "mental",
)

LABEL_TO_DIM_KEY: Dict[str, str] = {
    "LOC": "location",
    "SEN": "sensation",
    "MOD_AGG": "modality_agg",
    "MOD_AMEL": "modality_amel",
    "CONC": "concomitant",
    "TEMP": "temporal",
    "MENT": "mental",
}

DIM_KEY_TO_LABEL: Dict[str, str] = {v: k for k, v in LABEL_TO_DIM_KEY.items()}

LABEL_KEYS: Tuple[str, ...] = (
    "LOC",
    "SEN",
    "MOD_AGG",
    "MOD_AMEL",
    "CONC",
    "TEMP",
    "MENT",
)

_STOPWORDS: Set[str] = {
    "worse than",
    "worse than that",
    "than that",
    "actually",
    "it's",
    "it is",
    "yes",
    "no",
    "yeah",
    "yep",
    "not really",
    "that's it",
    "nothing else",
    "i feel",
    "i have",
    "patient has",
    "doctor",
    "please",
    "help",
    "thank you",
    "everything",
    "covers it",
    "all of it",
    "that is all",
    "it",
    "that",
    "this",
    "more",
    "much",
    "very",
    "severe",
    "increasing",
    "escalating",
    "terrible",
    "bad",
}

_SENSATION_INDICATORS: Set[str] = {
    "sharp",
    "stab",
    "stabbing",
    "stabs",
    "electric",
    "throbbing",
    "pounding",
    "burning",
    "splitting",
    "pulsating",
    "pulsing",
    "stitching",
    "heavy",
    "tight",
}

_AMEL_MISLABELED_RE = re.compile(
    r"\b(?:better\s+(?:with|from|by|when|after)|reliev\w*\s+by|sooth\w*\s+by|ameliorat\w*)\b",
    re.IGNORECASE,
)

_SUBSUMPTION_STOPWORDS: frozenset[str] = frozenset(
    {
        "i",
        "feel",
        "am",
        "of",
        "to",
        "the",
        "a",
        "an",
        "with",
        "at",
        "in",
        "for",
        "about",
        "by",
        "from",
        "on",
        "when",
        "it",
        "is",
        "are",
        "was",
        "be",
        "being",
        "my",
        "me",
        "and",
        "or",
        "over",
        "around",
        "that",
        "as",
    }
)

_LEADING_BOUNDARY_CONJ_RE = re.compile(
    r"^(?:and|but|or|so|then|to|yet|although|though)\b\s*",
    re.IGNORECASE,
)

_TRIGGER_STOP_RE = re.compile(
    r"\b(?:when|whenever|where|while|because|since|although|though|unless|if|until|"
    r"but|however|so|then|as\s+if)\b|"
    r"\b(?:and|or)\s+(?:i|it|they|he|she|we|you|my|the|get|got|feel|felt|have|had|am|was|keep|kept|become|became|start|started|react|try|lack|prefer|rather|don't|didn't)\b|"
    r"\bi\s+(?:feel|felt|have|had|am|was|get|got|keep|kept|can't|cannot|don't|do)\b",
    re.IGNORECASE,
)

_NON_LOC_PARTICIPLES: Set[str] = {
    "extending",
    "radiating",
    "spreading",
    "moving",
    "passing",
    "going",
    "coming",
    "lasting",
    "occurring",
    "throbbing",
    "pressing",
    "aching",
    "burning",
    "pulsating",
    "stabbing",
}

_BARE_NUMBER_WORDS_RE = re.compile(
    r"^(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\d{1,2})$",
    re.IGNORECASE,
)

_DURATION_TAIL_RE = re.compile(
    r"^(?:\s+(?:to\s+(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\d{1,2})\s+)?)?(?:hours?|days?|weeks?|months?|years?|minutes?)\b",
    re.IGNORECASE,
)

_DEFAULT_FUNCTION_WORDS: Set[str] = {
    "of",
    "to",
    "the",
    "a",
    "an",
    "with",
    "at",
    "in",
    "on",
    "for",
    "about",
    "by",
    "from",
    "that",
    "my",
    "his",
    "her",
    "their",
    "because",
    "as",
    "than",
    "if",
    "when",
    "or",
    "and",
    "but",
    "so",
}

_DEFAULT_BARE_TRIGGERS: Set[str] = {
    "afraid",
    "scared",
    "frightened",
    "terrified",
    "fear",
    "fearful",
    "dread",
    "worry",
    "worried",
    "anxious",
    "apprehensive",
    "poor",
    "weak",
    "low",
    "blank",
    "check",
    "count",
    "rearrange",
    "worse",
    "better",
    "unable",
    "can't",
    "cannot",
    "bear",
    "stand",
    "tolerate",
    "dislike",
    "hate",
}

_DEFAULT_ANATOMICAL_HIERARCHY: Dict[str, List[str]] = {
    "head": ["forehead", "temple", "temples", "scalp", "occiput", "vertex", "jaw"],
    "back": ["shoulder blade", "spine", "lumbar"],
    "eye": ["eyelid", "pupil"],
    "hand": ["palm", "finger", "wrist", "nail", "nails"],
    "foot": ["heel", "sole", "ankle", "toe"],
}
