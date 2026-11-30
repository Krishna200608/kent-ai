"""Turn history, opener generation, and undo operations for Kent-AI dialogue intake."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from src.chatbot.prompts import (
    CHATBOT_PRACTITIONER_TURN_PROMPT,
    CHATBOT_TURN_PROMPT,
)
from src.chatbot.fallbacks import PATIENT_GREETING, PRACTITIONER_GREETING
from src.chatbot.state_machine import ConversationStateMachine, IntakeState
from src.models.case import ClinicalCase


def seed_opener_for_case(
    case: ClinicalCase,
    intake_mode: str,
    mock_response_fn: Callable[[], str],
) -> Tuple[str, str]:
    """Generate a deterministic opener for a resumed case based on existing captured dimensions."""
    captured_parts = []
    for dim_key in ["location", "sensation", "modality_agg", "modality_amel", "concomitant", "temporal", "mental"]:
        vals = case.get_dimension_values(dim_key)
        if vals:
            label = dim_key.replace("_", " ").title()
            captured_parts.append(f"{label} - {', '.join(vals)}")

    if captured_parts:
        summary_str = "; ".join(captured_parts)
        gap_prompt = mock_response_fn()
        if intake_mode == "practitioner":
            opener = f"Welcome back. Recorded totality: {summary_str}. Next: {gap_prompt}"
        else:
            opener = f"Welcome back. So far I have: {summary_str}. Next, {gap_prompt}"
    else:
        opener = PRACTITIONER_GREETING if intake_mode == "practitioner" else PATIENT_GREETING

    return opener, "scripted"


def build_turn_prompt(
    state_machine: ConversationStateMachine,
    extracted_slots: Dict[str, List[str]],
    history: List[Dict[str, Any]],
    user_utterance: str,
    intake_mode: str,
) -> str:
    """Build the structured LLaMA 3 prompt for the current dialogue turn."""
    current_goal = state_machine.get_current_goal_description()
    slots_lines = []
    for k, v in extracted_slots.items():
        if v:
            slots_lines.append(f"  {k}: {', '.join(v)}")
    slots_summary = "\n".join(slots_lines) if slots_lines else "  None yet"

    is_practitioner = intake_mode == "practitioner"
    hist_lines = []
    for turn in history[-4:]:
        if turn.get("role") == "assistant":
            role_label = "Kent-AI"
        else:
            role_label = "Practitioner" if is_practitioner else "Patient"
        hist_lines.append(f"{role_label}: {turn.get('content', '')}")
    hist_text = "\n".join(hist_lines)

    template = CHATBOT_PRACTITIONER_TURN_PROMPT if is_practitioner else CHATBOT_TURN_PROMPT
    return template.format(
        current_goal=current_goal,
        slots_summary=slots_summary,
        history=hist_text,
        user_utterance=user_utterance,
    )


def apply_undo_capture(
    history: List[Dict[str, Any]],
    extracted_slots: Dict[str, List[str]],
    filled_slots: Set[str],
    case: Optional[ClinicalCase],
    turn_id: str,
    dim_key: str,
    item: str,
) -> None:
    """Remove a specific extracted symptom token from turn history, slot registry, and case."""
    for turn in history:
        if turn.get("turn_id") == turn_id and "captured" in turn:
            cap = turn["captured"]
            if dim_key in cap and item in cap[dim_key]:
                cap[dim_key] = [x for x in cap[dim_key] if x != item]

    if dim_key in extracted_slots and item in extracted_slots[dim_key]:
        extracted_slots[dim_key] = [x for x in extracted_slots[dim_key] if x != item]
        if not extracted_slots[dim_key]:
            filled_slots.discard(dim_key)

    if case is not None:
        curr_vals = case.get_dimension_values(dim_key)
        if item in curr_vals:
            case.set_dimension_values(dim_key, [x for x in curr_vals if x != item])
        if isinstance(case.extraction_meta, dict) and "items" in case.extraction_meta:
            if dim_key in case.extraction_meta["items"]:
                case.extraction_meta["items"][dim_key] = [
                    x for x in case.extraction_meta["items"][dim_key] if x.get("text") != item
                ]


def apply_undo_last_turn(
    history: List[Dict[str, Any]],
    extracted_slots: Dict[str, List[str]],
    filled_slots: Set[str],
    case: Optional[ClinicalCase],
) -> None:
    """Pop the last assistant + user turn pair and revert all tokens captured in that turn."""
    if len(history) < 2:
        return

    popped_turns = []
    while history and len(popped_turns) < 2:
        popped_turns.append(history.pop())

    for turn in popped_turns:
        if turn.get("role") == "user" and "captured" in turn:
            for dim_key, items in turn["captured"].items():
                for item in items:
                    if dim_key in extracted_slots and item in extracted_slots[dim_key]:
                        extracted_slots[dim_key] = [x for x in extracted_slots[dim_key] if x != item]
                        if not extracted_slots[dim_key]:
                            filled_slots.discard(dim_key)
                    if case is not None:
                        curr_vals = case.get_dimension_values(dim_key)
                        if item in curr_vals:
                            case.set_dimension_values(dim_key, [x for x in curr_vals if x != item])
                        if isinstance(case.extraction_meta, dict) and "items" in case.extraction_meta:
                            if dim_key in case.extraction_meta["items"]:
                                case.extraction_meta["items"][dim_key] = [
                                    x for x in case.extraction_meta["items"][dim_key] if x.get("text") != item
                                ]


def record_skip_turn(
    state_machine: ConversationStateMachine,
    history: List[Dict[str, Any]],
    turn_id: str,
) -> None:
    """Record a skipped intake question and advance to the next slot."""
    state_machine.turn_count += 1
    state_machine.skip_current_slot()
    history.append(
        {
            "role": "user",
            "content": "Skip",
            "turn_id": turn_id,
            "captured": {},
        }
    )


def record_denial_turn(
    state_machine: ConversationStateMachine,
    history: List[Dict[str, Any]],
    case: Optional[ClinicalCase],
    turn_id: str,
) -> None:
    """Record a 'None of these' patient denial for the active intake state."""
    state_machine.turn_count += 1
    curr_state = state_machine.current_state
    dim_map = {
        IntakeState.LOCATION: "location",
        IntakeState.SENSATION: "sensation",
        IntakeState.MODALITY: "modality_agg",
        IntakeState.CONCOMITANT: "concomitant",
        IntakeState.TEMPORAL: "temporal",
        IntakeState.MENTAL: "mental",
    }
    dim_key = dim_map.get(curr_state)
    if dim_key:
        state_machine.denied_slots.add(dim_key)
        if case is not None and isinstance(case.extraction_meta, dict):
            negated = case.extraction_meta.setdefault("negated", [])
            if dim_key not in negated:
                negated.append(dim_key)

    state_machine.skip_current_slot()
    history.append(
        {
            "role": "user",
            "content": "None of these",
            "turn_id": turn_id,
            "captured": {},
        }
    )


def record_captured_turn(
    user_utterance: str,
    new_slots: Dict[str, List[str]],
    extracted_slots: Dict[str, List[str]],
    history: List[Dict[str, Any]],
    case: Optional[ClinicalCase],
    turn_id: str,
) -> Dict[str, List[str]]:
    """Merge newly extracted slots into extracted_slots, history, and case provenance metadata."""
    captured_diff: Dict[str, List[str]] = {}
    for k, v in new_slots.items():
        new_items = []
        for item in v:
            if item not in extracted_slots.setdefault(k, []):
                extracted_slots[k].append(item)
                new_items.append(item)
        if new_items:
            captured_diff[k] = new_items

    history.append(
        {
            "role": "user",
            "content": user_utterance,
            "turn_id": turn_id,
            "captured": captured_diff,
        }
    )

    if case is not None and captured_diff and isinstance(case.extraction_meta, dict):
        meta_items = case.extraction_meta.setdefault("items", {})
        for dim_k, items_list in captured_diff.items():
            dim_meta = meta_items.setdefault(dim_k, [])
            for it in items_list:
                dim_meta.append(
                    {
                        "text": it,
                        "confidence": 1.0,
                        "start": None,
                        "end": None,
                        "origin": "chat",
                    }
                )
    return captured_diff


def format_full_transcript(history: List[Dict[str, Any]]) -> str:
    """Format conversation history as a human-readable clinical transcript."""
    lines = []
    for turn in history:
        role = "Kent-AI" if turn.get("role") == "assistant" else "Patient"
        lines.append(f"{role}: {turn.get('content', '')}")
    return "\n".join(lines)


def sync_case_state(
    target_case: Optional[ClinicalCase],
    extracted_slots: Dict[str, List[str]],
    history: List[Dict[str, Any]],
    intake_mode: str,
) -> ClinicalCase:
    """Synchronize dialogue slots and history into a typed ClinicalCase instance."""
    c = target_case or ClinicalCase()
    for k in c.dimensions:
        if k in extracted_slots:
            c.set_dimension_values(k, extracted_slots[k])
    c.dialogue_history = list(history)
    if not c.chief_complaint and history:
        for turn in history:
            if turn.get("role") == "user":
                c.chief_complaint = str(turn.get("content", ""))[:120]
                break
    has_user_turns = any(turn.get("role") == "user" for turn in history)
    c.transcript = format_full_transcript(history) if has_user_turns else ""
    if not hasattr(c, "extraction_meta") or not isinstance(c.extraction_meta, dict):
        c.extraction_meta = {}
    c.extraction_meta["intake_mode"] = intake_mode
    if hasattr(c, "sync_summary_metadata"):
        c.sync_summary_metadata()
    return c


def load_case_state(
    source_case: ClinicalCase,
    extracted_slots: Dict[str, List[str]],
    filled_slots: Set[str],
) -> List[Dict[str, Any]]:
    """Populate extracted_slots and filled_slots from a ClinicalCase and return dialogue history."""
    for k, vals in source_case.dimensions.items():
        if k in extracted_slots:
            extracted_slots[k] = list(vals)
            if vals:
                filled_slots.add(k)
    return list(source_case.dialogue_history) if source_case.dialogue_history else []


def record_safety_flags(
    flags: List[Any],
    history: List[Dict[str, Any]],
    case: Optional[ClinicalCase],
    safety_response_text: str,
) -> None:
    """Append safety response message and persist detected red flags onto case metadata."""
    history.append(
        {
            "role": "assistant",
            "content": safety_response_text,
            "origin": "safety",
        }
    )
    if case is not None and isinstance(case.extraction_meta, dict):
        rf_list = case.extraction_meta.setdefault("red_flags", [])
        for fl in flags:
            rf_list.append({"category": fl.category, "snippet": fl.snippet})


def merge_bot_slots(
    bot_extracted: Dict[str, List[str]],
    extracted_slots: Dict[str, List[str]],
    state_machine: ConversationStateMachine,
) -> None:
    """Merge SLOT_UPDATE items emitted by the assistant into slots and state machine."""
    for k, v in bot_extracted.items():
        for item in v:
            if item not in extracted_slots.setdefault(k, []):
                extracted_slots[k].append(item)
    state_machine.update_slots(bot_extracted)
