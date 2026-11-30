"""Table and card view renderers for Case Library."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Dict, List
import streamlit as st

from src.dashboard.components.busy import busy_slot
from src.dashboard.components.totality_ring import totality_ring
from src.dashboard.pdf_exporter import generate_case_pdf
from src.dashboard.utils import esc
from src.data.case_store import (
    generate_case_id,
    get_case,
    save_case,
    update_cases_status,
)
from src.data.case_schema import ClinicalCase


def format_relative_time(iso_str: str) -> str:
    """Format ISO timestamp as relative time string."""
    try:
        if "T" in iso_str:
            dt = datetime.fromisoformat(iso_str)
        else:
            dt = datetime.strptime(iso_str, "%Y-%m-%d %H:%M:%S")
        diff = datetime.now() - dt
        seconds = int(diff.total_seconds())
        if seconds < 60:
            return "just now"
        elif seconds < 3600:
            return f"{seconds // 60}m ago"
        elif seconds < 86400:
            return f"{seconds // 3600}h ago"
        elif seconds < 172800:
            return "yesterday"
        else:
            return f"{seconds // 86400}d ago"
    except Exception:
        return iso_str[:16].replace("T", " ")


def render_case_table_view(
    page_cases: List[Dict[str, Any]],
    current_case: ClinicalCase,
    on_resume: Callable[[str], None],
) -> None:
    """Render compact tabular view for paginated clinical cases."""
    st.html("""
        <div class="lib-table-head">
            <span></span>
            <span>Case ID</span>
            <span>Patient / Complaint</span>
            <span>Totality</span>
            <span>Status</span>
            <span>Leading Remedy</span>
            <span>Updated</span>
            <span>Actions</span>
        </div>
        """)
    for c_info in page_cases:
        cid = c_info["case_id"]
        is_active = cid == current_case.case_id
        dims_count = c_info.get("dimensions_captured", 0)
        has_report = bool(c_info.get("top_remedy") and c_info["top_remedy"] != "—")

        if has_report:
            status_label, status_cls = "Analysed", "analysed"
        elif dims_count >= 2:
            status_label, status_cls = "In review", "in-review"
        else:
            status_label, status_cls = "Draft", "draft"

        p_title = c_info.get("chief_complaint") or c_info["patient_name"] or "Untitled case"
        rel_time = format_relative_time(c_info["updated_at"])

        col_row = st.columns([0.35, 1.4, 2.5, 1.1, 1.0, 1.8, 1.2, 1.4], vertical_alignment="center")
        with col_row[0]:
            st.checkbox("Select", key=f"case_select_{cid}", label_visibility="collapsed")
        with col_row[1]:
            st.html(f"<code class='case-id'>{esc(cid)}</code>")
        with col_row[2]:
            st.html(f"<div class='lib-row-title' title='{esc(p_title)}'>{esc(p_title)}</div>")
        with col_row[3]:
            st.html(
                f"<span class='lib-card-ring-wrap'>{totality_ring(dims_count, size=16)} <strong>{dims_count}/7</strong></span>"
            )
        with col_row[4]:
            st.html(f"<span class='sidebar-status-chip {status_cls}'>{status_label}</span>")
        with col_row[5]:
            rem_txt = c_info.get("top_remedy")
            lead_rem_html = (
                f"<span class='metric-row-val'>{esc(rem_txt)}</span>"
                if (rem_txt and rem_txt != "—")
                else "<span class='kent-muted'>Not analysed</span>"
            )
            st.html(lead_rem_html)
        with col_row[6]:
            st.html(f"<span class='kent-muted' title='{esc(c_info['updated_at'])}'>{esc(rel_time)}</span>")
        with col_row[7]:
            if st.button(
                "Open", key=f"tbl_open_{cid}", type="primary" if not is_active else "secondary", width="stretch"
            ):
                on_resume(cid)


def render_case_cards_view(
    page_cases: List[Dict[str, Any]],
    current_case: ClinicalCase,
    on_resume: Callable[[str], None],
    on_confirm_delete: Callable[[str], None],
) -> None:
    """Render paper-card gallery view for paginated clinical cases."""
    for c_info in page_cases:
        cid = c_info["case_id"]
        is_active = cid == current_case.case_id
        active_badge = "<span class='status-pill status-pill-analysed'>ACTIVE</span>" if is_active else ""

        has_report = bool(c_info.get("top_remedy") and c_info["top_remedy"] != "—")
        dims_count = c_info.get("dimensions_captured", 0)

        if has_report:
            status_chip = "<span class='status-pill status-pill-analysed'>ANALYZED</span>"
        elif dims_count >= 2:
            status_chip = "<span class='status-pill status-pill-review'>IN REVIEW</span>"
        else:
            status_chip = "<span class='status-pill status-pill-draft'>DRAFT</span>"

        complaint_title = c_info.get("chief_complaint") or c_info["patient_name"] or "Untitled case"
        rel_time = format_relative_time(c_info["updated_at"])

        with st.container(border=True):
            col_chk, col_info, col_actions = st.columns([0.35, 4.8, 2.2], vertical_alignment="center")

            with col_chk:
                st.checkbox(
                    "Select",
                    key=f"case_select_{cid}",
                    label_visibility="collapsed",
                    help=f"Select case {cid} for bulk actions",
                )

            with col_info:
                demo_chip = f" &middot; {esc(c_info['demographics'])}" if c_info.get("demographics") else ""
                top_rem = c_info.get("top_remedy")
                lead_rem_html = (
                    f"Leading Remedy: <strong>{esc(top_rem)}</strong>"
                    if (top_rem and top_rem != "—")
                    else "<span class='kent-muted'>Not analysed yet</span>"
                )

                st.html(f"""
                    <div class="lib-card-head">
                        <span class="lib-card-title">{esc(complaint_title)}</span>
                        {status_chip}
                        {active_badge}
                    </div>
                    <div class="kent-subtitle">
                        <strong>{esc(c_info['patient_name'])}</strong>{demo_chip} &middot; <code class="case-id">{esc(cid)}</code> &middot; Updated <span title="{esc(c_info['updated_at'])}">{esc(rel_time)}</span>
                    </div>
                    <div class="lib-card-meta">
                        <span class="lib-card-ring-wrap">
                            {totality_ring(dims_count, size=18)} Totality: <strong>{dims_count}/7</strong> dimensions ({c_info.get('total_symptoms', 0)} symptoms)
                        </span>
                        <span>{lead_rem_html}</span>
                    </div>
                    """)

            with col_actions:
                c_resume, c_more = st.columns([2.2, 1.4], vertical_alignment="center")

                with c_resume:
                    st.button(
                        "Resume" if not is_active else "In View",
                        key=f"btn_resume_{cid}",
                        type="primary" if not is_active else "secondary",
                        width="stretch",
                        disabled=is_active,
                        on_click=on_resume,
                        args=(cid,),
                    )

                with c_more:
                    pop = st.popover(
                        "More",
                        key=f"pop_{cid}",
                        on_change="rerun",
                        help="Duplicate, export, archive, or delete case",
                    )
                    with pop:
                        if pop.open:
                            st.markdown(f"##### Case `{esc(cid)}`")

                            if st.button("Duplicate Case", key=f"btn_dup_{cid}", width="stretch"):
                                orig = get_case(cid)
                                if orig:
                                    fresh_id = generate_case_id()
                                    dup_case = ClinicalCase.from_dict(orig.to_dict())
                                    dup_case.case_id = fresh_id
                                    dup_case.patient_name = f"{orig.patient_name} (Copy)"
                                    save_case(dup_case)
                                    st.toast(f"Created duplicate: {fresh_id}")
                                    st.rerun()

                            st.markdown("---")
                            st.markdown("**Exports:**")
                            slot_pdf = st.empty()
                            if slot_pdf.button("Prepare PDF", key=f"btn_prep_pdf_{cid}", width="stretch"):
                                with busy_slot(
                                    slot_pdf, "Compiling PDF...", key=f"btn_prep_pdf_{cid}", type="secondary"
                                ):
                                    loaded_for_pdf = get_case(cid)
                                    if loaded_for_pdf:
                                        st.session_state[f"pdf_bytes_{cid}"] = generate_case_pdf(loaded_for_pdf)

                            if f"pdf_bytes_{cid}" in st.session_state:
                                st.download_button(
                                    "Download PDF",
                                    data=st.session_state[f"pdf_bytes_{cid}"],
                                    file_name=f"{cid}_clinical_report.pdf",
                                    mime="application/pdf",
                                    width="stretch",
                                    key=f"dl_pdf_{cid}",
                                    on_click="ignore",
                                )

                            loaded_for_json = get_case(cid)
                            if loaded_for_json:
                                st.download_button(
                                    "Download JSON",
                                    data=loaded_for_json.to_json(),
                                    file_name=f"{cid}_case.json",
                                    mime="application/json",
                                    width="stretch",
                                    key=f"dl_json_{cid}",
                                    on_click="ignore",
                                )

                        st.markdown("---")
                        is_archived = c_info.get("status") == "ARCHIVED"
                        if is_archived:
                            if st.button("Unarchive Case", key=f"btn_unarchive_{cid}", width="stretch"):
                                update_cases_status([cid], "DRAFT")
                                st.toast(f"Unarchived {cid}.")
                                st.rerun()
                        else:
                            if st.button("Archive Case", key=f"btn_archive_{cid}", width="stretch"):
                                update_cases_status([cid], "ARCHIVED")
                                st.toast(f"Archived {cid}.")
                                st.rerun()

                        if st.button(
                            "Delete Case",
                            key=f"btn_del_{cid}",
                            type="secondary",
                            width="stretch",
                            help="Permanently delete this case from the database",
                        ):
                            on_confirm_delete(cid)
