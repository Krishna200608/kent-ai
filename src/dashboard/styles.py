"""Central CSS theme loader for Kent-AI clinical dashboard."""

from __future__ import annotations

from pathlib import Path
import streamlit as st

_THEME_CSS_PATH = Path(__file__).resolve().parent / "theme.css"


def inject_custom_css() -> None:
    """Inject the single centralized theme.css stylesheet once into Streamlit DOM."""
    if _THEME_CSS_PATH.is_file():
        css = _THEME_CSS_PATH.read_text(encoding="utf-8")
        st.markdown(
            f"<style id='kent-ai-theme'>\n{css}\n</style>",
            unsafe_allow_html=True,
        )
