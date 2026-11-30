"""Voice dictation and local audio upload intake component for Step 1."""

from __future__ import annotations

import datetime
import os
from typing import TYPE_CHECKING, Any, Optional
import streamlit as st

from src.dashboard.components.extraction_preview import render_extraction_preview
from src.dashboard.components.icons import get_icon
from src.dashboard.session import ENGINE_OPTIONS
from src.dashboard.utils import esc, safe_rerun_fragment
from src.dashboard.views.step1_paste import build_text_extracted_items
from src.data.case_store import save_case
from src.models.case import CANONICAL_DIMENSIONS, ClinicalCase
from src.pipeline.narrative import derive_chief_complaint
from src.pipeline.safety import screen_red_flags
from src.speech.transcriber import SpeechTranscriber

if TYPE_CHECKING:
    from src.chatbot.dialogue_manager import DialogueManager


@st.cache_resource
def get_cached_speech_transcriber(mock_mode: bool = False) -> SpeechTranscriber:
    """Cache SpeechTranscriber instance (lazy-loads WhisperModel on first transcription)."""
    return SpeechTranscriber(mock_mode=mock_mode)


@st.fragment
def render_step1_voice_view(current_case: ClinicalCase, dm: DialogueManager, pipeline: Any) -> None:
    """Render local microphone dictation and clinical audio transcription → 7-dim extraction."""
    with st.container(border=True):
        st.html(
            f"""
            <div style="font-size: 13px; font-weight: 700; color: var(--text, #E8EDF3); margin-bottom: 6px; display: flex; align-items: center; gap: 6px;">
                {get_icon('mic', size=16, color='var(--accent, #10B981)')}
                <span>Local Voice Dictation &amp; Clinical Audio Intake</span>
            </div>
            """
        )
        st.caption(
            "Processed 100% locally via faster-whisper + clinical normalizer before 7-dimension NER."
        )

        col_mic, col_up = st.columns([1, 1], gap="medium")
        with col_mic:
            mic_audio = (
                st.audio_input("Record patient narrative", key="voice_mic_input")
                if hasattr(st, "audio_input")
                else None
            )
        with col_up:
            uploaded_audio = st.file_uploader(
                "Or upload audio recording",
                type=["wav", "mp3", "m4a", "ogg", "flac", "webm"],
                key="voice_file_upload",
            )

        audio_payload = mic_audio if mic_audio is not None else uploaded_audio
        transcribe_clicked = st.button(
            "Transcribe & Extract 7 Dimensions",
            type="primary",
            width="stretch",
            disabled=(audio_payload is None),
            key="voice_transcribe_extract_btn",
        )

    if transcribe_clicked and audio_payload is not None:
        is_mock = bool(
            getattr(pipeline, "mock_mode", False)
            or os.environ.get("KENT_MOCK_PIPELINE", "0") == "1"
        )
        transcriber = get_cached_speech_transcriber(mock_mode=is_mock)

        with st.status("Transcribing speech locally and mapping 7 dimensions...", expanded=True) as status_box:
            try:
                speech_out = pipeline.extract_profile_from_audio(
                    audio_payload,
                    transcriber=transcriber,
                    section_id=current_case.section_id,
                )
                tr = speech_out.transcription
                profile = speech_out.profile
                clean_text = tr.normalized_text or tr.raw_text
                active_engine = st.session_state.get("inference_engine", ENGINE_OPTIONS[0])

                status_box.write(
                    f"ASR transcript ({tr.backend}, avg word conf {tr.avg_confidence:.0%}): "
                    f'"{esc(clean_text[:110])}{"..." if len(clean_text) > 110 else ""}"'
                )
                raw_spans = getattr(profile, "raw_entities", []) or []
                status_box.write(
                    f"Encoded speech transcript with {active_engine} · Extracted {len(raw_spans)} spans"
                )

                new_voice_items = build_text_extracted_items(
                    clean_text,
                    profile,
                    raw_spans=raw_spans,
                    origin="voice",
                    confidence_overrides=speech_out.span_confidences,
                )
                red_flags = screen_red_flags(clean_text)

                current_case.transcript = clean_text
                current_case.replace_text_extracted_items(
                    new_text_items=new_voice_items,
                    source="voice",
                    negated=profile.negated,
                    red_flags=[rf.to_dict() for rf in red_flags],
                )
                if not current_case.chief_complaint:
                    current_case.chief_complaint = derive_chief_complaint(
                        clean_text, profile.chief_complaint
                    )

                save_case(current_case)
                st.session_state["voice_preview"] = True
                st.session_state["voice_last_transcript"] = clean_text
                found_count = sum(1 for k in CANONICAL_DIMENSIONS if getattr(profile, k, []))
                status_box.update(
                    label=f"Voice extraction complete! Found {found_count} of 7 dimensions.",
                    state="complete",
                    expanded=False,
                )
                st.toast("Voice transcript extracted cleanly.", icon=None)
                safe_rerun_fragment()
            except Exception as err:
                status_box.update(label="Voice transcription error", state="error", expanded=True)
                st.error(f"Unable to process clinical audio: {esc(str(err))}")

    if st.session_state.get("voice_preview") or current_case.extraction_meta.get("source") == "voice":
        if current_case.transcript:
            st.text_area(
                "Normalized clinical transcript (editable for re-extraction):",
                value=current_case.transcript,
                key="voice_transcript_display",
                height=110,
                disabled=True,
            )
        render_extraction_preview(current_case, dm)
