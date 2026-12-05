"""Settings & Configuration View (Phase 7 & UI Overhaul).

Provides:
- Local LLM inference engine configuration and live connection test.
- Consultation preferences: default repertory scope, UI density, autosave toggle, and dialogue suggestions.
- Data management: export all consultations (JSON backup), import consultations, and safe bulk purge with typed confirmation.
- About and system version telemetry.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
import streamlit as st

logger = logging.getLogger(__name__)

from src.dashboard.components.busy import busy_slot
from src.dashboard.constants import (
    APP_VERSION,
    GIT_SHA,
    MODEL_DISPLAY_NAME,
    SCOPE_ALL_COUNT,
    SCOPE_MIND,
    SCOPE_MIND_COUNT,
)
from src.dashboard.components.ollama_status import check_ollama_online, get_ollama_latency
from src.data.case_store import (
    delete_case,
    get_case,
    list_cases,
    save_case,
    set_app_setting,
)
from src.models.case import ClinicalCase


def render_settings_view(is_tab_open: bool = True) -> None:
    """Render Tab 6: Appearance, Consultation Preferences, Data Management, and Developer Controls."""
    st.html("""
        <h2 class="kent-page-title">Settings</h2>
        <div class="kent-subtitle">Manage appearance, consultation defaults, local backups, and developer options.</div>
        <div class="kent-spacer-md"></div>
        """)

    c_left, c_right = st.columns(2)

    # 1. Appearance & Consultation Preferences
    with c_left:
        with st.container(border=True):
            st.html('<div class="kent-card-title">Appearance &amp; Preferences</div><div class="kent-spacer-sm"></div>')

            curr_theme = str(st.session_state.get("ui_theme", "light")).capitalize()
            sel_theme = st.segmented_control(
                "Theme:",
                options=["Light", "Dark"],
                default="Dark" if curr_theme == "Dark" else "Light",
                key="settings_theme_control",
                help="Light paper default (warm off-white) or accessible slate Dark mode",
            )
            if sel_theme and sel_theme.lower() != st.session_state.get("ui_theme", "light"):
                st.session_state["ui_theme"] = sel_theme.lower()
                set_app_setting("ui_theme", sel_theme.lower())
                st.rerun()

            st.session_state["scope"] = SCOPE_MIND
            cur_c = st.session_state.get("current_case")
            if cur_c is not None and getattr(cur_c, "scope_chapter", None) != "MIND":
                cur_c.scope_chapter = "MIND"

            st.markdown(f"**Repertory Scope:** MIND Focus ({SCOPE_MIND_COUNT:,} rubrics)")
            st.caption(f"All 37 chapters ({SCOPE_ALL_COUNT:,} rubrics) — coming soon.")

            curr_density = st.session_state.get("ui_density", "Comfortable")
            new_density = st.segmented_control(
                "Display Density:",
                options=["Comfortable", "Compact"],
                default=curr_density,
                key="settings_density_control",
                help="Adjust table row height and padding",
            )
            if new_density and new_density != curr_density:
                st.session_state["ui_density"] = new_density

            autosave = st.toggle(
                "Autosave consultation drafts",
                value=st.session_state.get("autosave_enabled", True),
                key="settings_autosave_toggle",
                help="Automatically persist extracted dimensions and dialogue turns to local SQLite",
            )
            st.session_state["autosave_enabled"] = autosave

            show_suggestions = st.toggle(
                "Show suggested replies in clinical dialogue",
                value=st.session_state.get("show_suggested_replies", True),
                key="settings_suggestions_toggle",
                help="Display step-aware quick reply chips in Patient speaking mode",
            )
            st.session_state["show_suggested_replies"] = show_suggestions

            st.divider()
            ack_status = st.session_state.get("has_acknowledged_disclaimer", False)
            c_ack_label, c_ack_btn = st.columns(2)
            with c_ack_label:
                st.caption("Clinical Notice: **Acknowledged**" if ack_status else "Clinical Notice: **Pending**")
            with c_ack_btn:
                if ack_status and st.button("Reset Notice", key="btn_reset_disclaimer", width="stretch"):
                    st.session_state["has_acknowledged_disclaimer"] = False
                    st.session_state["disclaimer_dialog_shown"] = False
                    set_app_setting("has_acknowledged_disclaimer", False)
                    st.toast("Notice reset - will show on reload.")
                    st.rerun()

        # 2. Developer & Diagnostics Expander (?dev=1 opens expanded)
        dev_open = bool(st.session_state.get("show_dev_details", False))
        with st.expander("Developer", expanded=dev_open):
            dev_toggle = st.toggle(
                "Show developer IDs and diagnostic badges",
                value=dev_open,
                key="settings_dev_toggle",
                help="Or pass ?dev=1 in URL to inspect rubric IDs and raw telemetry",
            )
            if dev_toggle != dev_open:
                st.session_state["show_dev_details"] = dev_toggle
                st.rerun()

            dm = st.session_state.get("dialogue_manager")
            active_case = st.session_state.get("current_case")
            if dm is not None:
                curr_mode = getattr(dm, "intake_mode", "patient").capitalize()
                selected_style = st.segmented_control(
                    "Speaking as:",
                    options=["Patient", "Practitioner"],
                    default="Practitioner" if curr_mode == "Practitioner" else "Patient",
                    key="intake_style_control",
                    help="Switch dialogue persona between Patient self-intake and Practitioner clinical shorthand",
                )
                if selected_style and selected_style.lower() != getattr(dm, "intake_mode", "patient"):
                    dm.set_intake_mode(selected_style.lower())
                    if active_case:
                        dm.sync_to_case(active_case)
                        save_case(active_case)
                    st.toast(f"Switched dialogue style to {selected_style}.")
                    st.rerun()

            from src.dashboard.session import ENGINE_OPTIONS

            current_engine = st.session_state.get("inference_engine", ENGINE_OPTIONS[0])
            engine_idx = ENGINE_OPTIONS.index(current_engine) if current_engine in ENGINE_OPTIONS else 0
            selected_engine = st.selectbox(
                "Symptom Extraction Engine:",
                ENGINE_OPTIONS,
                index=engine_idx,
                key="settings_inference_engine",
                help="Select single encoder, healthy 3-encoder ensemble, or hybrid arbitration",
            )
            if selected_engine != current_engine:
                st.session_state["inference_engine"] = selected_engine
                set_app_setting("inference_engine", selected_engine)

            st.text_input(
                "Ollama Endpoint:",
                value=st.session_state.get("ollama_endpoint", "http://127.0.0.1:11434"),
                key="settings_ollama_endpoint",
                disabled=True,
            )
            st.text_input(
                "Configured LLM Model:",
                value=MODEL_DISPLAY_NAME,
                key="settings_model_name",
                disabled=True,
            )
            if is_tab_open:
                is_online, latency_ms = get_ollama_latency()
                st.caption(
                    f"Ollama status: **Online** ({latency_ms:.0f}ms)"
                    if is_online
                    else "Ollama status: **Offline Fallback** (run `ollama serve`)"
                )
            slot_test = st.empty()
            if slot_test.button("Test Connection", key="btn_test_ollama_settings", width="stretch"):
                with busy_slot(slot_test, "Testing...", key="btn_test_ollama_settings", type="secondary"):
                    check_ollama_online.clear()
                    get_ollama_latency.clear()
                    test_ok, test_lat = get_ollama_latency()
                    st.toast(f"Ollama Online - {test_lat:.0f}ms" if test_ok else "Ollama Offline")
                    st.rerun()

    # 3. Data Management & Backups
    with c_right:
        if not is_tab_open:
            return
        with st.container(border=True):
            st.html(
                '<div class="kent-card-title">Data Management &amp; Backups</div><div class="kent-spacer-sm"></div>'
            )
            all_cases_meta = list_cases(limit=1000)
            total_cases = len(all_cases_meta)
            act_cnt = sum(1 for c in all_cases_meta if c.get("status") not in ("ARCHIVED", "DRAFT_EMPTY"))
            arc_cnt = sum(1 for c in all_cases_meta if c.get("status") == "ARCHIVED")
            drf_cnt = sum(
                1
                for c in all_cases_meta
                if c.get("status") == "DRAFT_EMPTY" or (c.get("status") == "DRAFT" and c.get("total_symptoms", 0) == 0)
            )
            st.markdown(
                f"Local consultation storage holds **{total_cases}** cases ({act_cnt} active &middot; {arc_cnt} archived &middot; {drf_cnt} empty drafts)."
            )

            # Export All Cases Backup (On-Demand)
            backup_key = "settings_backup_cache"
            if backup_key not in st.session_state:
                slot_prep = st.empty()
                if slot_prep.button(f"Prepare Backup ({total_cases} Cases)", key="btn_prep_backup", width="stretch"):
                    with busy_slot(slot_prep, "Compiling backup...", key="btn_prep_backup", type="secondary"):
                        with st.spinner("Exporting all consultation records...", show_time=True):
                            all_cases_data = []
                            for meta in all_cases_meta:
                                c_obj = get_case(meta["case_id"])
                                if c_obj:
                                    all_cases_data.append(c_obj.to_dict())
                            st.session_state[backup_key] = json.dumps(
                                {
                                    "exported_at": datetime.now().isoformat(),
                                    "app_version": APP_VERSION,
                                    "case_count": len(all_cases_data),
                                    "cases": all_cases_data,
                                },
                                indent=2,
                            )
                            st.rerun()
            else:
                today_str = datetime.now().strftime("%Y%m%d")
                st.download_button(
                    label=f"Download Backup ({total_cases} Cases)",
                    data=st.session_state[backup_key],
                    file_name=f"kent_ai_backup_{today_str}.json",
                    mime="application/json",
                    width="stretch",
                    key="btn_export_all_cases",
                    help="Download full JSON archive of all saved consultations",
                    on_click="ignore",
                )

            st.markdown("---")
            # Import Consultations
            st.markdown("##### Import Consultations")
            uploaded = st.file_uploader(
                "Upload JSON backup file:",
                type=["json"],
                key="settings_import_uploader",
                help="Restore previously exported consultations",
            )
            if uploaded is not None:
                try:
                    import_data = json.load(uploaded)
                    cases_to_import = import_data.get("cases", [])
                    if isinstance(cases_to_import, list) and cases_to_import:
                        existing_ids = {m["case_id"] for m in all_cases_meta}
                        dup_count = sum(
                            1 for c in cases_to_import if isinstance(c, dict) and c.get("case_id") in existing_ids
                        )
                        st.info(
                            f"Backup file contains **{len(cases_to_import)}** cases ({dup_count} duplicate IDs will be updated)."
                        )

                        slot_imp = st.empty()
                        if slot_imp.button(
                            f"Confirm Import of {len(cases_to_import)} Cases",
                            type="primary",
                            width="stretch",
                            key="btn_confirm_import",
                        ):
                            with busy_slot(slot_imp, "Importing...", key="btn_confirm_import", type="primary"):
                                with st.spinner("Writing cases to SQLite...", show_time=True):
                                    imported_count = 0
                                    for item in cases_to_import:
                                        try:
                                            c_instance = ClinicalCase.from_dict(item)
                                            if not c_instance.is_blank:
                                                save_case(c_instance)
                                                imported_count += 1
                                        except Exception as err:
                                            logger.warning("Skipping malformed imported case record: %s", err)
                                    st.toast(f"Successfully imported {imported_count} cases.")
                                    st.rerun()
                except Exception as err:
                    st.error(f"Failed to parse uploaded backup file: {err}")

            st.markdown("---")
            # Safe Bulk Purge with Typed Confirmation
            st.markdown("##### Danger Zone: Purge Database")
            with st.expander("Delete all consultation records", expanded=False):
                st.warning("This action permanently deletes all patient consultations stored in SQLite.")
                confirm_typed = st.text_input(
                    "Type 'DELETE ALL' to confirm permanent purge:",
                    key="settings_delete_confirm_text",
                    placeholder="DELETE ALL",
                )
                can_delete = confirm_typed.strip() == "DELETE ALL"
                slot_purge = st.empty()
                if slot_purge.button(
                    "Permanently Delete All Cases",
                    type="primary",
                    disabled=not can_delete,
                    width="stretch",
                    key="btn_purge_all_cases",
                    help="Requires exact confirmation phrase",
                ):
                    with busy_slot(slot_purge, "Purging...", key="btn_purge_all_cases", type="primary"):
                        with st.spinner("Purging local records...", show_time=True):
                            for meta in all_cases_meta:
                                delete_case(meta["case_id"])
                            st.toast("All consultation records deleted.")
                            st.rerun()

        # 4. About & System Information
        with st.container(border=True):
            st.html(f"""
                <div class="kent-card-title">About Kent-AI</div>
                <div class="kent-spacer-sm"></div>
                <div class="settings-about-list">
                    <div><strong>Application Version:</strong> <code>v{APP_VERSION}</code></div>
                    <div><strong>Git Commit Short SHA:</strong> <code>{GIT_SHA}</code></div>
                    <div><strong>Data Storage:</strong> Local SQLite (<code>data/cases.sqlite</code>)</div>
                    <div><strong>Repertory Database:</strong> 74,513 rubrics (<code>data/raw/repertory.sqlite</code>)</div>
                    <div><strong>Privacy Guarantee:</strong> 100% On-Device Processing &middot; Zero Network Egress</div>
                </div>
                """)
