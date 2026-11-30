"""Chatbot message cleaning, tag stripping, and state fallback helpers."""

from __future__ import annotations

import json
import logging
import re
from typing import Dict, List, Tuple

from src.chatbot.state_machine import IntakeState

logger = logging.getLogger("message_parser")


def clean_message_text(text: str) -> str:
    """Strip all metadata markers, leaked JSON, code fences, and dangling brackets from bot text."""
    if not text:
        return ""

    # Strip leading conversational metadata / preambles (e.g. "Here is my response:", "Response:", "Kent-AI:")
    cleaned = text.strip()
    preamble_pattern = re.compile(
        r"^(?:(?:here\s+(?:is|are)\s+(?:my|the|a|kent-ai's)?\s*response\s*:?)|(?:response\s*:)|(?:kent-ai\s*:)|(?:assistant\s*:))\s*",
        flags=re.IGNORECASE,
    )
    while True:
        subbed = preamble_pattern.sub("", cleaned).strip()
        if subbed == cleaned:
            break
        cleaned = subbed
    text = cleaned

    # 1. Remove SLOT_UPDATE and QUICK_REPLIES blocks anywhere in the text (bracketed and unbracketed)
    text = re.sub(
        r"\[?\s*SLOT_UPDATE\s*:\s*\{[^{}]*\}\s*\]?",
        "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(
        r"\[?\s*QUICK_REPLIES\s*:\s*\[.*?\]\s*\]?",
        "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(
        r"(?:\[\s*)?QUICK_REPLIES\s*:.*$",
        "",
        text,
        flags=re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )
    text = re.sub(
        r"(?:\[\s*)?SLOT_UPDATE\s*:.*$",
        "",
        text,
        flags=re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )

    # 2. Remove any trailing JSON array or object
    text = re.sub(
        r"\[\s*\"[^\"]+\"\s*(?:,\s*\"[^\"]+\"\s*)*\]\s*$",
        "",
        text.strip(),
        flags=re.DOTALL,
    )
    text = re.sub(r"\{[^{}]*\}\s*$", "", text.strip(), flags=re.DOTALL)

    # 3. Remove markdown fences like ```json ... ``` or hanging ```
    text = re.sub(r"```(?:json)?\s*$", "", text.strip(), flags=re.IGNORECASE)

    # 4. Remove labels if they appear on their own lines or at the end
    text = re.sub(r"(?:QUICK_REPLIES|SLOT_UPDATE)\s*:\s*$", "", text.strip(), flags=re.IGNORECASE)

    # 5. Split into lines and filter out any lines that are just lone punctuation/brackets
    cleaned_lines = []
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped in (
            "[",
            "]",
            "{",
            "}",
            "(",
            ")",
            "```",
            "```json",
            "QUICK_REPLIES:",
            "SLOT_UPDATE:",
        ):
            continue
        if re.match(r"^\[\s*(?:QUICK_REPLIES|SLOT_UPDATE)?:?\]?$", stripped, re.IGNORECASE):
            continue
        cleaned_lines.append(line)

    text = "\n".join(cleaned_lines).strip()

    # 6. Strip any trailing dangling punctuation or unclosed opening brackets
    while text and text[-1] in "[\n\r\t `:,-({":
        text = text[:-1].rstrip()

    return text.strip()


def parse_and_strip_quick_replies(text: str, intake_mode: str = "patient") -> Tuple[str, List[str]]:
    """Extract QUICK_REPLIES from LLaMA output (bracketed JSON or unbracketed list) and return clean text + options."""
    if not text:
        return "", []

    is_practitioner = (intake_mode or "").lower() == "practitioner"
    quick_options: List[str] = []
    clean_part = text

    match = re.search(r"(?:\[\s*)?QUICK_REPLIES\s*:\s*(.+)$", text, re.IGNORECASE | re.DOTALL)
    if match:
        clean_part = text[: match.start()].strip()
        raw_replies = match.group(1).strip()
        raw_replies = re.sub(r"\]\s*$", "", raw_replies).strip()

        try:
            parsed = json.loads(raw_replies)
            if isinstance(parsed, list):
                quick_options = [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            clean_raw = raw_replies.strip("[]")
            if "\n" in clean_raw:
                lines = clean_raw.split("\n")
                for line in lines:
                    clean_line = re.sub(r"^[\s\-\*\d\.\•]+", "", line).strip(" \"'")
                    if clean_line:
                        quick_options.append(clean_line)
            else:
                parts = clean_raw.split(",")
                for p in parts:
                    p_clean = re.sub(r"^[\s\-\*\d\.\•]+", "", p).strip(" \"'")
                    if p_clean:
                        quick_options.append(p_clean)

        quick_options = [opt.capitalize() if opt.islower() else opt for opt in quick_options if opt]

    # Strict validation: Quick replies must be valid statements/observations, never doctor questions
    valid_replies: List[str] = []
    question_openers = (
        "how ",
        "what ",
        "why ",
        "when ",
        "where ",
        "can you ",
        "could you ",
        "is there ",
        "are there ",
        "do you ",
        "tell me ",
        "describe ",
        "would you ",
        "which ",
        "have you ",
        "should you ",
        "can we ",
        "could we ",
    )
    forbidden_practitioner_openers = (
        "makes me ",
        "i feel ",
        "i am ",
        "feel helpless",
        "affecting my",
    )
    for opt in quick_options:
        s_opt = opt.strip()
        if not s_opt:
            continue
        if s_opt.endswith("?"):
            continue
        if s_opt.lower().startswith(question_openers):
            continue
        if is_practitioner and any(f in s_opt.lower() for f in forbidden_practitioner_openers):
            continue
        if len(s_opt.split()) > 8:
            continue
        valid_replies.append(s_opt)

    if len(valid_replies) < 2:
        valid_replies = []

    clean_text = clean_message_text(clean_part)
    return clean_text, valid_replies[:4]


def parse_and_strip_slot_update(text: str) -> Tuple[str, Dict[str, List[str]]]:
    """Extract SLOT_UPDATE JSON from LLaMA chatbot reply."""
    if not text:
        return text, {}

    pattern = r"(?:\[\s*)?SLOT_UPDATE:\s*(\{[^{}]+\})(?:\s*\])?"
    match = re.search(pattern, text, re.DOTALL | re.IGNORECASE)
    found: Dict[str, List[str]] = {}

    if match:
        raw_json = match.group(1)
        text_without_slot = text[: match.start()] + text[match.end() :]
        try:
            parsed = json.loads(raw_json)
            valid_keys = {
                "location",
                "sensation",
                "modality_agg",
                "modality_amel",
                "concomitant",
                "temporal",
                "mental",
            }
            for key, vals in parsed.items():
                if key in valid_keys and isinstance(vals, list):
                    clean_vals = [str(v).strip().lower() for v in vals if str(v).strip()]
                    if clean_vals:
                        found[key] = clean_vals
        except Exception as err:
            logger.debug("Failed to parse SLOT_UPDATE JSON payload: %s", err)
        return text_without_slot.strip(), found

    return text, found


def get_state_fallback(state: IntakeState) -> List[str]:
    """Adaptive state-based fallback options for instant replies."""
    state_fallback = {
        IntakeState.GREETING: [
            "Severe recurring headache",
            "Stomach pain and burning",
            "Severe anxiety and fatigue",
            "Joint pain and stiffness",
        ],
        IntakeState.CHIEF_COMPLAINT: [
            "Severe throbbing headache",
            "Stomach pain & acid reflux",
            "Aching joints & stiffness",
            "Anxiety & trouble sleeping",
        ],
        IntakeState.LOCATION: [
            "Forehead and temples",
            "Stomach & abdomen",
            "Chest and throat",
            "Lower back & joints",
        ],
        IntakeState.SENSATION: [
            "Throbbing and pulsating",
            "Sharp stabbing pain",
            "Dull heavy ache",
            "Burning sensation",
        ],
        IntakeState.MODALITY: [
            "Worse in heat and sun",
            "Worse from motion",
            "Better with cold compress",
            "Better in quiet dark",
        ],
        IntakeState.CONCOMITANT: [
            "Nausea and dizziness",
            "Chills and perspiration",
            "Extreme fatigue",
            "No other symptoms",
        ],
        IntakeState.TEMPORAL: [
            "Worse in morning on waking",
            "Worse after midnight (2-3 AM)",
            "Worse in afternoon / evening",
            "No specific time pattern",
        ],
        IntakeState.MENTAL: [
            "Restless and anxious",
            "Irritable and frustrated",
            "Down and tearful",
            "Calm and peaceful",
        ],
        IntakeState.REVIEW: [
            "Yes, that covers all my symptoms!",
            "I want to add another symptom",
            "Please proceed to repertorization",
            "Ready to view my remedies",
        ],
        IntakeState.CLARIFICATION: [
            "I want to add another symptom",
            "Change a detail I mentioned earlier",
            "Ready to proceed to review",
        ],
        IntakeState.DONE: [
            "Everything looks accurate",
            "I'd like to check my answers",
            "No other symptoms",
        ],
    }
    return state_fallback.get(
        state,
        [
            "Yes, exactly like that",
            "Not quite, let me explain",
            "Please analyze my remedies now",
        ],
    )
