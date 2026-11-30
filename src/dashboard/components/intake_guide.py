"""Clinical narrative guidance rail and totality completeness checklist."""

from __future__ import annotations

from typing import TYPE_CHECKING
import streamlit as st

from src.dashboard.components.icons import get_icon
from src.dashboard.utils import esc

if TYPE_CHECKING:
    from src.models.case import ClinicalCase


def render_intake_guide_rail(case: ClinicalCase) -> None:
    """Render the right guidance rail with a 6-item completeness checklist and local privacy notice.

    Args:
        case: Current active ClinicalCase.
    """
    with st.container(border=True):
        st.html(
            """
            <div class="kent-card-title">What to Include</div>
            <div class="kent-subtitle">A complete homeopathic totality covers these key elements.</div>
            <div class="kent-spacer-sm"></div>
            """
        )

        dims = case.dimensions or {}
        items = [
            (
                "Location",
                "Where in the body (e.g. forehead, right knee, pit of stomach)",
                bool(dims.get("location")),
            ),
            (
                "Sensation",
                "What it feels like (e.g. throbbing, burning, stitching, dull ache)",
                bool(dims.get("sensation")),
            ),
            (
                "Worse From",
                "Aggravations and triggers (e.g. cold air, bright light, motion)",
                bool(dims.get("modality_agg")),
            ),
            (
                "Better From",
                "Ameliorations and soothing factors (e.g. warmth, quiet rest, open air)",
                bool(dims.get("modality_amel")),
            ),
            (
                "Time Pattern",
                "Times of day or periodicity (e.g. 3 AM, morning on waking, evening)",
                bool(dims.get("temporal")),
            ),
            (
                "Concomitants & Mood",
                "Co-occurring symptoms and emotional state (e.g. nausea, anxiety, restlessness)",
                bool(dims.get("concomitant") or dims.get("mental")),
            ),
        ]

        for label, desc, is_captured in items:
            if is_captured:
                st.html(
                    f"""
                    <div class="snapshot-row-captured" title="{esc(desc)}">
                        <div class="snapshot-row-top">
                            <span class="snapshot-row-label">
                                {get_icon('check_circle', size=14)}
                                <span>{esc(label)}</span>
                            </span>
                        </div>
                        <div class="snapshot-row-val">{esc(desc)}</div>
                    </div>
                    """
                )
            else:
                st.html(
                    f"""
                    <div class="snapshot-row-empty" title="{esc(desc)}">
                        {get_icon('circle', size=14)}
                        <span>{esc(label)}</span>
                    </div>
                    """
                )

        st.html("<div class='snapshot-helper-line'>Case data stays stored locally on this device.</div>")

