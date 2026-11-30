"""Step 4 Clinical Report view, charts, score breakdowns, and dimensions grid."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from src.dashboard.components.busy import busy_slot
from src.dashboard.components.rubric_tree import render_rubric_card
from src.dashboard.components.totality_grid import render_classical_totality_matrix
from src.dashboard.constants import (
    APP_VERSION,
    MODEL_DISPLAY_NAME,
    format_rubric_path,
    get_rubric_page_label,
)
from src.dashboard.dimensions import DIMENSION_MAP, pluralize
from src.dashboard.pdf_exporter import generate_case_pdf
from src.dashboard.tokens import get_theme_tokens
from src.dashboard.utils import esc
from src.data.kent_db import KentDB
from src.models.case import ClinicalCase
from src.pipeline.orchestrator import PatientReport

logger = logging.getLogger("dashboard.views.step4")


def render_dimensions_grid(
    dims: Dict[str, Any], report: Optional[PatientReport] = None
):
    """Render 7-dimension clinical findings in clean neutral cards with provenance tooltips."""
    col1, col2, col3, col4 = st.columns(4)

    prov_hint = (
        "Extracted from clinical dialogue and mapped to Kent totality dimensions"
    )
    if report and report.matched_rubrics:
        top_cand = report.matched_rubrics[0]
        cand_path = top_cand.get("path") or top_cand.get("name") or "Repertory rubric"
        prov_hint = f"Matched rubric: {cand_path} (Totality Ranker)"

    entity_lookup: Dict[str, Dict[str, Any]] = {}
    if report and getattr(report, "entities", None):
        for ent in report.entities:
            if isinstance(ent, dict):
                t_key = ent.get("text", "").strip().lower()
                if t_key and t_key not in entity_lookup:
                    entity_lookup[t_key] = ent

    def format_badge(val: str, badge_cls: str, dim_code: str, dim_label: str) -> str:
        ent_meta = entity_lookup.get(val.strip().lower(), {})
        badge_extra = ""
        if ent_meta.get("is_unanimous"):
            badge_extra = " &middot; 4/4 agreement"
        elif ent_meta.get("votes") and ent_meta.get("total_models"):
            votes = ent_meta["votes"]
            total = ent_meta["total_models"]
            badge_extra = f" &middot; {votes}/{total} agreed"
        elif ent_meta.get("confidence"):
            conf_pct = int(ent_meta["confidence"] * 100)
            badge_extra = f" &middot; {conf_pct}%"

        return (
            f'<span class="badge {badge_cls}" tabindex="0" '
            f'aria-label="Dimension: {esc(dim_label)} ({esc(dim_code)}) | Finding: {esc(val)}" '
            f'title="Dimension: {esc(dim_label)} ({esc(dim_code)})&#10;Provenance: {esc(prov_hint)}">'
            f"{esc(val)}{badge_extra}</span>"
        )

    d_loc = DIMENSION_MAP["location"]
    d_sen = DIMENSION_MAP["sensation"]
    d_agg = DIMENSION_MAP["modality_agg"]
    d_amel = DIMENSION_MAP["modality_amel"]
    d_conc = DIMENSION_MAP["concomitant"]
    d_temp = DIMENSION_MAP["temporal"]
    d_ment = DIMENSION_MAP["mental"]
    empty_html = "<span class='dim-empty-text'>None recorded</span>"

    with col1:
        st.markdown(f"**{d_loc.label} ({d_loc.code}):**")
        locs = dims.get("location") or dims.get("LOC", [])
        st.html(
            "".join(format_badge(loc, d_loc.badge_class, d_loc.code, d_loc.label) for loc in locs)
            if locs
            else empty_html
        )

        st.markdown(f"**{d_sen.label} ({d_sen.code}):**")
        sens = dims.get("sensation") or dims.get("SEN", [])
        st.html(
            "".join(format_badge(s, d_sen.badge_class, d_sen.code, d_sen.label) for s in sens)
            if sens
            else empty_html
        )

    with col2:
        st.markdown(f"**{d_agg.label} ({d_agg.code}):**")
        aggs = dims.get("modality_agg") or dims.get("MOD_AGG", [])
        st.html(
            "".join(format_badge(a, d_agg.badge_class, d_agg.code, d_agg.label) for a in aggs)
            if aggs
            else empty_html
        )

        st.markdown(f"**{d_amel.label} ({d_amel.code}):**")
        amels = dims.get("modality_amel") or dims.get("MOD_AMEL", [])
        st.html(
            "".join(format_badge(a, d_amel.badge_class, d_amel.code, d_amel.label) for a in amels)
            if amels
            else empty_html
        )

    with col3:
        st.markdown(f"**{d_temp.label} ({d_temp.code}):**")
        temps = dims.get("temporal") or dims.get("TEMP", [])
        st.html(
            "".join(format_badge(t, d_temp.badge_class, d_temp.code, d_temp.label) for t in temps)
            if temps
            else empty_html
        )

        st.markdown(f"**{d_conc.label} ({d_conc.code}):**")
        concs = dims.get("concomitant") or dims.get("CONC", [])
        st.html(
            "".join(format_badge(c, d_conc.badge_class, d_conc.code, d_conc.label) for c in concs)
            if concs
            else empty_html
        )

    with col4:
        st.markdown(f"**{d_ment.label} ({d_ment.code}):**")
        ments = dims.get("mental") or dims.get("MENT", [])
        st.html(
            "".join(format_badge(m, d_ment.badge_class, d_ment.code, d_ment.label) for m in ments)
            if ments
            else empty_html
        )

        st.markdown("**Negated / Excluded:**")
        negs = dims.get("negated") or dims.get("NEG", [])
        st.html(
            "".join(format_badge(n, "badge-neg", "NEG", "Negated") for n in negs)
            if negs
            else "<span class='dim-empty-text'>None</span>"
        )


def render_repertorization_chart(remedies: List[Dict[str, Any]]):
    """Render interactive Plotly horizontal bar chart using active theme tokens."""
    if not remedies:
        st.info("No remedies match the specified totality threshold.")
        return

    theme_name = st.session_state.get("ui_theme", "light") if hasattr(st, "session_state") else "light"
    tokens = get_theme_tokens(str(theme_name))

    top_remedies = remedies[:12]
    df = pd.DataFrame(top_remedies).iloc[::-1]

    bar_colors = [
        tokens["accent"] if idx == len(df) - 1 else tokens["text_muted"]
        for idx in range(len(df))
    ]

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            y=df["abbreviation"] + " (" + df["full_name"] + ")",
            x=df["score"],
            orientation="h",
            marker=dict(
                color=bar_colors,
                opacity=0.88,
                line=dict(color=tokens["border"], width=1),
            ),
            text=[
                f"{s:.2f} ({pluralize(c, 'rubric', 'rubrics')})"
                for s, c in zip(df["score"], df["rubric_count"])
            ],
            textposition="auto",
            textfont=dict(color=tokens["text"], family="Inter, sans-serif", size=12),
            hoverinfo="text",
        )
    )

    fig.update_layout(
        title=dict(
            text="Candidate Remedies: Grade-Weighted Totality Scores",
            font=dict(color=tokens["text"], family="Newsreader, Georgia, serif", size=17),
        ),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=tokens["text"], family="Inter, sans-serif"),
        xaxis=dict(
            title="Weighted Totality Score",
            gridcolor=tokens["border"],
            zerolinecolor=tokens["border"],
            tickfont=dict(color=tokens["text_muted"]),
        ),
        yaxis=dict(
            gridcolor="rgba(0,0,0,0)",
            tickfont=dict(size=12, color=tokens["text"]),
        ),
        margin=dict(l=20, r=20, t=44, b=20),
        height=380,
    )

    st.plotly_chart(fig, width="stretch")


def render_report_view(
    report: PatientReport, db: KentDB, case: Optional[ClinicalCase] = None
):
    """Render comprehensive clinical repertorization report on warm paper surfaces."""
    with st.container(border=True, key="report_card"):
        col_rep_head, col_rep_dl = st.columns([3, 1])
        with col_rep_head:
            st.html(
                f"""
                <h2 class="kent-page-title">
                    Case Repertorization Report &mdash; <code class="case-id">{esc(report.patient_id)}</code>
                </h2>
                """
            )
            if case:
                demo_info = (
                    f" ({case.demographics_string})"
                    if (case.demographics_string and case.demographics_string != "Unspecified")
                    else ""
                )
                st.markdown(
                    f"**Patient:** {esc(case.patient_name)}{esc(demo_info)} &middot; "
                    f"**Complaint:** {esc(case.chief_complaint or 'Clinical Consultation')} &middot; "
                    f"**Engine:** {MODEL_DISPLAY_NAME} (v{APP_VERSION})"
                )
        with col_rep_dl:
            if case:
                pdf_key = f"rep_pdf_{case.case_id}_{case.updated_at}"
                pdf_bytes = st.session_state.get(pdf_key)
                if not pdf_bytes:
                    slot_pdf = st.empty()
                    if slot_pdf.button(
                        "Prepare PDF Export", key="btn_prep_rep_pdf", width="stretch"
                    ):
                        with busy_slot(
                            slot_pdf,
                            "Compiling PDF...",
                            key="btn_prep_rep_pdf",
                            type="secondary",
                        ):
                            with st.spinner("Compiling PDF report...", show_time=True):
                                skel = st.empty()
                                with skel.container():
                                    st.skeleton(height=45, width="stretch")
                                st.session_state[pdf_key] = generate_case_pdf(case)
                                skel.empty()
                                st.rerun()
                else:
                    st.download_button(
                        "Download PDF Report",
                        data=pdf_bytes,
                        file_name=f"{case.case_id}_clinical_report.pdf",
                        mime="application/pdf",
                        width="stretch",
                        key="btn_rep_dl_pdf",
                        on_click="ignore",
                    )
            st.download_button(
                "Export Markdown",
                data=report.to_markdown(),
                file_name=f"{report.patient_id}_repertorization.md",
                mime="text/markdown",
                width="stretch",
                key="btn_rep_dl_md",
                on_click="ignore",
            )
        st.markdown("---")

        summary_to_show = getattr(report, "clinical_summary", "") or (
            case.clinical_summary if case else ""
        )
        if not summary_to_show and case and case.is_ready_for_repertorization:
            try:
                from src.pipeline.case_summarizer import CaseSummarizer

                summary_to_show = CaseSummarizer().generate_summary(case, use_llm=False)
            except Exception:
                pass

        if summary_to_show:
            st.html(
                f"""
                <div class="report-summary-box">
                    <div class="report-summary-label">Clinical Case Summary</div>
                    <div class="narrative-box">{esc(summary_to_show)}</div>
                </div>
                """
            )

        st.html("<h3 class='kent-section-title'>1. Validated 7-Dimension Clinical Totality</h3>")
        render_dimensions_grid(report.dimensions, report=report)

    remedies = report.ranked_remedies
    active_rubrics = [r for r in report.matched_rubrics if not r.get("muted")]
    if remedies:
        top_rem = remedies[0]
        margin_html = ""
        if len(remedies) > 1:
            margin = top_rem.get("score", 0.0) - remedies[1].get("score", 0.0)
            margin_html = (
                f"<span class='report-sub-note'> Score advantage: "
                f"<span class='mono-code'>+{margin:.2f}</span> over #2 ({esc(remedies[1].get('abbreviation'))})</span>"
            )

        g3_count = sum(
            1 for cov in top_rem.get("rubrics_covered", []) if cov.get("grade") == 3
        )
        g3_items = [
            esc(format_rubric_path(cov.get("path") or "").split(" › ")[-1])
            for cov in top_rem.get("rubrics_covered", [])
            if cov.get("grade") == 3 and cov.get("path")
        ]

        why_items = []
        if g3_count > 0:
            preview_str = ", ".join(f"<em>'{name}'</em>" for name in g3_items[:2])
            why_items.append(
                f"<strong>Keynote affinity:</strong> High-grade match in {g3_count} Grade 3 rubrics ({preview_str})"
            )
        if len(remedies) > 1:
            margin_val = top_rem.get("score", 0.0) - remedies[1].get("score", 0.0)
            if margin_val > 0:
                why_items.append(
                    f"<strong>Totality margin:</strong> Holds a +{margin_val:.2f} advantage over #{2} ({esc(remedies[1].get('abbreviation'))})"
                )
        cov_pct_num = top_rem.get("coverage_ratio", 0) * 100
        why_items.append(
            f"<strong>Rubric coverage:</strong> Spans {top_rem.get('rubric_count')} of {len(active_rubrics)} active rubrics ({cov_pct_num:.0f}%)"
        )

        why_html = ""
        if why_items:
            bullets = "".join(f"<li>{item}</li>" for item in why_items)
            why_html = f"<ul class='report-why-list'>{bullets}</ul>"

        st.html(
            f"""
            <div class="report-lead-card">
                <div class="report-lead-kicker">Leading Candidate for Practitioner Review</div>
                <div class="report-lead-name">
                    {esc(top_rem.get('full_name'))}
                    <span class="report-lead-abbr">({esc(top_rem.get('abbreviation'))})</span>
                </div>
                <div class="kent-subtitle">
                    Covers <strong>{top_rem.get('rubric_count')} of {len(active_rubrics)}</strong> symptom rubrics
                    ({top_rem.get('coverage_ratio', 0)*100:.0f}% coverage) &middot; Weighted totality score:
                    <strong class="mono-code">{top_rem.get('score')}</strong>.{margin_html}
                </div>
                {why_html}
                <div class="report-sub-note">
                    Decision-support indication based on Kent's Repertory; verify keynotes and constitutional picture in primary Materia Medica.
                </div>
            </div>
            """
        )

        st.html("<h3 class='kent-section-title'>2. Remedy Totality Ranking</h3>")
        render_repertorization_chart(remedies)
        st.html(
            "<div class='report-sub-note'>"
            "<strong>Ranking Method:</strong> Classical Totality prioritizes remedies covering the largest proportion of patient rubrics, "
            "then orders by grade-weighted totality score (<span class='grade-3'>Grade 3 Bold = 3</span>, "
            "<span class='grade-2'>Grade 2 Italic = 2</span>, <span class='grade-1'>Grade 1 Regular = 1</span>)."
            "</div>"
        )

        table_data = []
        for idx, r in enumerate(remedies[:10], start=1):
            cov_pct = f"{r.get('coverage_ratio', 0)*100:.0f}%"
            table_data.append(
                {
                    "Rank": f"#{idx}",
                    "Remedy": r.get("full_name"),
                    "Abbr": r.get("abbreviation"),
                    "Total Score": r.get("score"),
                    "Rubrics Covered": f"{r.get('rubric_count')}/{len(active_rubrics)} ({cov_pct})",
                }
            )
        st.dataframe(pd.DataFrame(table_data), width="stretch", hide_index=True)

        with st.expander("Score breakdown by candidate remedy", expanded=False):
            st.html(
                "<div class='grid-legend'>"
                "<span><span class='grade-3'>Bold</span> = Grade 3 &middot; "
                "<span class='grade-2'>Italic</span> = Grade 2 &middot; "
                "<span class='grade-1'>Regular</span> = Grade 1</span>"
                "</div>"
            )
            for idx, r in enumerate(remedies[:6], start=1):
                r_abbr = r.get("abbreviation", "")
                r_full = r.get("full_name") or r_abbr
                r_score = r.get("score", 0.0)
                st.markdown(f"**#{idx} {esc(r_full)} ({esc(r_abbr)})** — Score `{r_score}`")
                for cov in r.get("rubrics_covered", []):
                    cov_id = cov.get("rubric_id") or cov.get("id")
                    cov_disp = format_rubric_path(cov.get("path") or f"Rubric #{cov_id}")
                    cov_grade = int(cov.get("grade", 1))
                    cov_contrib = float(cov.get("contribution", 0.0))
                    page_label = get_rubric_page_label(db, cov_id, cov)

                    g_cls = "grade-3" if cov_grade == 3 else ("grade-2" if cov_grade == 2 else "grade-1")
                    parts = [p.strip() for p in cov_disp.split(" › ")]
                    if len(parts) > 1:
                        crumb_html = (
                            f"<span class='rubric-path-ancestors'>{' › '.join(esc(p) for p in parts[:-1])} › </span>"
                            f"<span class='rubric-path-leaf'>{esc(parts[-1])}</span>"
                        )
                    else:
                        crumb_html = f"<span class='rubric-path-leaf'>{esc(cov_disp)}</span>"

                    code_html = f"<code class='rubric-code'>#{esc(str(cov_id))}</code>" if cov_id is not None else ""
                    page_html = f"<span class='page-ref'>{esc(page_label)}</span>" if page_label else ""
                    st.html(
                        f"""
                        <div class="breakdown-row">
                            <div class="breakdown-left">
                                <div><span class="{g_cls}">{esc(r_abbr)}</span> (Grade {cov_grade}) &mdash; {crumb_html}</div>
                                <div class="rubric-meta-line">{code_html} {page_html}</div>
                            </div>
                            <div class="breakdown-pts">+{cov_contrib:.2f} pts</div>
                        </div>
                        """
                    )

        st.html("<h3 class='kent-section-title'>3. Classical Repertorization Matrix</h3>")
        render_classical_totality_matrix(report, db, case=case, allow_toggles=True)

    st.html(f"<h3 class='kent-section-title'>4. Matched Kent Repertory Rubrics ({len(active_rubrics)})</h3>")
    for r in active_rubrics:
        render_rubric_card(r, db)

    st.html(
        """
        <div class="report-paper-disclaimer">
            <strong>Clinical Decision-Support Notice:</strong> Kent-AI is an investigational tool for classical homeopathic repertorization.
            It does not provide medical diagnoses or autonomous prescriptions. Verify all repertory indications and page references against primary homeopathic literature.
        </div>
        """
    )


def render_step4_report(current_case: ClinicalCase, db: KentDB) -> None:
    """Render Step 4: Clinical Report view."""
    report = st.session_state.get("current_report")
    if not report and current_case.report_data:
        try:
            report = PatientReport(
                patient_id=current_case.report_data.get(
                    "patient_id", current_case.case_id
                ),
                transcript=current_case.report_data.get("transcript", ""),
                dimensions=current_case.report_data.get(
                    "dimensions", current_case.dimensions
                ),
                matched_rubrics=current_case.report_data.get("matched_rubrics", []),
                ranked_remedies=current_case.report_data.get("ranked_remedies", []),
                search_queries=current_case.report_data.get("search_queries", []),
                entities=current_case.report_data.get("entities", []),
            )
            st.session_state.current_report = report
        except Exception:
            pass

    if report:
        col_back_rep, _ = st.columns([1.2, 4])
        with col_back_rep:
            if st.button("Back to Analysis", width="stretch"):
                st.session_state.workspace_step = 3
                st.rerun()

        render_report_view(report, db, case=current_case)
    else:
        st.warning(
            "No report generated for this case yet. Complete symptom review and repertorization first."
        )
        if st.button("Start intake", type="primary"):
            st.session_state.workspace_step = 1
            st.rerun()
