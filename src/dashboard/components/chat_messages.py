"""Chat message rendering with calm editorial bubbles, neutral origin tags, and undo controls."""

from __future__ import annotations

from datetime import datetime
import re
from typing import TYPE_CHECKING, Any
import streamlit as st

from src.dashboard.utils import esc, safe_rerun_fragment
from src.data.case_store import save_case

if TYPE_CHECKING:
    from src.chatbot.dialogue_manager import DialogueManager
    from src.models.case import ClinicalCase


def _format_highlighted_html(text: str, span_query: str) -> str:
    """Escape text and wrap matched span occurrences in `<mark class='span-highlight'>`."""
    if not span_query:
        return esc(text).replace("\n", "<br>")
    pattern = re.compile(re.escape(span_query), re.IGNORECASE)
    parts: list[str] = []
    last = 0
    for match in pattern.finditer(text):
        if match.start() > last:
            parts.append(esc(text[last : match.start()]))
        parts.append(f'<mark class="span-highlight">{esc(match.group(0))}</mark>')
        last = match.end()
    if last < len(text):
        parts.append(esc(text[last:]))
    return "".join(parts).replace("\n", "<br>")


def _resolve_active_span_query() -> str:
    """Read active source-span highlight query set by the Case Snapshot panel, if any."""
    span_info: Any = st.session_state.get("highlight_span")
    if isinstance(span_info, dict):
        return str(span_info.get("text") or "").strip()
    if isinstance(span_info, str):
        return span_info.strip()
    return ""


def render_chat_messages(
    dm: DialogueManager,
    active_case: ClinicalCase | None,
    assistant_avatar: str,
    user_avatar: str,
) -> None:
    """Render conversation history with subtle tonal distinction, origin tags, and turn controls."""
    is_practitioner = getattr(dm, "intake_mode", "patient") == "practitioner"
    total_turns = len(dm.history)
    active_span = _resolve_active_span_query()

    latest_assistant_text = ""

    for idx, msg in enumerate(dm.history):
        role = msg.get("role", "user")
        c_text = msg.get("content", "").strip()
        clean_text = dm.clean_message_text(c_text) if role == "assistant" else c_text
        time_hint = msg.get("time") or datetime.now().strftime("%H:%M")

        if role == "assistant":
            latest_assistant_text = clean_text
            origin = msg.get("origin", "llm")
            origin_label = "scripted" if origin == "scripted" else "LLM"
            origin_tag = f'<span class="chat-origin-tag">{origin_label}</span>'

            with st.chat_message("assistant", avatar=assistant_avatar):
                st.html(
                    f"<div class='chat-msg-header'>"
                    f"<span class='chat-author-assistant'>Kent-AI {origin_tag}</span>"
                    f"<span class='chat-time-hint' title='Received at {esc(time_hint)}'>{esc(time_hint)}</span>"
                    f"</div>"
                )
                st.markdown(clean_text)

                # Under the latest assistant message: goal description and turn actions
                if idx == total_turns - 1:
                    current_goal = dm.state_machine.get_current_goal_description()
                    with st.expander("Why am I asking this?", expanded=False):
                        st.html(f"<div class='chat-goal-body'>{esc(current_goal)}</div>")

                    if total_turns >= 2:
                        c_undo, c_regen = st.columns([1, 1], vertical_alignment="center")
                        with c_undo:
                            if st.button(
                                "Undo last answer",
                                key="btn_undo_last_answer",
                                help="Revert the last response and captured symptoms",
                                width="stretch",
                            ):
                                dm.undo_last_turn()
                                if active_case:
                                    dm.sync_to_case(active_case)
                                    save_case(active_case)
                                st.toast("Reverted last turn.")
                                try:
                                    st.rerun(scope="app")
                                except TypeError:
                                    safe_rerun_fragment()
                        with c_regen:
                            if st.button(
                                "Regenerate",
                                key="btn_regen_last_answer",
                                help="Regenerate question",
                                width="stretch",
                            ):
                                dm.history.pop()
                                st.toast("Regenerating question...")
                                safe_rerun_fragment()

        else:
            speaker_label = "Practitioner" if is_practitioner else "You"
            with st.chat_message("user", avatar=user_avatar):
                st.html(
                    f"<div class='chat-msg-header'>"
                    f"<span class='chat-author-user'>{esc(speaker_label)}</span>"
                    f"<span class='chat-time-hint' title='Sent at {esc(time_hint)}'>{esc(time_hint)}</span>"
                    f"</div>"
                )
                if active_span and active_span.lower() in clean_text.lower():
                    st.html(
                        f"<div class='chat-msg-highlighted'>{_format_highlighted_html(clean_text, active_span)}</div>"
                    )
                else:
                    st.markdown(clean_text)

                # Render captured symptom chips with undo buttons
                captured = msg.get("captured", {})
                turn_id = msg.get("turn_id", f"turn_{idx}")
                if isinstance(captured, dict) and any(captured.values()):
                    st.html("<div class='kent-spacer-sm'></div>")
                    for dim_key, items in captured.items():
                        dim_title = dim_key.replace("_", " ").title()
                        for it_idx, item in enumerate(items):
                            c_chip, c_del = st.columns([3.8, 1.4], vertical_alignment="center")
                            with c_chip:
                                st.html(
                                    f"<span class='chat-captured-chip'>"
                                    f"<strong>{esc(dim_title)}:</strong> {esc(item)}</span>"
                                )
                            with c_del:
                                remove_key = f"btn_undo_cap_{turn_id}_{dim_key}_{it_idx}"
                                if st.button(
                                    "Remove",
                                    key=remove_key,
                                    help=f"Remove {item} from {dim_title}",
                                ):
                                    dm.undo_capture(turn_id, dim_key, item)
                                    if active_case:
                                        dm.sync_to_case(active_case)
                                        save_case(active_case)
                                    st.toast(f"Removed '{item}'.")
                                    try:
                                        st.rerun(scope="app")
                                    except TypeError:
                                        safe_rerun_fragment()

    # Screen reader live region
    if latest_assistant_text:
        st.html(f'<div role="status" aria-live="polite" class="sr-only">{esc(latest_assistant_text)}</div>')
