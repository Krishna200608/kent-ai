"""Slim Clinical Case Context Bar and Horizontal Text Stepper Navigation."""

from __future__ import annotations

from datetime import datetime
import streamlit as st

from src.dashboard.components.busy import busy_slot
from src.dashboard.components.case_dialogs import show_patient_info_dialog
from src.dashboard.utils import esc
from src.data.case_store import save_case
from src.models.case import ClinicalCase


def render_case_bar(case: ClinicalCase) -> None:
    """Render a single slim case metadata row and horizontal text stepper."""
    current_step = int(st.session_state.get("workspace_step", 1))
    has_report = case.report_data is not None or st.session_state.get("current_report") is not None
    ready_for_analysis = case.is_ready_for_repertorization

    # Patient demographics summary
    demo_parts = []
    if case.patient_age:
        demo_parts.append(f"{case.patient_age}y")
    if case.patient_sex and case.patient_sex != "Unspecified":
        demo_parts.append(case.patient_sex)
    demo_html = f" &middot; {esc(' '.join(demo_parts))}" if demo_parts else ""

    last_saved = st.session_state.get(f"last_saved_time_{case.case_id}")
    if last_saved:
        saved_indicator = f'<span class="case-bar-status-text">Saved {esc(last_saved)}</span>'
    else:
        saved_indicator = '<span class="case-bar-status-draft">Draft &middot; unsaved</span>'

    # Row 1: Single slim case context bar (monospace ID, patient label, plain status text, secondary actions)
    col_case_meta, col_case_actions = st.columns([6.2, 3.8], vertical_alignment="center")

    with col_case_meta:
        st.html(f"""
            <div class="case-bar-meta">
                <span class="case-bar-id" title="Clinical Case Identifier">{esc(case.case_id)}</span>
                <span class="case-bar-patient">{esc(case.patient_name)}{demo_html}</span>
                {saved_indicator}
            </div>
            """)

    with col_case_actions:
        c_pt, c_save = st.columns([1.3, 0.9], vertical_alignment="center")
        with c_pt:
            if st.button(
                "Patient info",
                key="case_bar_pt_dlg_btn",
                type="secondary",
                width="stretch",
                help="Edit patient demographics and complaint",
            ):
                show_patient_info_dialog(case)

        with c_save:
            slot_save = st.empty()
            if slot_save.button(
                "Save",
                type="secondary",
                width="stretch",
                help=f"Save case {case.case_id} to local SQLite database",
                key="case_bar_save_btn",
            ):
                with busy_slot(slot_save, "Saving...", key="case_bar_save_btn", type="secondary"):
                    save_case(case)
                    now_str = datetime.now().strftime("%H:%M")
                    st.session_state[f"last_saved_time_{case.case_id}"] = now_str
                    st.toast("Saved")
                    st.rerun()

    # Row 2: Thin horizontal text stepper (Intake -> Review -> Analysis -> Report)
    steps = [
        (
            1,
            "Intake",
            "Capture symptoms",
            True,
            "Patient clinical intake dialogue and text extraction",
        ),
        (
            2,
            "Review",
            "Confirm and edit",
            True,
            "Clinical review and 7-dimension validation",
        ),
        (
            3,
            "Analysis",
            "Rank remedies",
            ready_for_analysis,
            (
                "Repertorization analysis and rubric curation"
                if ready_for_analysis
                else "Capture at least 1 symptom dimension to unlock Analysis"
            ),
        ),
        (
            4,
            "Report",
            "Export report",
            has_report,
            (
                "Comprehensive clinical decision-support report"
                if has_report
                else "Run repertorization analysis to generate report"
            ),
        ),
    ]

    with st.container(key="stepper_nav"):
        cols = st.columns([2.9, 0.25, 2.9, 0.25, 2.9, 0.25, 2.9], vertical_alignment="top")
        for idx, (step_num, title, sublabel, is_enabled, tooltip) in enumerate(steps):
            col_idx = idx * 2
            with cols[col_idx]:
                is_active = current_step == step_num
                is_completed = (step_num < current_step) or (step_num == 3 and has_report and current_step == 4)
                btn_type = "primary" if is_active else "secondary"
                icon_arg = ":material/check:" if (is_completed and not is_active) else None

                if st.button(
                    title,
                    type=btn_type,
                    disabled=not is_enabled,
                    icon=icon_arg,
                    width="stretch",
                    key=f"stepper_btn_{step_num}",
                    help=f"{title}: {tooltip}",
                ):
                    st.session_state.workspace_step = step_num
                    st.rerun()

                desc_cls = "stepper-desc stepper-desc-active" if is_active else "stepper-desc"
                st.html(f"<div class='{desc_cls}'>{esc(sublabel)}</div>")

            if idx < len(steps) - 1:
                with cols[col_idx + 1]:
                    st.html("<div class='stepper-arrow' aria-hidden='true'>&#8594;</div>")
