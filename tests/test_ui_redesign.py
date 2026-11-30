"""Regression guardrails for the calm warm-paper Kent-AI UI redesign (Phases 1-7)."""

from __future__ import annotations

import os
from pathlib import Path
import re

import pytest
from streamlit.testing.v1 import AppTest

os.environ["KENT_MOCK_PIPELINE"] = "1"

from src.dashboard.constants import get_rubric_page_label
from src.dashboard.tokens import DARK_TOKENS, LIGHT_TOKENS, get_theme_tokens
from src.data.kent_db import KentDB


@pytest.fixture(autouse=True)
def mock_app_env(monkeypatch):
    """Ensure fast deterministic AppTest execution."""
    monkeypatch.setenv("KENT_MOCK_PIPELINE", "1")


_ROOT = Path(__file__).resolve().parent.parent
_DASHBOARD_DIR = _ROOT / "src" / "dashboard"
_APP_PATH = str(_DASHBOARD_DIR / "app.py")


def _rel_luminance(hex_color: str) -> float:
    rgb = [int(hex_color.lstrip("#")[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast_ratio(fg: str, bg: str) -> float:
    l1, l2 = _rel_luminance(fg), _rel_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def test_design_tokens_meet_wcag_aa_contrast() -> None:
    """Every foreground/background pair in both Light and Dark themes must meet WCAG AA (4.5:1)."""
    for name, tok in (("light", LIGHT_TOKENS), ("dark", DARK_TOKENS)):
        pairs = [
            ("text on bg", tok["text"], tok["bg"]),
            ("text on surface", tok["text"], tok["surface"]),
            ("text on surface_muted", tok["text"], tok["surface_muted"]),
            ("text_muted on bg", tok["text_muted"], tok["bg"]),
            ("text_muted on surface", tok["text_muted"], tok["surface"]),
            ("text_muted on surface_muted", tok["text_muted"], tok["surface_muted"]),
            ("accent on bg", tok["accent"], tok["bg"]),
            ("accent on surface", tok["accent"], tok["surface"]),
            ("accent on accent_soft", tok["accent"], tok["accent_soft"]),
            ("accent_on on accent", tok["accent_on"], tok["accent"]),
            ("warning_text on bg", tok["warning_text"], tok["bg"]),
            ("warning_text on warning_soft", tok["warning_text"], tok["warning_soft"]),
            ("danger on surface", tok["danger"], tok["surface"]),
            ("danger on danger_soft", tok["danger"], tok["danger_soft"]),
        ]
        for label, fg, bg in pairs:
            ratio = _contrast_ratio(fg, bg)
            assert ratio >= 4.5, f"{name} pair '{label}' ({fg} on {bg}) contrast {ratio:.2f}:1 < 4.5:1"

    assert get_theme_tokens("light") == LIGHT_TOKENS
    assert get_theme_tokens("dark") == DARK_TOKENS


def test_no_inline_styles_or_neon_hex_in_dashboard_ui() -> None:
    """UI views/components must keep all CSS centralized in theme.css without inline style= attrs."""
    excluded_files = {"tokens.py", "totality_ring.py", "icons.py"}
    offenders: list[str] = []

    for py_file in sorted(_DASHBOARD_DIR.rglob("*.py")):
        if py_file.parent.name == "pdf" or py_file.name in excluded_files:
            continue
        text = py_file.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if "style=" in line:
                offenders.append(f"{py_file.name}:{lineno} -> inline style=")
            if re.search(r"#[0-9A-Fa-f]{6}\b", line):
                offenders.append(f"{py_file.name}:{lineno} -> hardcoded hex")
            if "sparkles" in line:
                offenders.append(f"{py_file.name}:{lineno} -> sparkle icon")

    assert not offenders, "Disallowed inline UI styling found:\n" + "\n".join(offenders)


def test_kent_printed_page_provenance_resolution() -> None:
    """Verify read-only printed Kent page resolution from rubric PDF page + section offset."""
    db = KentDB()
    assert get_rubric_page_label(db, 1) == "Kent p. 1"
    assert get_rubric_page_label(db, 500) == "Kent p. 10"
    assert get_rubric_page_label(db, None) == ""
    assert get_rubric_page_label(db, "invalid") == ""


def test_single_status_single_progress_and_dark_theme_toggle() -> None:
    """Confirm single progress, removed welcome banner, and Dark theme switcher in Settings."""
    at = AppTest.from_file(_APP_PATH, default_timeout=30)
    at.run()
    assert not at.exception

    # 1. Confirm no redundant banners/chips in rendered HTML
    all_html = "\n".join(str(el.value) for el in at.get("html"))
    assert "Kent-AI Clinical Companion Active" not in all_html
    assert "Totality:" not in all_html
    assert "0 of 7 captured" in all_html
    assert "Local model ready" in all_html

    # 2. Default Light mode has no dark marker; Settings switch emits #kent-theme-dark
    assert 'id="kent-theme-dark"' not in all_html
    theme_ctrl = at.segmented_control(key="settings_theme_control")
    assert theme_ctrl is not None
    theme_ctrl.set_value("Dark").run()
    assert not at.exception
    all_html_dark = "\n".join(str(el.value) for el in at.get("html"))
    assert 'id="kent-theme-dark"' in all_html_dark

    # Reset persisted light theme default cleanly
    at.segmented_control(key="settings_theme_control").set_value("Light").run()
