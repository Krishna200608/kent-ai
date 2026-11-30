"""Compact Case Snapshot 7-dimension checklist rail (single progress indicator & primary action)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional
import streamlit as st

from src.dashboard.components.busy import busy_slot
from src.dashboard.components.icons import get_icon
from src.dashboard.constants import (
    SCOPE_MIND,
    get_canonical_dimensions,
)
from src.dashboard.utils import esc
from src.data.case_store import save_case
from src.models.case import ClinicalCase

if TYPE_CHECKING:
    from src.chatbot.dialogue_manager import DialogueManager


def render_case_snapshot(
    case: ClinicalCase,
    dm: Optional[DialogueManager] = None,
    scope: str = SCOPE_MIND,
) -> None:
    """Render the Case Snapshot 7-dimension checklist in the right column."""
    active_scope = st.session_state.get("scope", scope)
    canonical_dims = get_canonical_dimensions(active_scope)

    extraction_meta: Dict[str, Any] = getattr(case, "extraction_meta", {}) or {}
    edited_dims: List[str] = extraction_meta.get("edited", [])
    confidence_map: Dict[str, float] = extraction_meta.get("confidence", {})
    provenance_map: Dict[str, List[str]] = extraction_meta.get("provenance", {})

    filled_count = 0
    mental_captured = False

    for dim in canonical_dims:
        c_items = case.dimensions.get(dim.internal_key, [])
        if not c_items and dm:
            c_items = dm.extracted_slots.get(dim.internal_key, [])
        if c_items:
            filled_count += 1
            if dim.internal_key == "mental":
                mental_captured = True

    # Header: the single place showing n of 7 captured progress
    st.html(f"""
        <div class="case-snapshot-header">
            <span class="case-snapshot-title">Case Snapshot</span>
            <span class="case-snapshot-count">{filled_count} of 7 captured</span>
        </div>
        """)

    active_highlight = st.session_state.get("highlight_span") or {}
    highlighted_dim = (
        active_highlight.get("dim") if isinstance(active_highlight, dict) else None
    )

    # Compact 7-row canonical checklist
    for dim in canonical_dims:
        items = case.dimensions.get(dim.internal_key, [])
        if not items and dm:
            items = dm.extracted_slots.get(dim.internal_key, [])

        if items:
            val_text = ", ".join(items)
            is_edited = dim.internal_key in edited_dims
            raw_dim_items = extraction_meta.get("items", {}).get(dim.internal_key, [])

            if dim.internal_key in confidence_map:
                conf: Optional[float] = float(confidence_map[dim.internal_key])
            else:
                item_confs = [
                    float(it["confidence"])
                    for it in raw_dim_items
                    if isinstance(it, dict) and it.get("confidence") is not None
                ]
                conf = min(item_confs) if item_confs else None
            is_low_conf = conf is not None and conf < 0.65

            # Span offsets exposed by paste extractor when present; chat turns fall back to item text match.
            # TODO: expose direct character offsets on chat extraction items if span-level chat links are needed.
            span_offsets = [
                (it.get("start"), it.get("end"))
                for it in raw_dim_items
                if isinstance(it, dict)
                and it.get("start") is not None
                and it.get("end") is not None
            ]

            if is_edited:
                flag_html = "<span class='snapshot-row-flag'>Edited</span>"
                row_cls = "state-edited"
            elif is_low_conf:
                flag_html = "<span class='snapshot-row-flag'>Review</span>"
                row_cls = "state-low-confidence"
            else:
                flag_html = ""
                row_cls = "state-captured"

            prov_list = provenance_map.get(dim.internal_key, [])
            prov_title = (
                f"Source: {prov_list[0]}" if prov_list else f"Captured {dim.label}"
            )

            col_row, col_act = st.columns([4.2, 1.8], vertical_alignment="center")
            with col_row:
                st.html(f"""
                    <div class="snapshot-row-captured {row_cls}" title="{esc(prov_title)}">
                        <div class="snapshot-row-top">
                            <span class="snapshot-row-label">
                                {get_icon('check_circle', color='accent', size=14)}
                                <span>{esc(dim.label)}</span>
                            </span>
                            {flag_html}
                        </div>
                        <div class="snapshot-row-val">{esc(val_text)}</div>
                    </div>
                    """)
            with col_act:
                with st.popover(
                    "Edit", help=f"Edit {dim.label} or highlight source in transcript"
                ):
                    st.markdown(f"##### {dim.label}")
                    if prov_list:
                        st.caption(f'Source: "{esc(prov_list[0])}"')
                    if conf is not None:
                        st.caption(f"Extraction confidence: {int(conf * 100)}%")
                    else:
                        st.caption("Extraction confidence: -")

                    if highlighted_dim == dim.internal_key:
                        if st.button(
                            "Clear highlight",
                            key=f"snap_clear_hl_{dim.key}",
                            type="secondary",
                            width="stretch",
                        ):
                            st.session_state.pop("highlight_span", None)
                            st.rerun()
                    else:
                        if st.button(
                            "Highlight in chat",
                            key=f"snap_hl_{dim.key}",
                            type="secondary",
                            width="stretch",
                        ):
                            st.session_state["highlight_span"] = {
                                "dim": dim.internal_key,
                                "text": items[0],
                                "spans": span_offsets,
                            }
                            st.rerun()

                    edit_val = st.text_input(
                        "Edit captured symptoms (comma separated):",
                        value=val_text,
                        key=f"snap_edit_input_{dim.key}",
                    )
                    slot_edit = st.empty()
                    if slot_edit.button(
                        "Save Edit",
                        key=f"snap_save_btn_{dim.key}",
                        type="primary",
                        width="stretch",
                    ):
                        with busy_slot(
                            slot_edit,
                            "Saving...",
                            key=f"snap_save_btn_{dim.key}",
                            type="primary",
                        ):
                            new_items = [
                                s.strip() for s in edit_val.split(",") if s.strip()
                            ]
                            case.dimensions[dim.internal_key] = new_items
                            if dm:
                                dm.extracted_slots[dim.internal_key] = new_items
                            if "edited" not in extraction_meta:
                                extraction_meta["edited"] = []
                            if dim.internal_key not in extraction_meta["edited"]:
                                extraction_meta["edited"].append(dim.internal_key)
                            case.extraction_meta = extraction_meta
                            save_case(case)
                            st.session_state[f"snap_saved_flash_{dim.key}"] = True
                            st.toast(f"Updated {dim.label}.")
                            st.rerun()
                    if st.session_state.pop(f"snap_saved_flash_{dim.key}", False):
                        st.caption("Saved")
        else:
            st.html(f"""
                <div class="snapshot-row-empty" title="{esc(dim.hint)}">
                    {get_icon('circle', color='muted', size=14)}
                    <span>{esc(dim.label)}</span>
                </div>
                """)

    # Soft clinical guidance once intake starts
    if 1 <= filled_count < 3:
        st.html("""
            <div class="snapshot-soft-warning">
                Capturing at least 3 dimensions improves repertory ranking precision.
            </div>
            """)

    if "MIND" in active_scope and not mental_captured and filled_count >= 1:
        st.html("""
            <div class="snapshot-soft-warning">
                MIND Chapter Focus is active; Mental/Emotional symptoms have not yet been captured.
            </div>
            """)

    st.html("<div class='kent-spacer-sm'></div>")

    # Single primary action + consolidated missing-dimensions helper text
    is_ready = filled_count >= 1
    if st.button(
        "Continue to Review",
        type="primary",
        disabled=not is_ready,
        key="snapshot_continue_step2_btn",
        width="stretch",
        help=(
            "Proceed to Step 2 to review and confirm symptom totality"
            if is_ready
            else "Capture at least 1 symptom dimension to proceed"
        ),
    ):
        st.session_state.workspace_step = 2
        st.rerun()

    missing_rec = [
        d.label
        for d in canonical_dims
        if d.is_recommended
        and not (
            case.dimensions.get(d.internal_key)
            or (dm and dm.extracted_slots.get(d.internal_key))
        )
    ]
    if not is_ready:
        helper_msg = "Capture at least 1 symptom dimension to continue."
        if missing_rec:
            helper_msg += f" Missing: {', '.join(missing_rec)}."
    elif missing_rec:
        helper_msg = f"Still missing: {', '.join(missing_rec)}."
    else:
        helper_msg = "All recommended dimensions captured."

    st.html(f"<div class='snapshot-helper-line'>{esc(helper_msg)}</div>")

    # Secondary case actions overflow
    st.html("<div class='kent-spacer-sm'></div>")
    with st.popover(
        "Case Actions", width="stretch", help="Export transcript or reset case"
    ):
        st.markdown("##### Consultation Actions")
        if dm:
            from src.dashboard.components.chat_header import format_chat_transcript_md

            transcript_text = format_chat_transcript_md(dm)
            st.download_button(
                "Export Transcript (.md)",
                data=transcript_text,
                file_name=f"{case.case_id}_transcript.md",
                mime="text/markdown",
                width="stretch",
                key="snapshot_export_md_btn",
            )
        st.markdown("---")
        st.html(
            f"<div class='snapshot-meta-note'>"
            f"Active: <strong>{esc(case.case_id)}</strong> &middot; {filled_count} dimensions"
            f"</div>"
        )
        if st.button(
            "Load Demo Case",
            type="secondary",
            width="stretch",
            key="snapshot_load_demo_btn",
            help="Load demonstration clinical case",
        ):
            from src.dashboard.components.demo_case import create_demo_case

            demo_case = create_demo_case()
            st.session_state.current_case = demo_case
            save_case(demo_case)
            if dm:
                dm.reset()
                dm.resume_from_case(demo_case)
            st.toast("Loaded demonstration clinical case.")
            st.rerun()

        if st.button(
            "Reset Case",
            type="secondary",
            width="stretch",
            key="snapshot_reset_case_btn",
        ):
            if dm:
                dm.reset()
                dm.get_greeting()
            case.dimensions = {k: [] for k in case.dimensions}
            case.transcript = ""
            case.clinical_summary = ""
            case.report_data = None
            save_case(case)
            st.toast("Consultation reset.")
            st.rerun()
