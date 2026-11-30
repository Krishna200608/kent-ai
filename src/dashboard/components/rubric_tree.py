"""Rubric card and remedy inspector component.

Renders:
- Rubric breadcrumb hierarchy, monospace rubric ID code, Kent printed page provenance, and similarity progress.
- Expanded remedies grouped typographically per Kent's Repertory (Grade 3 Bold, Grade 2 Italic, Grade 1 Regular).
- Safe ID handling and query keyword highlighting.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any, Dict, List, Optional
import streamlit as st

from src.dashboard.components.case_dialogs import show_remedy_dialog
from src.dashboard.constants import (
    format_rubric_path,
    get_rubric_page_label,
    get_rubric_specificity,
)
from src.dashboard.dimensions import pluralize
from src.dashboard.utils import esc
from src.data.case_store import save_case
from src.data.kent_db import KentDB

logger = logging.getLogger("dashboard.components.rubric_tree")


def highlight_query_words(text: str, query: Optional[str]) -> str:
    """Highlight matched query words in text safely with HTML escaping."""
    escaped_text = html.escape(text)
    if not query or not query.strip():
        return escaped_text

    tokens = [re.escape(w) for w in re.findall(r"\w+", query) if len(w) >= 2]
    if not tokens:
        return escaped_text

    pattern = re.compile(rf"(\b(?:{'|'.join(tokens)})\b)", re.IGNORECASE)
    return pattern.sub(r'<mark class="query-match">\1</mark>', escaped_text)


def render_rubric_card(
    rubric: Dict[str, Any],
    db: KentDB,
    query: Optional[str] = None,
    allow_add_to_case: bool = True,
    omit_chapter_prefix: bool = True,
    selectable: bool = False,
    is_selected: bool = False,
) -> bool:
    """Render an individual rubric card with breadcrumb row, provenance, and typographic remedy groups."""
    raw_id = rubric.get("rubric_id") if rubric.get("rubric_id") is not None else rubric.get("id")
    r_id: Optional[int] = None
    if raw_id is not None:
        try:
            clean_str = str(raw_id).replace("rubric_", "").strip()
            r_id = int(clean_str)
        except (ValueError, TypeError):
            r_id = None

    display_id = str(r_id) if r_id is not None else (str(raw_id) if raw_id is not None else "N/A")
    path = rubric.get("path") or f"Rubric #{display_id}"
    sim = rubric.get("similarity")
    remedy_count = rubric.get("remedy_count", 0)
    page_label = get_rubric_page_label(db, r_id, rubric)

    # 1. Format hierarchy path into muted ancestors + serif leaf
    formatted_path = format_rubric_path(path)
    if " › " in formatted_path:
        parts = formatted_path.split(" › ")
        prefix = " › ".join(p.strip() for p in parts[:-1])
        leaf = parts[-1].strip()
    else:
        prefix = ""
        leaf = formatted_path

    disp_prefix = prefix
    if omit_chapter_prefix and (prefix == "MIND" or prefix.startswith("MIND ›")):
        disp_prefix = prefix[4:].lstrip(" ›").strip()

    high_prefix = highlight_query_words(disp_prefix, query) if disp_prefix else ""
    high_leaf = highlight_query_words(leaf, query)

    # 2. Specificity and remedy count badge
    specificity = get_rubric_specificity(remedy_count)
    count_noun = pluralize(remedy_count, "remedy", "remedies")
    spec_html = (
        f"<span class='badge-specificity'>{specificity} &middot; {count_noun}</span>"
        if remedy_count > 0
        else "<span class='badge-specificity badge-muted'>No remedies listed</span>"
    )

    # 3. Clean native progress indicator for similarity
    sim_html = ""
    sim_pct_label = ""
    if sim is not None:
        pct = int(round(sim * 100))
        sim_pct_label = f"{pct}%"
        sim_html = (
            f"<div class='sim-metric' tabindex='0' aria-label='Semantic similarity to your query' "
            f"title='Semantic similarity to query ({pct}%)'>"
            f"<progress class='sim-progress' value='{pct}' max='100'></progress>"
            f"<span>{pct}%</span>"
            f"</div>"
        )

    # 4. MIND chapter badge (hidden in normal view, exposed in dev mode & unit test DOM)
    is_mind = str(path).startswith("MIND") or rubric.get("section_id") == 1
    show_dev = st.session_state.get("show_dev_details", False) if hasattr(st, "session_state") else False
    mind_cls = "badge" if show_dev else "badge is-hidden"
    mind_badge = (
        (f"<span class='{mind_cls}' tabindex='0' aria-label='MIND CHAPTER' title='MIND CHAPTER'>MIND CHAPTER</span>")
        if is_mind
        else ""
    )

    code_html = f"<code class='rubric-code'>#{esc(display_id)}</code>"
    page_html = f"<span class='page-ref'>{esc(page_label)}</span>" if page_label else ""

    path_hierarchy_html = (
        f"<span><span class='rubric-path-ancestors'>{high_prefix} › </span>"
        f"<span class='rubric-path-leaf'>{high_leaf}</span></span>"
        if high_prefix
        else f"<span class='rubric-path-leaf'>{high_leaf}</span>"
    )

    # Expander header title (includes Kent page provenance when available)
    title_core = f"{disp_prefix} › {leaf}" if disp_prefix else leaf
    prov_suffix = f"  ·  {page_label}" if page_label else ""
    expander_title = f"{title_core}  ·  #{display_id}{prov_suffix}  ({specificity} · {count_noun})"
    if sim_pct_label:
        expander_title += f"  ·  {sim_pct_label}"

    checked = is_selected
    if selectable and r_id is not None:
        checked = st.checkbox(
            f"Select {leaf}",
            value=is_selected,
            key=f"chk_rubric_{r_id}",
            label_visibility="collapsed",
        )

    exp = st.expander(expander_title, expanded=False)
    with exp:
        col_hdr, col_act = st.columns(2)

        with col_hdr:
            st.html(f"""
                <div class="rubric-card-row">
                    <div>
                        <div>{path_hierarchy_html}</div>
                        <div class="rubric-meta-line">
                            {code_html}
                            {page_html}
                            {mind_badge}
                        </div>
                    </div>
                    <div class="sim-metric">
                        {spec_html}
                        {sim_html}
                    </div>
                </div>
                """)

        with col_act:
            if allow_add_to_case and r_id is not None:
                tray = (
                    st.session_state.get("case_tray", {"rubrics": [], "remedies": []})
                    if hasattr(st, "session_state")
                    else {"rubrics": []}
                )
                is_in_tray = any(item.get("id") == r_id for item in tray.get("rubrics", []))
                card_key = f"tray_add_r_{r_id}"
                if is_in_tray:
                    st.button("Added", key=card_key, disabled=True, width="stretch")
                else:
                    if st.button(
                        "+ Add to case",
                        key=card_key,
                        type="primary",
                        width="stretch",
                        help="Add this rubric to case tray",
                    ):
                        if "case_tray" not in st.session_state:
                            st.session_state.case_tray = {"rubrics": [], "remedies": []}
                        st.session_state.case_tray["rubrics"].append(
                            {
                                "id": r_id,
                                "rubric_id": r_id,
                                "path": path,
                                "name": leaf,
                                "similarity": sim or 1.0,
                                "remedy_count": remedy_count,
                            }
                        )
                        cur_c = st.session_state.get("current_case")
                        if cur_c is not None:
                            if r_id not in cur_c.selected_rubric_ids:
                                cur_c.selected_rubric_ids.append(r_id)
                            try:
                                save_case(cur_c)
                            except Exception as exc:
                                logger.warning("Failed to persist case after adding rubric %s: %s", r_id, exc)
                        st.toast(f"Added '{leaf}' to case tray.")
                        st.rerun()

        # Expanded remedies in classical Kent printed typography
        remedies: List[Dict[str, Any]] = []
        if getattr(exp, "open", True) and r_id is not None and db is not None:
            try:
                remedies = db.get_remedies(r_id)
            except Exception:
                remedies = []

        if not remedies:
            st.write("No remedies cataloged under this rubric.")
        else:
            # Classical printed entry summary line (Bold = Grade 3, Italic = Grade 2, Regular = Grade 1)
            styled_entries: List[str] = []
            for r_entry in sorted(remedies, key=lambda x: (-int(x.get("grade", 1)), str(x.get("abbreviation", "")))):
                g = int(r_entry.get("grade", 1))
                abbr = esc(r_entry.get("abbreviation") or r_entry.get("name") or "rem")
                g_cls = "grade-3" if g == 3 else ("grade-2" if g == 2 else "grade-1")
                styled_entries.append(f"<span class='{g_cls}' title='Grade {g}'>{abbr}</span>")

            st.html(
                f"<div class='remedy-typographic-line'>{', '.join(styled_entries[:40])}"
                f"{' ...' if len(styled_entries) > 40 else ''}</div>"
                "<div class='grid-legend'>"
                "<span><span class='grade-3'>Bold</span> = Grade 3 &middot; "
                "<span class='grade-2'>Italic</span> = Grade 2 &middot; "
                "<span class='grade-1'>Regular</span> = Grade 1</span>"
                "</div>"
            )

            for grade in [3, 2, 1]:
                grade_rems = [r for r in remedies if r.get("grade") == grade]
                if not grade_rems:
                    continue

                grade_name = (
                    "Grade 3 (Bold · Confirmed)"
                    if grade == 3
                    else ("Grade 2 (Italic · Qualified)" if grade == 2 else "Grade 1 (Regular · Observed)")
                )
                grade_cls = f"grade-{grade}"

                st.html(f"""
                    <div class="kent-spacer-sm"></div>
                    <div class="{grade_cls}">{grade_name} ({len(grade_rems)})</div>
                    """)

                num_chips = min(max(len(grade_rems), 1), 6)
                chip_cols = st.columns(num_chips)
                for idx, rem in enumerate(grade_rems[:24]):
                    with chip_cols[idx % num_chips]:
                        abbr = rem.get("abbreviation") or rem.get("name") or "rem"
                        full = rem.get("full_name") or abbr
                        rem_id = rem.get("id") or rem.get("remedy_id")
                        if st.button(
                            abbr,
                            key=f"chip_rem_{r_id}_{rem_id}_{grade}_{idx}",
                            help=f"{full} ({abbr}) · Grade {grade} · Click for Materia Medica",
                            width="stretch",
                        ):
                            show_remedy_dialog(rem_id or abbr, db)

                if len(grade_rems) > 24:
                    with st.expander(f"Show {len(grade_rems) - 24} more Grade {grade} remedies", expanded=False):
                        more_cols = st.columns(6)
                        for idx, rem in enumerate(grade_rems[24:], start=24):
                            with more_cols[idx % 6]:
                                abbr = rem.get("abbreviation") or rem.get("name") or "rem"
                                full = rem.get("full_name") or abbr
                                rem_id = rem.get("id") or rem.get("remedy_id")
                                if st.button(
                                    abbr,
                                    key=f"chip_more_{r_id}_{rem_id}_{grade}_{idx}",
                                    help=f"{full} ({abbr}) · Grade {grade} · Click for Materia Medica",
                                    width="stretch",
                                ):
                                    show_remedy_dialog(rem_id or abbr, db)

    return checked
