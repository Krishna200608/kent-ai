"""Differential Diagnosis & Side-by-Side Remedy Comparison Component (Phase 1 & 7).

Enables clinicians to compare 2 or 3 candidate remedies side-by-side, analyzing
shared totality symptoms, differential keynotes, and chapter representations.
"""

from __future__ import annotations

from typing import Any, Dict, List
import streamlit as st

from src.dashboard.constants import format_rubric_path, get_rubric_page_label
from src.dashboard.utils import esc
from src.data.kent_db import KentDB


def render_remedy_comparison(db: KentDB) -> None:
    """Render side-by-side differential comparison of 2 or 3 homeopathic remedies."""
    st.html("""
        <div class="kent-section-title">Differential Materia Medica: Remedy Comparison</div>
        <div class="kent-subtitle">Compare characteristic symptoms, mental generals, and differentiating keynotes across 2 or 3 candidate remedies.</div>
        <div class="kent-spacer-sm"></div>
        """)

    # Preload remedy catalogue for autocomplete selector
    with db.connect() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, abbreviation, full_name, 
                   (SELECT COUNT(*) FROM rubric_remedies WHERE remedy_id = r.id) as total_rubrics
            FROM remedies r
            WHERE abbreviation IS NOT NULL AND abbreviation != ''
            ORDER BY total_rubrics DESC
            LIMIT 250
            """)
        remedy_options = cur.fetchall()

    rem_label_map = {
        f"{r['abbreviation']} — {r['full_name']} ({r['total_rubrics']} rubrics)": r["id"] for r in remedy_options
    }
    labels_list = list(rem_label_map.keys())

    default_sel = []
    if len(labels_list) >= 2:
        default_sel = [labels_list[0], labels_list[1]]

    selected_labels = st.multiselect(
        "Select 2 or 3 remedies to differentiate:",
        options=labels_list,
        default=default_sel,
        max_selections=3,
        key="diff_remedies_multiselect",
        help="Type remedy abbreviation (e.g. 'Ars', 'Phos', 'Lach', 'Nux-v', 'Puls', 'Lyc')",
    )

    if len(selected_labels) < 2:
        st.info("Please select at least 2 remedies above to view their differential comparison.")
        return

    selected_ids = [rem_label_map[lbl] for lbl in selected_labels]

    # Fetch detailed stats for each selected remedy
    remedy_details: List[Dict[str, Any]] = []
    with db.connect() as conn:
        cur = conn.cursor()
        for r_id in selected_ids:
            cur.execute(
                """
                SELECT 
                    r.id, r.abbreviation, r.full_name, r.normalized,
                    (SELECT COUNT(*) FROM rubric_remedies rr WHERE rr.remedy_id = r.id) as total_rubrics,
                    (SELECT COUNT(*) FROM rubric_remedies rr JOIN rubrics rb ON rr.rubric_id = rb.id WHERE rr.remedy_id = r.id AND rb.section_id = 1) as mind_rubrics
                FROM remedies r
                WHERE r.id = ?
                """,
                (r_id,),
            )
            row = cur.fetchone()
            if row:
                keynotes = db.get_remedy_rubrics(
                    r_id, min_grade=3, limit=12, prioritize_mind=True, rank_by_specificity=True
                )
                remedy_details.append(
                    {
                        "id": row["id"],
                        "abbreviation": row["abbreviation"],
                        "full_name": row["full_name"],
                        "total_rubrics": row["total_rubrics"],
                        "mind_rubrics": row["mind_rubrics"],
                        "keynotes": keynotes,
                    }
                )

    # Render side-by-side columns
    cols = st.columns(len(remedy_details))
    for idx, rem in enumerate(remedy_details):
        with cols[idx]:
            with st.container(border=True):
                st.html(f"""
                    <div class="diff-card-head">
                        <div class="remedy-name-lg">{esc(rem['abbreviation'])}</div>
                        <div class="diff-full-name">{esc(rem['full_name'])}</div>
                        <div class="rubric-meta-line">
                            <span><strong>{rem['mind_rubrics']}</strong> in MIND</span> &middot;
                            <span><strong>{rem['total_rubrics']:,}</strong> total rubrics</span>
                        </div>
                    </div>
                    """)

                st.markdown("**Top Characteristic Keynotes (Grade 3 Bold):**")
                for kn in rem["keynotes"][:8]:
                    p = kn.get("path", "")
                    kn_id = kn.get("rubric_id")
                    clean_leaf = format_rubric_path(p)
                    is_mind = kn.get("section_name") == "MIND" or str(p).startswith("MIND")
                    sec_badge = (
                        "<span class='badge'>MIND</span>"
                        if is_mind
                        else f"<span class='kent-muted'>{esc(kn.get('section_name') or '')}</span>"
                    )
                    page_label = get_rubric_page_label(db, kn_id, kn)
                    page_html = f"<span class='page-ref'>{esc(page_label)}</span>" if page_label else ""
                    st.html(f"""
                        <div class="breakdown-row" tabindex="0" aria-label="{esc(p)}" title="{esc(p)}">
                            <div class="breakdown-left">
                                <div><span class="grade-3">{esc(rem['abbreviation'])}</span> &mdash; <span class="rubric-path-leaf">{esc(clean_leaf)}</span></div>
                                <div class="rubric-meta-line">{sec_badge} {page_html}</div>
                            </div>
                        </div>
                        """)
