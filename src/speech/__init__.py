"""Local Speech-to-Text ASR and clinical transcript normalization package."""

from __future__ import annotations

from src.speech.normalizer import SpeechNormalizer
from src.speech.transcriber import (
    SpeechExtractionOutput,
    SpeechTranscriber,
    TranscriptionResult,
    WordToken,
)

__all__ = [
    "SpeechExtractionOutput",
    "SpeechNormalizer",
    "SpeechTranscriber",
    "TranscriptionResult",
    "WordToken",
]
