"""Single-row compact top bar with one unified status indicator."""

from __future__ import annotations

import streamlit as st

from src.dashboard.components.icons import get_icon
from src.dashboard.components.ollama_status import check_ollama_online, get_ollama_latency
from src.dashboard.constants import MODEL_DISPLAY_NAME, SCOPE_MIND_COUNT
from src.dashboard.utils import esc


@st.fragment(run_every="2s")
def render_header() -> None:
    """Render compact single-row brand header with one unified model status indicator."""
    dm = st.session_state.get("dialogue_manager")
    api_base = getattr(dm, "api_base", "http://127.0.0.1:11434") if dm else "http://127.0.0.1:11434"
    is_llm_online = check_ollama_online(api_base)
    if is_llm_online and dm is not None and getattr(dm, "last_call_failed", False):
        dm.last_call_failed = False

    if is_llm_online:
        _, lat_ms = get_ollama_latency(api_base)
        dot_cls = "status-dot"
        visible_status = "Local model ready"
        sr_status = f"{MODEL_DISPLAY_NAME} Online"
        tip = f"Model: {MODEL_DISPLAY_NAME} Online ({lat_ms}ms) · Scope: MIND · {SCOPE_MIND_COUNT:,}"
    else:
        dot_cls = "status-dot-amber"
        visible_status = "Local model ready"
        sr_status = "Offline Fallback (ollama serve)"
        tip = f"Offline Fallback (ollama serve) · Local NER warm · Scope: MIND · {SCOPE_MIND_COUNT:,}"

    st.html(
        f"""
        <header class="brand-header">
            <div class="brand-left">
                <div class="brand-mark">{get_icon('local_florist', color='accent', size=18)}</div>
                <div>
                    <span class="brand-title">Kent-AI</span>
                    <span class="brand-subtitle">Classical Decision Support</span>
                </div>
            </div>
            <div class="status-indicator" tabindex="0" aria-label="{esc(tip)}" title="{esc(tip)}">
                <span class="{dot_cls}"></span>
                <span>{visible_status}</span>
                <span class="sr-only">{esc(sr_status)} · MIND · {SCOPE_MIND_COUNT:,}</span>
            </div>
        </header>
        """
    )


__all__ = ["render_header"]
