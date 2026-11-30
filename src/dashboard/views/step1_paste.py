"""Step 1 Paste Clinical Narrative view (structured extraction from clinical notes) (Phase 4 & UI Overhaul)."""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional
import streamlit as st

from src.dashboard.components.extraction_preview import render_extraction_preview
from src.dashboard.components.icons import get_icon
from src.dashboard.examples import CLINICAL_VIGNETTES, get_vignette_by_title
from src.dashboard.session import ENGINE_OPTIONS
from src.dashboard.utils import esc, safe_rerun_fragment
from src.data.bio_tagger import BIOTagger
from src.data.case_store import save_case
from src.models.case import CANONICAL_DIMENSIONS, ClinicalCase
from src.pipeline.narrative import derive_chief_complaint
from src.pipeline.safety import screen_red_flags

if TYPE_CHECKING:
    from src.chatbot.dialogue_manager import DialogueManager


def _dim_code_for_key(dim_key: str) -> str:
    return {
        "location": "LOC",
        "sensation": "SEN",
        "modality_agg": "MOD_AGG",
        "modality_amel": "MOD_AMEL",
        "concomitant": "CONC",
        "temporal": "TEMP",
        "mental": "MENT",
    }.get(dim_key, dim_key.upper())


def _nearest_clause_hint(clean_text: str, phrase: str, dim_key: str) -> Optional[int]:
    """Estimate character offset of the clause most relevant to phrase/dimension."""
    from src.models.text_rules import split_clinical_clauses

    p_low = phrase.strip().lower()
    dim_cues = {
        "modality_agg": (
            "worse",
            "aggrav",
            "can't stand",
            "can't tolerate",
            "can't bear",
            "angrier",
        ),
        "modality_amel": ("better", "reliev", "sooth", "eas"),
        "temporal": (
            "morning",
            "evening",
            "dusk",
            "night",
            "dark",
            "midnight",
            "a.m.",
            "p.m.",
            "am",
            "pm",
        ),
        "location": ("pain", "stomach", "head", "temple", "chest", "forehead"),
        "sensation": ("pain", "burning", "throbbing", "sharp", "ache", "stitching"),
    }.get(dim_key, ())

    best_pos: Optional[int] = None
    best_score = -1
    for c_start, _, clause in split_clinical_clauses(clean_text):
        c_low = clause.lower()
        if p_low not in c_low:
            continue
        score = sum(1 for cue in dim_cues if cue in c_low)
        if score > best_score:
            best_score = score
            best_pos = c_start + c_low.find(p_low)
    return best_pos


def build_text_extracted_items(
    clean_text: str,
    profile_or_dims: Any,
    raw_spans: Optional[List[Dict[str, Any]]] = None,
    origin: str = "text",
    confidence_overrides: Optional[Dict[str, float]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """Build Case extraction_meta items carrying direct entity offsets without fake confidence."""
    new_items: Dict[str, List[Dict[str, Any]]] = {k: [] for k in CANONICAL_DIMENSIONS}
    spans_pool = [s for s in (raw_spans or []) if isinstance(s, dict)]
    tagger = BIOTagger(allow_unknown_labels=True)
    overrides = confidence_overrides or {}
    ext_mode = str(getattr(profile_or_dims, "extraction_mode", "") or "").lower()
    fallback_origin = (
        "llm" if ext_mode == "llm" else ("voice" if origin == "voice" else "rule")
    )

    for dim_key in CANONICAL_DIMENSIONS:
        dim_code = _dim_code_for_key(dim_key)
        if isinstance(profile_or_dims, dict):
            dim_vals = profile_or_dims.get(dim_key, []) or []
        else:
            dim_vals = getattr(profile_or_dims, dim_key, []) or []

        for val in dim_vals:
            val_obj = val if isinstance(val, dict) else {"text": str(val)}
            v_clean = str(val_obj.get("text", "")).strip()
            if not v_clean:
                continue
            v_low = v_clean.lower()
            v_start = val_obj.get("start")
            v_end = val_obj.get("end")

            # 1. Exact text or explicit offset overlap match against arbitrated spans (no loose substring!)
            sp: Optional[Dict[str, Any]] = None
            exact_candidates = [
                s for s in spans_pool if str(s.get("text", "")).strip().lower() == v_low
            ]
            if exact_candidates:
                sp = next(
                    (
                        s
                        for s in exact_candidates
                        if dim_code
                        in [
                            str(lb).upper()
                            for lb in (s.get("labels") or [s.get("label", "")])
                        ]
                    ),
                    exact_candidates[0],
                )
            elif v_start is not None and v_end is not None:
                overlap_candidates = [
                    s
                    for s in spans_pool
                    if s.get("start") is not None
                    and s.get("end") is not None
                    and max(int(v_start), int(s["start"]))
                    < min(int(v_end), int(s["end"]))
                ]
                if overlap_candidates:
                    sp = next(
                        (
                            s
                            for s in overlap_candidates
                            if dim_code
                            in [
                                str(lb).upper()
                                for lb in (s.get("labels") or [s.get("label", "")])
                            ]
                        ),
                        overlap_candidates[0],
                    )

            start_pos = v_start
            end_pos = v_end
            secondary_labels: List[str] = []
            raw_conf: Optional[float] = None
            item_origin = fallback_origin

            if sp is not None:
                if sp.get("start") is not None and sp.get("end") is not None:
                    start_pos = sp["start"]
                    end_pos = sp["end"]
                span_labels = [
                    str(lb).upper()
                    for lb in (sp.get("labels") or [sp.get("label", "")])
                    if str(lb).strip()
                ]
                secondary_labels = [lb for lb in span_labels if lb != dim_code]
                raw_conf_val = (
                    sp.get("score")
                    if sp.get("score") is not None
                    else sp.get("confidence")
                )
                if raw_conf_val is not None:
                    raw_conf = float(raw_conf_val)
                item_origin = str(sp.get("origin") or origin)
            else:
                # 2. Only fall back to align_entity_offsets when no offset span matched (e.g. LLM text)
                hint = _nearest_clause_hint(clean_text, v_clean, dim_key)
                aligned = tagger.align_entity_offsets(
                    clean_text,
                    {"text": v_clean, "label": dim_key, "hint_pos": hint},
                )
                if aligned is not None:
                    start_pos = aligned.start
                    end_pos = aligned.end

            item_conf: Optional[float] = overrides.get(v_low, raw_conf)
            item_dict: Dict[str, Any] = {
                "text": v_clean,
                "confidence": float(item_conf) if item_conf is not None else None,
                "start": start_pos,
                "end": end_pos,
                "origin": item_origin,
            }
            if secondary_labels:
                item_dict["secondary_labels"] = secondary_labels
            new_items[dim_key].append(item_dict)
    return new_items


def _on_example_pill_change() -> None:
    """Callback when user selects an example clinical vignette pill."""
    selected = st.session_state.get("example_pill_select")
    if selected:
        v = get_vignette_by_title(selected)
        if v:
            st.session_state.paste_text = v.narrative
            st.session_state.paste_preview = None


@st.fragment
def render_step1_paste_view(
    current_case: ClinicalCase, dm: DialogueManager, pipeline: Any
) -> None:
    """Render the Paste Clinical Narrative view with word count, local privacy badge, and extraction stages."""
    # Example pills above the form
    example_titles = [v.title for v in CLINICAL_VIGNETTES]
    st.html("<div class='kent-subtitle'>Try an example vignette:</div>")
    st.pills(
        "Try an example",
        example_titles,
        key="example_pill_select",
        label_visibility="collapsed",
        on_change=_on_example_pill_change,
    )

    with st.form("paste_intake", border=True):
        st.html(
            "<div class='kent-card-title'>Clinical Narrative Notes</div><div class='kent-spacer-sm'></div>"
        )
        narrative_text = st.text_area(
            "Clinical Narrative Notes",
            key="paste_text",
            height=220,
            placeholder="Doctor, I feel terribly anxious and depressed every morning, worse when alone. Thoughts race with fear. I have no fever and no nausea...",
            label_visibility="collapsed",
        )

        current_val = narrative_text.strip()
        word_count = len(current_val.split()) if current_val else 0

        st.html(f"""
            <div class="paste-meta-row">
                <span class="paste-word-count">Word count: <strong>{word_count}</strong> words</span>
                <span class="paste-privacy-line">
                    {get_icon('lock', size=13)} Stored on this device; nothing leaves this machine.
                </span>
            </div>
            """)

        submit_extract = st.form_submit_button(
            "Extract & review",
            type="primary",
            width="stretch",
            shortcut="Ctrl+Enter",
        )

    # Collapsible clinical documentation tips
    with st.expander("Clinical documentation tips (what to include)", expanded=False):
        st.markdown(
            "- **Mental/Emotional:** Mood changes, fears, anxiety, cognitive pace, irritability.\n"
            "- **Location & Sensation:** Exact body parts, depth, character of pain (throbbing, burning, stitching).\n"
            "- **Modalities:** Triggers that aggravate (heat, cold, motion, noise) or ameliorate (rest, warmth, open air).\n"
            "- **Time Pattern:** Specific clock hours, morning upon waking, afternoon, or night aggravation.\n"
            "- **Concomitants:** Associated reactions (perspiration, chills, vertigo, digestive reflex)."
        )

    if submit_extract:
        clean_text = narrative_text.strip()
        if len(clean_text) < 20:
            st.warning(
                "Add a little more detail: where it is, what it feels like, and what changes it."
            )
        else:
            profile = None
            is_cold = not st.session_state.get("_models_warmed", False)
            with st.status(
                "Analyzing clinical narrative with local NLP pipeline...", expanded=True
            ) as status_box:
                try:
                    if is_cold:
                        status_box.write("Loading models (first run only)...")
                    section_id = current_case.section_id
                    profile = pipeline.extract_profile(
                        clean_text, section_id=section_id
                    )
                    st.session_state["_models_warmed"] = True

                    raw_spans = getattr(profile, "raw_entities", []) or []
                    active_engine = st.session_state.get(
                        "inference_engine", ENGINE_OPTIONS[0]
                    )
                    status_box.write(
                        f"Encoded clinical text with {active_engine} · Extracted {len(raw_spans)} symptom entities"
                    )
                    if getattr(profile, "negated", None):
                        status_box.write(
                            f"Filtered {len(profile.negated)} negated findings"
                        )
                    found_count = sum(
                        1 for k in CANONICAL_DIMENSIONS if getattr(profile, k, [])
                    )
                    status_box.write(
                        f"Arbitrated totality dimensions · {found_count} of 7 dimensions mapped"
                    )
                    status_box.update(
                        label=f"Extraction complete! Found {found_count} of 7 dimensions.",
                        state="complete",
                        expanded=False,
                    )
                except Exception as err:
                    status_box.update(
                        label="Extraction error", state="error", expanded=True
                    )
                    st.error(
                        f"Unable to complete extraction: {esc(str(err))}. "
                        "Your text has been preserved above. Please review and try again."
                    )

            if profile is not None:
                has_extracted = any(
                    bool(getattr(profile, k, [])) for k in CANONICAL_DIMENSIONS
                )

                if not has_extracted:
                    st.info(
                        "No symptoms found. Try mentioning where it is, what it feels like, "
                        "and what makes it better or worse."
                    )
                else:
                    raw_spans = getattr(profile, "raw_entities", []) or []
                    new_text_items = build_text_extracted_items(
                        clean_text, profile, raw_spans=raw_spans, origin="text"
                    )

                    # Screen safety red flags
                    red_flags = screen_red_flags(clean_text)

                    # Update case using replace_text_extracted_items (keeps manual/chat intact)
                    current_case.transcript = clean_text
                    current_case.replace_text_extracted_items(
                        new_text_items=new_text_items,
                        source="paste",
                        negated=profile.negated,
                        red_flags=[rf.to_dict() for rf in red_flags],
                        extraction_mode=getattr(profile, "extraction_mode", None),
                    )

                    # Set chief complaint if not already specified
                    if not current_case.chief_complaint:
                        current_case.chief_complaint = derive_chief_complaint(
                            clean_text, profile.chief_complaint
                        )

                    save_case(current_case)
                    saved_time = datetime.datetime.now().strftime("%H:%M")
                    st.caption(f"Saved {saved_time}")
                    st.session_state.paste_preview = True
                    safe_rerun_fragment()

    # If extraction preview is active, render below
    if st.session_state.get("paste_preview", False):
        st.markdown("---")
        # Display red flags notice if present (non-blocking)
        meta = getattr(current_case, "extraction_meta", {}) or {}
        rf_list = meta.get("red_flags", [])
        if rf_list:
            categories_str = ", ".join(
                set(rf.get("category", "") for rf in rf_list if rf.get("category"))
            )
            st.warning(
                f"Safety notice: this narrative mentions **{categories_str}**. "
                "Kent-AI is not an emergency or diagnostic tool; consider whether urgent clinical evaluation is needed. "
                "You can continue with the case."
            )
        render_extraction_preview(current_case, dm)
