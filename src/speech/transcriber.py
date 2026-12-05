"""Local faster-whisper speech recognizer with lazy model init and word confidence tracking."""

from __future__ import annotations

import logging
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Union

from src.config import get_speech_config
from src.speech.normalizer import SpeechNormalizer

logger = logging.getLogger("speech.transcriber")


@dataclass
class WordToken:
    """Single transcribed word with timestamps and ASR posterior probability."""

    word: str
    start: float
    end: float
    probability: float


@dataclass
class TranscriptionResult:
    """Structured output returned by local ASR transcription + clinical normalization."""

    raw_text: str
    normalized_text: str
    language: str = "en"
    duration_seconds: float = 0.0
    words: List[WordToken] = field(default_factory=list)
    avg_confidence: float = 1.0
    backend: str = "faster-whisper"
    segments: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class SpeechExtractionOutput:
    """Combined speech ASR transcription and 7-dimension symptom extraction result."""

    transcription: TranscriptionResult
    profile: Any
    span_confidences: Dict[str, float] = field(default_factory=dict)
    combined_confidence_by_dim: Dict[str, float] = field(default_factory=dict)


class SpeechTranscriber:
    """Lazy-loading local faster-whisper wrapper tuned for homeopathic intake audio."""

    def __init__(
        self,
        model: Optional[Any] = None,
        config: Optional[Dict[str, Any]] = None,
        normalizer: Optional[SpeechNormalizer] = None,
        mock_mode: bool = False,
    ) -> None:
        """Initialize SpeechTranscriber without eagerly downloading ASR weights.

        Args:
            model: Optional pre-instantiated WhisperModel (or compatible test stub).
            config: Speech config dict overriding configs/speech.yaml.
            normalizer: Optional SpeechNormalizer instance.
            mock_mode: If True, returns deterministic mock transcripts without loading models.
        """
        full_cfg = config or get_speech_config()
        asr_cfg = full_cfg.get("asr", full_cfg)
        norm_cfg = full_cfg.get("normalization", {})

        self.model_size = str(asr_cfg.get("model_size", "small.en"))
        self.device = str(asr_cfg.get("device", "cpu"))
        self.compute_type = str(asr_cfg.get("compute_type", "int8"))
        self.beam_size = int(asr_cfg.get("beam_size", 5))
        self.language = str(asr_cfg.get("language", "en"))
        self.vad_filter = bool(asr_cfg.get("vad_filter", True))
        self.word_timestamps = bool(asr_cfg.get("word_timestamps", True))
        self.initial_prompt = str(asr_cfg.get("initial_prompt", "")).strip() or None

        self.normalizer = normalizer or SpeechNormalizer(config=norm_cfg)
        self.mock_mode = mock_mode
        self._model = model

    def _ensure_model(self) -> Any:
        """Lazily load faster_whisper.WhisperModel on first transcription call."""
        if self._model is not None:
            return self._model
        from faster_whisper import WhisperModel

        logger.info(
            "Loading faster-whisper model '%s' (device=%s, compute_type=%s)...",
            self.model_size,
            self.device,
            self.compute_type,
        )
        self._model = WhisperModel(
            self.model_size,
            device=self.device,
            compute_type=self.compute_type,
        )
        return self._model

    def transcribe_audio(
        self,
        audio_input: Union[str, Path, bytes, BinaryIO],
        initial_prompt: Optional[str] = None,
    ) -> TranscriptionResult:
        """Transcribe an audio file path, raw bytes, or binary stream locally."""
        if self.mock_mode:
            raw = "I have throbbing forehead pain every morning, worse alone, better with rest."
            norm = self.normalizer.normalize(raw)
            toks = [
                WordToken(word=w, start=i * 0.3, end=(i + 1) * 0.3, probability=0.92)
                for i, w in enumerate(norm.split())
            ]
            return TranscriptionResult(
                raw_text=raw,
                normalized_text=norm,
                language=self.language,
                duration_seconds=round(len(toks) * 0.3, 2),
                words=toks,
                avg_confidence=0.92,
                backend="mock",
                segments=[{"start": 0.0, "end": round(len(toks) * 0.3, 2), "text": raw}],
            )

        temp_path: Optional[Path] = None
        try:
            if isinstance(audio_input, (str, Path)):
                audio_path = Path(audio_input)
                if not audio_path.exists():
                    raise FileNotFoundError(f"Audio file not found: {audio_path}")
            else:
                suffix = ".wav"
                if hasattr(audio_input, "name") and getattr(audio_input, "name"):
                    ext = Path(str(audio_input.name)).suffix
                    if ext:
                        suffix = ext
                raw_bytes = bytes(audio_input) if isinstance(audio_input, (bytes, bytearray)) else audio_input.read()
                if not raw_bytes:
                    raise ValueError("Audio input buffer is empty.")
                if hasattr(audio_input, "seek"):
                    try:
                        audio_input.seek(0)
                    except Exception as err:
                        logger.debug("Could not rewind audio buffer stream: %s", err)
                fd, tmp_name = tempfile.mkstemp(suffix=suffix)
                os.close(fd)
                temp_path = Path(tmp_name)
                temp_path.write_bytes(raw_bytes)
                audio_path = temp_path

            model = self._ensure_model()
            prompt = initial_prompt if initial_prompt is not None else self.initial_prompt
            segments_iter, info = model.transcribe(
                str(audio_path),
                beam_size=self.beam_size,
                language=self.language,
                vad_filter=self.vad_filter,
                word_timestamps=self.word_timestamps,
                initial_prompt=prompt,
            )

            segments_out: List[Dict[str, Any]] = []
            word_tokens: List[WordToken] = []
            text_chunks: List[str] = []

            for seg in segments_iter:
                seg_text = str(getattr(seg, "text", "")).strip()
                if seg_text:
                    text_chunks.append(seg_text)
                segments_out.append(
                    {
                        "start": float(getattr(seg, "start", 0.0) or 0.0),
                        "end": float(getattr(seg, "end", 0.0) or 0.0),
                        "text": seg_text,
                    }
                )
                for w in getattr(seg, "words", None) or []:
                    w_txt = str(getattr(w, "word", "")).strip()
                    if not w_txt:
                        continue
                    word_tokens.append(
                        WordToken(
                            word=w_txt,
                            start=float(getattr(w, "start", 0.0) or 0.0),
                            end=float(getattr(w, "end", 0.0) or 0.0),
                            probability=float(getattr(w, "probability", 1.0) or 0.0),
                        )
                    )

            raw_text = " ".join(text_chunks).strip()
            normalized_text = self.normalizer.normalize(raw_text)
            avg_conf = float(sum(w.probability for w in word_tokens) / len(word_tokens)) if word_tokens else 1.0
            return TranscriptionResult(
                raw_text=raw_text,
                normalized_text=normalized_text,
                language=str(getattr(info, "language", self.language) or self.language),
                duration_seconds=float(getattr(info, "duration", 0.0) or 0.0),
                words=word_tokens,
                avg_confidence=round(avg_conf, 4),
                backend="faster-whisper",
                segments=segments_out,
            )
        finally:
            if temp_path is not None and temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError as err:
                    logger.debug("Failed to remove temp audio file %s: %s", temp_path, err)

    @staticmethod
    def get_span_asr_confidence(result: TranscriptionResult, span_text: str) -> float:
        """Compute average ASR word confidence for an extracted clinical symptom span."""
        if not result.words or not span_text:
            return float(result.avg_confidence)

        span_tokens = re.findall(r"\w+", span_text.lower())
        if not span_tokens:
            return float(result.avg_confidence)

        word_probs: Dict[str, List[float]] = {}
        for wt in result.words:
            for tok in re.findall(r"\w+", wt.word.lower()):
                word_probs.setdefault(tok, []).append(float(wt.probability))

        matched: List[float] = []
        for st_tok in span_tokens:
            probs = word_probs.get(st_tok)
            if probs:
                matched.append(sum(probs) / len(probs))

        if not matched:
            return float(result.avg_confidence)
        return round(float(sum(matched) / len(matched)), 4)


def run_speech_extraction(
    profile_extractor: Any,
    audio_input: Union[str, Path, bytes, BinaryIO],
    transcriber: Optional[SpeechTranscriber] = None,
    section_id: Optional[int] = None,
    initial_prompt: Optional[str] = None,
    mock_mode: bool = False,
) -> SpeechExtractionOutput:
    """Transcribe audio locally, normalize clinical text, extract 7 dims, and fuse ASR×NER confidence."""
    from src.models.case import CANONICAL_DIMENSIONS

    asr = transcriber or SpeechTranscriber(mock_mode=mock_mode)
    transcription = asr.transcribe_audio(audio_input, initial_prompt=initial_prompt)
    text_for_ner = transcription.normalized_text or transcription.raw_text
    profile = profile_extractor(text_for_ner, section_id=section_id)

    raw_spans = getattr(profile, "raw_entities", []) or []
    ner_lookup: Dict[str, float] = {}
    for sp in raw_spans:
        t_low = str(sp.get("text", "")).strip().lower()
        c_val = sp.get("score") if sp.get("score") is not None else sp.get("confidence")
        if t_low and c_val is not None:
            ner_lookup[t_low] = float(c_val)

    span_confidences: Dict[str, float] = {}
    combined_by_dim: Dict[str, float] = {}

    for dim_key in CANONICAL_DIMENSIONS:
        vals = getattr(profile, dim_key, []) or []
        dim_confs: List[float] = []
        for val in vals:
            v_low = str(val).strip().lower()
            if not v_low:
                continue
            ner_c = ner_lookup.get(v_low)
            asr_c = SpeechTranscriber.get_span_asr_confidence(transcription, v_low)
            fused_raw = asr_c * ner_c if ner_c is not None else asr_c
            fused = round(max(0.0, min(1.0, fused_raw)), 4)
            span_confidences[v_low] = fused
            dim_confs.append(fused)
        if dim_confs:
            combined_by_dim[dim_key] = round(min(dim_confs), 4)

    return SpeechExtractionOutput(
        transcription=transcription,
        profile=profile,
        span_confidences=span_confidences,
        combined_confidence_by_dim=combined_by_dim,
    )
