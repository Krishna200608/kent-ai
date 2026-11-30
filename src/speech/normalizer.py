"""Clinical ASR transcript normalization prior to 7-dimension symptom NER."""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

_HOUR_WORDS: Dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}

_HOUR_PATTERN = (
    r"(?:"
    + "|".join(sorted(_HOUR_WORDS.keys(), key=len, reverse=True))
    + r"|1[0-2]|[1-9])"
)

_CLINICIAN_LINE_RE = re.compile(
    r"^\s*(?:doctor|dr\.?|clinician|practitioner|interviewer|nurse|q)\s*:\s*.*$",
    re.IGNORECASE,
)
_PATIENT_PREFIX_RE = re.compile(
    r"^\s*(?:patient|pt\.?|client|a)\s*:\s*",
    re.IGNORECASE,
)

# Standalone hesitation disfluencies (preserves clinical similes like "burning like fire")
_FILLER_HESITATION_RE = re.compile(
    r"\b(?:um+|uh+|er+|ah+|hmm+|you\s+know)\b(?:\s*,\s*)?",
    re.IGNORECASE,
)
_COMMA_LIKE_FILLER_RE = re.compile(
    r",\s*(?:like|i\s+mean|sort\s+of|kind\s+of)\s*,",
    re.IGNORECASE,
)
_REPAIR_ANCHORED_RE = re.compile(
    r"\b(?:in\s+my|on\s+my|around\s+my|worse\s+(?:from|with|when|at|by)|"
    r"better\s+(?:from|with|when|by))\s+[^,.;!?]{1,40}?\s*,?\s*"
    r"\b(?:actually\s+wait|no\s+wait|wait\s+no|sorry\s+wait|sorry\s+i\s+meant)\b\s*,?\s*",
    re.IGNORECASE,
)
_REPAIR_CLAUSE_RE = re.compile(
    r"(?:^|(?<=[,.;!?]\s))[^,.;!?]{1,40}?\s*,?\s*"
    r"\b(?:actually\s+wait|no\s+wait|wait\s+no|sorry\s+wait|sorry\s+i\s+meant)\b\s*,?\s*",
    re.IGNORECASE,
)


def _parse_hour(tok: str) -> str:
    low = tok.strip().lower()
    if low in _HOUR_WORDS:
        return str(_HOUR_WORDS[low])
    return str(int(low)) if low.isdigit() else tok


class SpeechNormalizer:
    """Normalizes spoken clinical transcripts into clean Kent-AI prose."""

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or {}
        self.strip_clinician_turns = bool(self.config.get("strip_clinician_turns", True))
        self.resolve_self_repairs = bool(self.config.get("resolve_self_repairs", True))
        self.strip_fillers = bool(self.config.get("strip_fillers", True))
        self.normalize_spoken_time = bool(self.config.get("normalize_spoken_time", True))

    def strip_clinician_prompts(self, text: str) -> str:
        """Drop labeled clinician/doctor question lines and strip patient label prefixes."""
        lines = text.splitlines()
        if len(lines) == 1 and not (
            re.search(r"\b(?:doctor|clinician|patient|pt)\s*:", text, re.IGNORECASE)
        ):
            return text
        kept: list[str] = []
        for line in lines:
            if _CLINICIAN_LINE_RE.match(line):
                continue
            cleaned = _PATIENT_PREFIX_RE.sub("", line).strip()
            if cleaned:
                kept.append(cleaned)
        return " ".join(kept)

    def apply_self_repairs(self, text: str) -> str:
        """Remove abandoned spoken false starts preceding self-correction cues."""
        out = text
        # Pass 1: anchored symptom/modality correction phrases (keeps leading 'Pain ')
        while True:
            updated = _REPAIR_ANCHORED_RE.sub("", out)
            if updated == out:
                break
            out = updated
        # Pass 2: clause-initial fallback repairs ("left ear, no wait, right ear")
        while True:
            updated = _REPAIR_CLAUSE_RE.sub("", out)
            if updated == out:
                break
            out = updated
        return out

    def remove_fillers(self, text: str) -> str:
        """Strip vocal disfluencies without altering valid similes ('burning like fire')."""
        out = _COMMA_LIKE_FILLER_RE.sub(", ", text)
        out = _FILLER_HESITATION_RE.sub(" ", out)
        return out

    def normalize_times(self, text: str) -> str:
        """Convert spoken clock expressions ('three in the morning') to '3 a.m.'/'4 p.m.'."""
        am_pat = re.compile(
            rf"\b({_HOUR_PATTERN})\s*(?:o['’]?clock\s*)?(?:in\s+the\s+morning|in\s+the\s+forenoon|a\.?\s*m\.?\b)",
            re.IGNORECASE,
        )
        pm_pat = re.compile(
            rf"\b({_HOUR_PATTERN})\s*(?:o['’]?clock\s*)?(?:in\s+the\s+afternoon|in\s+the\s+evening|p\.?\s*m\.?\b)",
            re.IGNORECASE,
        )
        night_pat = re.compile(
            rf"\b({_HOUR_PATTERN})\s*(?:o['’]?clock\s+)?at\s+night\b",
            re.IGNORECASE,
        )

        out = am_pat.sub(lambda m: f"{_parse_hour(m.group(1))} a.m.", text)
        out = pm_pat.sub(lambda m: f"{_parse_hour(m.group(1))} p.m.", out)
        out = night_pat.sub(
            lambda m: (
                f"{_parse_hour(m.group(1))} a.m."
                if 1 <= int(_parse_hour(m.group(1))) <= 5
                else f"{_parse_hour(m.group(1))} p.m."
            ),
            out,
        )
        return out

    def normalize(self, text: str) -> str:
        """Execute full clinical ASR transcript normalization pipeline."""
        if not text or not text.strip():
            return ""

        out = text.strip()
        if self.strip_clinician_turns:
            out = self.strip_clinician_prompts(out)
        if self.strip_fillers:
            out = self.remove_fillers(out)
        if self.resolve_self_repairs:
            out = self.apply_self_repairs(out)
        if self.normalize_spoken_time:
            out = self.normalize_times(out)

        # Clean dangling punctuation/whitespace and avoid 'a.m..' double periods
        out = re.sub(r"\b([ap]\.m\.)\.(?!\.)", r"\1", out, flags=re.IGNORECASE)
        out = re.sub(r"\s+([,.;!?])", r"\1", out)
        out = re.sub(r",\s*,+", ",", out)
        out = re.sub(r"^\s*[,;]+\s*", "", out)
        out = re.sub(r"\s+", " ", out).strip()
        return out
