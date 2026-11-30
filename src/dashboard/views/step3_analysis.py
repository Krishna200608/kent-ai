"""Step 3 Repertorization & Analysis view: Classical matrix, remedy ranking, and score breakdown."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
import pandas as pd
import streamlit as st

from src.dashboard.components.busy import busy_slot
from src.dashboard.components.case_dialogs import show_remedy_dialog
from src.dashboard.components.totality_grid import render_classical_totality_matrix
from src.dashboard.constants import format_rubric_path, get_rubric_page_label
from src.dashboard.utils import esc
from src.data.case_store import save_case
from src.data.kent_db import KentDB
from src.models.case import ClinicalCase
from src.pipeline.orchestrator import PatientReport, rescore_report


def render_step3_analysis(
    current_case: ClinicalCase,
    report: Optional[PatientReport],
    db: KentDB,
    pipeline: Any,
) -> None:
    """Render Step 3: Repertory Rubric Curation, Ranking Table, and Score Breakdown."""
    st.html("""
        <h2 class="kent-section-title">Repertory Analysis &amp; Rubric Curation</h2>
        <div class="kent-subtitle">
            Curate matched Kent rubrics, apply eliminatory or mute constraints, and inspect comparative remedy scores.
        </div>
        <div class="kent-spacer-md"></div>
        """)

    if not report:
        st.info("No repertorization analysis performed yet for this case.")
        slot_empty = st.empty()
        if slot_empty.button("Run Repertorization Analysis", type="primary", key="btn_run_analysis_empty"):
            with busy_slot(slot_empty, "Analyzing rubrics...", key="btn_run_analysis_empty", type="primary"):
                with st.spinner("Searching Kent's Repertory and computing totality scores...", show_time=True):
                    skel = st.empty()
                    with skel.container():
                        st.skeleton(height=40, width="stretch")
                        st.skeleton(height=220, width="stretch")
                        st.skeleton(height=120, width="stretch")
                    report = pipeline.repertorize_case(current_case)
                    skel.empty()
                    st.session_state.current_report = report
                    current_case.report_data = report.to_dict()
                    save_case(current_case)
                    st.toast("Repertorization analysis complete.")
                    st.rerun()
        return

    # 1. Classical Totality Matrix
    active_rubrics = [r for r in report.matched_rubrics if not r.get("muted")]
    st.markdown(
        f"Retrieved **{len(report.matched_rubrics)}** matching rubrics across Kent's Repertory for case **`{current_case.case_id}`** "
        f"({len(active_rubrics)} active)."
    )

    render_classical_totality_matrix(report, db, case=current_case, allow_toggles=True)

    # 2. Candidate Remedy Ranking Table & Expandable Score Breakdowns
    remedies: List[Dict[str, Any]] = report.ranked_remedies or []
    if remedies:
        st.html("""
            <div class="kent-spacer-lg"></div>
            <h3 class="kent-section-title">Candidate Remedy Ranking</h3>
            <div class="kent-subtitle">
                Grades follow classical repertory typography: <span class="grade-3">Bold</span> (Grade 3),
                <span class="grade-2">Italic</span> (Grade 2), and <span class="grade-1">Regular</span> (Grade 1).
                Always confirm against Materia Medica keynotes.
            </div>
            <div class="kent-spacer-sm"></div>
            """)

        ranking_rows = []
        for rank_idx, rem in enumerate(remedies[:12], start=1):
            cov_count = rem.get("rubric_count", 0)
            cov_pct = f"{rem.get('coverage_ratio', 0.0) * 100:.0f}%"
            ranking_rows.append(
                {
                    "Rank": rank_idx,
                    "Remedy": rem.get("full_name") or rem.get("abbreviation", "Remedy"),
                    "Abbr": rem.get("abbreviation", ""),
                    "Total Score": round(float(rem.get("score", 0.0)), 2),
                    "Rubrics Covered": f"{cov_count}/{len(active_rubrics)} ({cov_pct})",
                }
            )
        st.dataframe(pd.DataFrame(ranking_rows), width="stretch", hide_index=True)

        st.html("<div class='kent-spacer-md'></div>")

        for rank_idx, rem in enumerate(remedies[:8], start=1):
            abbr = rem.get("abbreviation", "rem")
            name = rem.get("full_name") or abbr
            score = rem.get("score", 0.0)
            cov_count = rem.get("rubric_count", 0)
            cov_ratio = rem.get("coverage_ratio", 0.0)
            cov_pct = f"{cov_ratio * 100:.0f}%"
            covered_list = rem.get("rubrics_covered", [])

            card_title = (
                f"#{rank_idx}  ·  {name} ({abbr})  ·  "
                f"Score {score:.2f}  ·  {cov_count}/{len(active_rubrics)} rubrics ({cov_pct})  ·  Score breakdown"
            )

            with st.expander(card_title, expanded=(rank_idx == 1)):
                c_head, c_act = st.columns([4, 1.5], vertical_alignment="center")
                with c_head:
                    st.html(f"""
                        <div class="remedy-header-row">
                            <span class="remedy-name-lg">{esc(name)}</span>
                            <span class="remedy-abbr-chip">{esc(abbr)}</span>
                            <div class="report-sub-note">
                                Total score: <strong>{score:.2f}</strong> &middot;
                                Rubrics covered: <strong>{cov_count}/{len(active_rubrics)} ({cov_pct})</strong>
                            </div>
                        </div>
                        """)
                with c_act:
                    rem_id = rem.get("id") or rem.get("remedy_id")
                    if st.button("Inspect Materia Medica", key=f"btn_mm_diag_{abbr}_{rank_idx}", width="stretch"):
                        show_remedy_dialog(rem_id or abbr, db)

                if rank_idx == 1 and len(remedies) > 1:
                    margin_v = score - remedies[1].get("score", 0.0)
                    g3_c = sum(1 for c in covered_list if c.get("grade") == 3)
                    st.html(f"""
                        <div class="leading-callout">
                            <strong>Leading candidate summary:</strong> Leads candidate #2 ({esc(remedies[1].get('abbreviation'))}) by
                            <span class="mono-code">+{margin_v:.2f}</span> points, covering <strong>{g3_c}</strong> Grade 3 keynote rubrics.
                        </div>
                        """)

                st.markdown("**Score breakdown by rubric:**")
                if not covered_list:
                    st.caption("No contributing rubric entries cataloged.")
                else:
                    for cov in covered_list:
                        cov_id = cov.get("rubric_id") or cov.get("id")
                        cov_path = cov.get("path") or f"Rubric #{cov_id}"
                        cov_disp = format_rubric_path(cov_path)
                        cov_grade = int(cov.get("grade", 1))
                        cov_contrib = float(cov.get("contribution", 0.0))
                        page_label = get_rubric_page_label(db, cov_id, cov)

                        parts = [p.strip() for p in cov_disp.split(" › ")]
                        if len(parts) > 1:
                            crumb_html = (
                                f"<span class='rubric-path-ancestors'>{' › '.join(esc(p) for p in parts[:-1])} › </span>"
                                f"<span class='rubric-path-leaf'>{esc(parts[-1])}</span>"
                            )
                        else:
                            crumb_html = f"<span class='rubric-path-leaf'>{esc(cov_disp)}</span>"

                        g_cls = "grade-3" if cov_grade == 3 else ("grade-2" if cov_grade == 2 else "grade-1")
                        g_name = (
                            "Bold · Grade 3"
                            if cov_grade == 3
                            else ("Italic · Grade 2" if cov_grade == 2 else "Regular · Grade 1")
                        )
                        code_html = (
                            f"<code class='rubric-code'>#{esc(str(cov_id))}</code>" if cov_id is not None else ""
                        )
                        page_html = f"<span class='page-ref'>{esc(page_label)}</span>" if page_label else ""

                        st.html(f"""
                            <div class="breakdown-row">
                                <div class="breakdown-left">
                                    <div>
                                        <span class="{g_cls}">{esc(abbr)}</span>
                                        <span class="kent-muted"> ({g_name})</span> &mdash;
                                        {crumb_html}
                                    </div>
                                    <div class="rubric-meta-line">
                                        {code_html}
                                        {page_html}
                                    </div>
                                </div>
                                <div class="breakdown-pts">+{cov_contrib:.2f} pts</div>
                            </div>
                            """)

    st.markdown("---")
    # 3. Step Navigation Action Bar
    with st.container(key="sticky_bottom_nav"):
        col_s3_back, col_s3_recomp, col_s3_next = st.columns([1, 1.5, 1.5], vertical_alignment="center")
        with col_s3_back:
            if st.button("Back to Review", width="stretch"):
                st.session_state.workspace_step = 2
                st.rerun()
        with col_s3_recomp:
            slot_recomp = st.empty()
            if slot_recomp.button(
                "Recompute Totality Scores", type="secondary", width="stretch", key="btn_recompute_scores"
            ):
                with busy_slot(slot_recomp, "Recomputing...", key="btn_recompute_scores", type="secondary"):
                    with st.spinner("Re-ranking remedies with active rubric filters...", show_time=True):
                        skel = st.empty()
                        with skel.container():
                            st.skeleton(height=180, width="stretch")
                        if report and hasattr(pipeline, "ranker"):
                            rescored = rescore_report(pipeline.ranker, report, current_case)
                            st.session_state.current_report = rescored
                            current_case.report_data = rescored.to_dict()
                        else:
                            report = pipeline.repertorize_case(current_case)
                            st.session_state.current_report = report
                            current_case.report_data = report.to_dict()
                        skel.empty()
                        save_case(current_case)
                        st.toast("Totality scores recomputed.")
                        st.rerun()
        with col_s3_next:
            if st.button("View Clinical Report", type="primary", width="stretch", shortcut="Ctrl+Enter"):
                st.session_state.workspace_step = 4
                st.rerun()
