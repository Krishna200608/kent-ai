"""Centralized visual design tokens for Kent-AI Light (warm paper) and Dark themes."""

from __future__ import annotations

from typing import Dict

LIGHT_TOKENS: Dict[str, str] = {
    "bg": "#FAF8F4",
    "surface": "#FFFFFF",
    "surface_muted": "#F3F0EA",
    "border": "#E4DFD5",
    "text": "#1F2328",
    "text_muted": "#5F6670",
    "accent": "#1F6F6B",
    "accent_hover": "#185956",
    "accent_soft": "#E3F0EE",
    "accent_on": "#FFFFFF",
    "warning": "#A8641B",
    "warning_text": "#965715",
    "warning_soft": "#FBF3E8",
    "danger": "#A23B3B",
    "danger_soft": "#FAEDED",
}

DARK_TOKENS: Dict[str, str] = {
    "bg": "#14181C",
    "surface": "#1B2026",
    "surface_muted": "#232931",
    "border": "#323A45",
    "text": "#ECEFF4",
    "text_muted": "#9CA6B2",
    "accent": "#4DB6AC",
    "accent_hover": "#64C5BC",
    "accent_soft": "#1A2F2E",
    "accent_on": "#0E1717",
    "warning": "#E09F5A",
    "warning_text": "#E09F5A",
    "warning_soft": "#2E2418",
    "danger": "#E07A7A",
    "danger_soft": "#311E1E",
}

TYPE_SCALE: Dict[str, str] = {
    "xs": "12px",
    "sm": "14px",
    "base": "16px",
    "lg": "20px",
    "xl": "28px",
}

SPACING_SCALE: Dict[str, str] = {
    "1": "4px",
    "2": "8px",
    "3": "12px",
    "4": "16px",
    "6": "24px",
    "8": "32px",
}

SHAPE_TOKENS: Dict[str, str] = {
    "radius_control": "6px",
    "radius_card": "10px",
    "shadow_card": "0 1px 3px rgba(31, 35, 40, 0.06)",
}


def get_theme_tokens(theme: str = "light") -> Dict[str, str]:
    """Return active color tokens matching the selected light/dark dashboard theme."""
    return DARK_TOKENS if str(theme).lower() == "dark" else LIGHT_TOKENS
