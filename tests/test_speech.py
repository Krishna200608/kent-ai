"""TDD tests for local speech ASR transcription, clinical transcript normalization, and 7-dim extraction."""

from __future__ import annotations

import pytest


class TestSpeechNormalizer:
    """Verify clinical ASR transcript normalization before 7-dimension NER."""

    def test_normalizes_spoken_times_and_strips_disfluency_fillers(self):
        from src.speech.normalizer import SpeechNormalizer

        norm = SpeechNormalizer()
        raw = "um i wake up around three in the morning and uh feel worse at eleven am and four in the evening"
        cleaned = norm.normalize(raw)

        assert "3 a.m." in cleaned
        assert "11 a.m." in cleaned
        assert "4 p.m." in cleaned
        assert "um " not in f" {cleaned.lower()} "
        assert " uh " not in f" {cleaned.lower()} "

    def test_preserves_clinical_similes_while_stripping_comma_fillers(self):
        from src.speech.normalizer import SpeechNormalizer

        norm = SpeechNormalizer()
        raw = "It feels burning like fire, you know, like, sharp stitching needles"
        cleaned = norm.normalize(raw)

        assert "burning like fire" in cleaned.lower()
        assert "you know" not in cleaned.lower()

    def test_resolves_spoken_self_repairs(self):
        from src.speech.normalizer import SpeechNormalizer

        norm = SpeechNormalizer()
        raw1 = "Pain in my left side, actually wait, my right temple, worse from heat, no wait, worse from cold."
        cleaned1 = norm.normalize(raw1)

        assert "right temple" in cleaned1.lower()
        assert "left side" not in cleaned1.lower()
        assert "worse from cold" in cleaned1.lower()
        assert "worse from heat" not in cleaned1.lower()

    def test_strips_clinician_turns_and_keeps_patient_statements(self):
        from src.speech.normalizer import SpeechNormalizer

        norm = SpeechNormalizer()
        transcript = (
            "Doctor: Can you describe the headache and does light bother you?\n"
            "Patient: Severe throbbing forehead pain and photophobia.\n"
            "Clinician: When is it worst?\n"
            "Pt: Worse at three in the morning."
        )
        cleaned = norm.normalize(transcript)

        assert "Can you describe" not in cleaned
        assert "When is it worst" not in cleaned
        assert "Severe throbbing forehead pain" in cleaned
        assert "3 a.m." in cleaned


class TestSpeechTranscriberAndPipelineIntegration:
    """Verify faster-whisper wrapper, lazy init, word confidence propagation, and audio->7-dim pipeline."""

    def test_speech_config_loads_cleanly(self):
        from src.config import get_speech_config

        cfg = get_speech_config()
        assert cfg["asr"]["backend"] == "faster-whisper"
        assert cfg["asr"]["compute_type"] == "int8"

    def test_transcriber_mock_mode_and_lazy_init(self):
        from src.speech.transcriber import SpeechTranscriber

        tr = SpeechTranscriber(mock_mode=True)
        assert tr._model is None
        res = tr.transcribe_audio(b"RIFF0000WAVEfmt ")
        assert res.normalized_text
        assert 0.0 < res.avg_confidence <= 1.0
        assert len(res.words) > 0

    def test_transcriber_injected_model_propagates_word_confidence(self, tmp_path):
        from src.speech.transcriber import SpeechTranscriber

        class FakeWord:
            def __init__(self, word, start, end, probability):
                self.word = word
                self.start = start
                self.end = end
                self.probability = probability

        class FakeSegment:
            def __init__(self):
                self.text = " uh throbbing forehead with photophobia at three in the morning "
                self.start = 0.0
                self.end = 3.2
                self.words = [
                    FakeWord("uh", 0.0, 0.2, 0.90),
                    FakeWord("throbbing", 0.2, 0.8, 0.96),
                    FakeWord("forehead", 0.8, 1.3, 0.95),
                    FakeWord("with", 1.3, 1.5, 0.99),
                    FakeWord("photophobia", 1.5, 2.2, 0.45),
                    FakeWord("at", 2.2, 2.4, 0.95),
                    FakeWord("three", 2.4, 2.6, 0.92),
                    FakeWord("in", 2.6, 2.7, 0.98),
                    FakeWord("the", 2.7, 2.8, 0.99),
                    FakeWord("morning", 2.8, 3.2, 0.94),
                ]

        class FakeWhisperModel:
            def transcribe(self, audio_path, **kwargs):
                info = type("Info", (), {"language": "en", "duration": 3.2})()
                return [FakeSegment()], info

        wav_file = tmp_path / "sample.wav"
        wav_file.write_bytes(b"RIFF0000WAVE")

        tr = SpeechTranscriber(model=FakeWhisperModel(), mock_mode=False)
        result = tr.transcribe_audio(wav_file)

        assert "uh" not in f" {result.normalized_text.lower()} "
        assert "3 a.m." in result.normalized_text
        assert tr.get_span_asr_confidence(result, "throbbing") == pytest.approx(0.96, abs=1e-3)
        assert tr.get_span_asr_confidence(result, "photophobia") == pytest.approx(0.45, abs=1e-3)

    def test_pipeline_extract_profile_from_audio_propagates_combined_confidence(self):
        from src.pipeline.orchestrator import PipelineOrchestrator
        from src.speech.transcriber import SpeechTranscriber, TranscriptionResult, WordToken

        class FixedTranscriber(SpeechTranscriber):
            def transcribe_audio(self, audio_input, initial_prompt=None):
                return TranscriptionResult(
                    raw_text="throbbing forehead every morning with nausea",
                    normalized_text="throbbing forehead every morning with nausea.",
                    language="en",
                    duration_seconds=2.5,
                    words=[
                        WordToken("throbbing", 0.0, 0.5, 0.90),
                        WordToken("forehead", 0.5, 1.0, 0.95),
                        WordToken("every", 1.0, 1.2, 0.99),
                        WordToken("morning", 1.2, 1.6, 0.92),
                        WordToken("with", 1.6, 1.8, 0.99),
                        WordToken("nausea", 1.8, 2.4, 0.50),
                    ],
                    avg_confidence=0.875,
                    backend="mock",
                    segments=[],
                )

        orch = PipelineOrchestrator(mock_mode=True)
        out = orch.extract_profile_from_audio(
            b"fake-audio",
            transcriber=FixedTranscriber(mock_mode=True),
        )
        assert "forehead" in out.profile.location
        assert "throbbing" in out.profile.sensation
        assert "nausea" in out.profile.concomitant
        # Combined confidence = ASR * NER (< ASR max, specifically ~0.50 * 0.95 = 0.475 for nausea)
        assert out.span_confidences["nausea"] < 0.55
        assert out.span_confidences["forehead"] > 0.80

    def test_hybrid_pipeline_extract_profile_from_audio(self):
        from src.models.hybrid_pipeline import HybridPipelineOrchestrator
        from src.speech.transcriber import SpeechTranscriber

        hybrid = HybridPipelineOrchestrator(mock_mode=True)
        out = hybrid.extract_profile_from_audio(
            b"RIFF0000WAVE",
            transcriber=SpeechTranscriber(mock_mode=True),
        )
        assert "forehead" in out.profile.location
        assert "throbbing" in out.profile.sensation
        assert out.transcription.backend == "mock"

    def test_smoke_voice_dictation_mode_renders_in_dashboard(self):
        import os
        from pathlib import Path
        from streamlit.testing.v1 import AppTest

        os.environ["KENT_MOCK_PIPELINE"] = "1"
        app_path = str(Path(__file__).resolve().parent.parent / "src" / "dashboard" / "app.py")
        at = AppTest.from_file(app_path, default_timeout=30)
        at.run()
        assert not at.exception

        ctrl = at.segmented_control(key="intake_mode_select")
        assert ctrl is not None
        assert "Voice dictation" in ctrl.options
        ctrl.set_value("Voice dictation").run()
        assert not at.exception
        transcribe_btn = next(
            (b for b in at.button if "Transcribe" in b.label), None
        )
        assert transcribe_btn is not None
        assert transcribe_btn.disabled is True
