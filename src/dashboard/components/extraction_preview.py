"""Two-column interactive extraction preview with highlighted spans and clinical chips."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict, List
import streamlit as st

from src.dashboard.components.icons import get_icon
from src.dashboard.dimensions import KENT_DIMENSIONS_ORDERED
from src.dashboard.utils import esc, safe_rerun_fragment
from src.pipeline.narrative import missing_recommended_dimensions

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from src.chatbot.dialogue_manager import DialogueManager
    from src.models.case import ClinicalCase


def build_highlighted_narrative_html(text: str, spans: List[Dict[str, Any]]) -> str:
    """Build safe HTML of narrative text with non-overlapping <mark> tags per dimension.

    Guarantees:
    - HTML is escaped (raw script/tags stay inert).
    - Offsets clamped to [0, len(text)].
    - Overlapping spans resolved deterministically.
    - If offsets missing or None, plain escaped text is returned.

    Args:
        text: Clinical narrative raw text.
        spans: List of dicts with 'start', 'end', and 'code' or 'label'.

    Returns:
        Safe HTML string ready to render.
    """
    if not text:
        return ""

    valid_spans: List[Dict[str, Any]] = []
    text_len = len(text)
    for sp in spans:
        s = sp.get("start")
        e = sp.get("end")
        if s is not None and e is not None:
            try:
                s_int = int(s)
                e_int = int(e)
                clamped_s = max(0, min(s_int, text_len))
                clamped_e = max(clamped_s, min(e_int, text_len))
                if clamped_e > clamped_s:
                    sec_raw = sp.get("secondary_codes") or sp.get("secondary_labels") or []
                    sec_codes = [str(sc).strip().upper() for sc in sec_raw if str(sc).strip()]
                    valid_spans.append(
                        {
                            "start": clamped_s,
                            "end": clamped_e,
                            "code": str(sp.get("code") or sp.get("label") or "DIM").upper(),
                            "secondary_codes": sec_codes,
                        }
                    )
            except (ValueError, TypeError) as err:
                logger.debug("Skipping extraction span with invalid offsets (%s): %s", sp, err)
                continue

    if not valid_spans:
        return f"<div class='narrative-box'>{esc(text)}</div>"

    # Sort spans by start asc, end desc
    valid_spans.sort(key=lambda x: (x["start"], -x["end"]))

    # Resolve overlaps greedily (first span wins); merge identical [start, end) multi-label spans
    non_overlapping: List[Dict[str, Any]] = []
    cur_end = 0
    for sp in valid_spans:
        if non_overlapping and sp["start"] == non_overlapping[-1]["start"] and sp["end"] == non_overlapping[-1]["end"]:
            prev = non_overlapping[-1]
            candidates = [sp["code"], *sp.get("secondary_codes", [])]
            for cand in candidates:
                if cand != prev["code"] and cand not in prev["secondary_codes"]:
                    prev["secondary_codes"].append(cand)
        elif sp["start"] >= cur_end:
            non_overlapping.append(sp)
            cur_end = sp["end"]

    parts: List[str] = []
    last_idx = 0
    for sp in non_overlapping:
        s = sp["start"]
        e = sp["end"]
        if s > last_idx:
            parts.append(esc(text[last_idx:s]))
        code = esc(sp["code"])
        cls_code = f"mark-{code.lower()}"
        span_content = esc(text[s:e])
        sec_tags = "".join(
            f'<span class="mark-tag mark-tag-secondary">{esc(sc)}</span>'
            for sc in sp.get("secondary_codes", [])
            if sc != sp["code"]
        )
        parts.append(
            f'<mark class="dim-mark {cls_code}">{span_content}' f'<span class="mark-tag">{code}</span>{sec_tags}</mark>'
        )
        last_idx = e

    if last_idx < text_len:
        parts.append(esc(text[last_idx:]))

    return f"<div class='narrative-box highlighted-narrative-container'>{''.join(parts)}</div>"


def render_extraction_preview(case: ClinicalCase, dm: DialogueManager) -> None:
    """Render two-column extraction preview: highlighted narrative and extracted chips."""
    meta = getattr(case, "extraction_meta", {}) or {}
    items_by_dim = meta.get("items", {})

    # Collect spans for left column
    all_spans: List[Dict[str, Any]] = []
    for dim in KENT_DIMENSIONS_ORDERED:
        for it in items_by_dim.get(dim.key, []):
            if it.get("start") is not None and it.get("end") is not None:
                all_spans.append(
                    {
                        "start": it["start"],
                        "end": it["end"],
                        "code": dim.code,
                        "secondary_codes": [
                            str(sc).upper() for sc in (it.get("secondary_labels") or []) if str(sc).strip()
                        ],
                    }
                )

    col_left, col_right = st.columns([1, 1], gap="medium")

    with col_left:
        with st.container(border=True):
            st.html(f"""
                <div class="preview-card-head">
                    <span class="kent-card-title">Annotated Narrative</span>
                    <span class="kent-muted">{len(all_spans)} spans</span>
                </div>
                """)
            narrative_html = build_highlighted_narrative_html(case.transcript, all_spans)
            st.html(narrative_html)

    with col_right:
        with st.container(border=True):
            ext_mode = str(meta.get("extraction_mode", "")).strip()
            mode_labels = {
                "llm": "Extraction: LLM verified",
                "encoder_only": "Extraction: Encoder + rules",
                "heuristic_fallback": "Extraction: Heuristic fallback",
                "mock": "Extraction: Mock",
            }
            mode_badge = (
                f'<span class="badge preview-chip">{esc(mode_labels.get(ext_mode, f"Extraction: {ext_mode}"))}</span>'
                if ext_mode
                else ""
            )
            st.html(f"""
                <div class="preview-card-head">
                    <span class="kent-card-title">Extracted Dimensions</span>
                    <span class="preview-count">{case.filled_dimensions_count} of 7 captured</span>
                </div>
                {f'<div class="kent-spacer-sm"></div><div>{mode_badge}</div>' if mode_badge else ''}
                """)

            # Build confidence and origin lookups
            conf_map: Dict[str, float] = {}
            origin_map: Dict[str, str] = {}
            for d_key, it_list in items_by_dim.items():
                for it in it_list:
                    txt_k = str(it.get("text", "")).strip().lower()
                    if not txt_k:
                        continue
                    if "confidence" in it and it["confidence"] is not None:
                        conf_map[txt_k] = float(it["confidence"])
                    raw_orig = str(it.get("origin") or "").strip().lower()
                    if raw_orig in {"encoder", "text", "model"}:
                        origin_map[txt_k] = "model"
                    elif raw_orig:
                        origin_map[txt_k] = raw_orig

            has_any = False
            saw_origins: set[str] = set()
            for dim in KENT_DIMENSIONS_ORDERED:
                vals = case.dimensions.get(dim.key, [])
                if vals:
                    has_any = True
                    chips_html = []
                    for v in vals:
                        v_low = v.strip().lower()
                        c_val = conf_map.get(v_low)
                        orig_val = origin_map.get(v_low, "rule")
                        saw_origins.add(orig_val)
                        check_badge = (
                            '<span class="badge-flag-warn">Review</span>' if c_val is not None and c_val < 0.5 else ""
                        )
                        conf_tip = f"{int(c_val * 100)}%" if c_val is not None else "-"
                        tip = f"Source: {orig_val} · Confidence: {conf_tip}"
                        chips_html.append(
                            f'<span class="badge preview-chip {dim.badge_class}" '
                            f'title="{esc(tip)}">{esc(v)}{check_badge}</span>'
                        )
                    st.html(f"""
                        <div class="preview-dim-group">
                            <div class="preview-dim-label">{esc(dim.label)}</div>
                            <div>{''.join(chips_html)}</div>
                        </div>
                        """)

            if not has_any:
                st.caption("No symptom dimensions captured.")
            else:
                if (
                    case.dimensions.get("mental")
                    and not case.dimensions.get("location")
                    and not case.dimensions.get("sensation")
                ):
                    st.caption("Location / Sensation not mentioned (expected for mind-only).")
                if saw_origins:
                    src_summary = ", ".join(sorted(saw_origins))
                    st.caption(f"Span sources: {src_summary} (hover chips for details)")

            # Negated findings
            negated = meta.get("negated", [])
            if negated:
                neg_chips = "".join(
                    f'<span class="badge badge-neg preview-chip">' f'{get_icon("block", size=11)} {esc(n)}</span>'
                    for n in negated
                )
                st.html(f"""
                    <div class="preview-neg-section">
                        <div class="preview-neg-title">Denied (Negated Findings)</div>
                        <div>{neg_chips}</div>
                    </div>
                    """)

    # Missing recommended dimensions check & action footer (atomic replacement prevents ghosted buttons in fragment reruns)
    missing_rec = missing_recommended_dimensions(case)
    footer_slot = st.empty()
    with footer_slot.container():
        if missing_rec:
            rec_str = ", ".join(missing_rec)
            st.warning(
                f"Not yet captured: **{rec_str}**. These strongly shape the homeopathic repertorization.",
            )
            col_m1, col_m2, col_m3 = st.columns([1, 1, 1])
            with col_m1:
                if st.button(
                    "Edit text",
                    type="secondary",
                    width="stretch",
                    key="btn_edit_paste_text_gaps",
                ):
                    st.session_state.paste_preview = None
                    safe_rerun_fragment()
            with col_m2:
                if st.button(
                    "Fill gaps with dialogue",
                    type="secondary",
                    width="stretch",
                    key="btn_fill_gaps_dialogue",
                ):
                    dm.resume_from_case(case)
                    st.session_state.intake_mode_select = "Guided conversation"
                    st.session_state.paste_preview = None
                    st.rerun(scope="app")
            with col_m3:
                if st.button(
                    "Continue anyway",
                    type="primary",
                    width="stretch",
                    key="btn_continue_anyway",
                ):
                    st.session_state.workspace_step = 2
                    st.rerun(scope="app")
        else:
            col_act1, col_act2 = st.columns([1, 1])
            with col_act1:
                if st.button(
                    "Edit text",
                    type="secondary",
                    width="stretch",
                    key="btn_edit_paste_text",
                ):
                    st.session_state.paste_preview = None
                    safe_rerun_fragment()
            with col_act2:
                if st.button(
                    "Continue to Review",
                    type="primary",
                    width="stretch",
                    key="btn_continue_to_review",
                ):
                    st.session_state.workspace_step = 2
                    st.rerun(scope="app")
