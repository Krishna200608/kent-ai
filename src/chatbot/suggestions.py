"""Dynamic quick reply suggestion generation and chatbot text cleaning for Kent-AI."""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

from src.chatbot.message_parser import (
    clean_message_text,
    get_state_fallback,
    parse_and_strip_quick_replies,
    parse_and_strip_slot_update,
)
from src.chatbot.state_machine import IntakeState

logger = logging.getLogger("suggestions")

__all__ = [
    "clean_message_text",
    "parse_and_strip_quick_replies",
    "parse_and_strip_slot_update",
    "get_state_fallback",
    "generate_dynamic_suggestions",
]


def _format_chips(options: List[str], current_state: Optional[IntakeState], is_slot: bool = False) -> List[str]:
    """Format chips: for slot states or slot questions, provide up to 3 contextual chips + 'Skip' + 'None of these'."""
    slot_states = {
        IntakeState.LOCATION,
        IntakeState.SENSATION,
        IntakeState.MODALITY,
        IntakeState.CONCOMITANT,
        IntakeState.TEMPORAL,
        IntakeState.MENTAL,
    }
    if is_slot or (current_state in slot_states):
        filtered = [opt for opt in options if opt.lower() not in ("skip", "none of these", "none")]
        contextual = filtered[:3]
        if "Skip" not in contextual:
            contextual.append("Skip")
        if "None of these" not in contextual:
            contextual.append("None of these")
        return contextual[:5]
    return options[:4]


def generate_dynamic_suggestions(
    bot_message: str,
    extracted_slots: Optional[Dict[str, List[str]]] = None,
    current_state: Optional[IntakeState] = None,
    intake_mode: str = "patient",
) -> List[str]:
    """Generate 3-4 contextual first-person or clinical instant-reply suggestions."""
    if current_state == IntakeState.DONE:
        return [
            "Everything looks accurate",
            "I'd like to check my answers",
            "No other symptoms",
        ]

    text = (bot_message or "").lower()
    slots = extracted_slots or {}
    is_practitioner = (intake_mode or "").lower() == "practitioner" or "practitioner" in text

    raw_options: List[str] = []

    # Opening / Chief Complaint (Kentian anatomical location first)
    if not text or any(
        p in text
        for p in [
            "troubling you",
            "primary symptoms",
            "bring you in",
            "bothers you",
            "what brings you in",
            "what brings you here",
            "what brings you today",
            "how are you",
            "practitioner mode",
            "chief complaint",
            "health concern",
            "discomfort that brought",
            "what you've been experiencing",
            "what you are experiencing",
            "main concern",
            "main problem",
            "reason for your visit",
            "describe how you feel",
            "what would you like help with",
            "describe the main",
            "experiencing today",
        ]
    ):
        if is_practitioner:
            raw_options = [
                "Headache / Migraine (Frontal/Temporal)",
                "Abdominal / Gastric distress",
                "Chest / Respiratory tightness",
                "Mental / Restless anxiety",
            ]
        else:
            raw_options = [
                "Severe throbbing headache",
                "Stomach pain & acid reflux",
                "Aching joints & stiffness",
                "Anxiety & trouble sleeping",
            ]
        return _format_chips(raw_options, current_state)

    # Concomitants
    if any(
        w in text
        for w in [
            "alongside",
            "other symptom",
            "at the same time",
            "also notice",
            "nausea, dizziness",
            "concomitant",
            "accompanied by",
            "together with",
            "in addition to",
            "associated with",
            "sweating or chills",
        ]
    ):
        if is_practitioner:
            raw_options = [
                "Concomitant nausea & vertigo",
                "Chills with cold perspiration",
                "Extreme prostration & trembling",
                "No physical concomitants observed",
            ]
        else:
            raw_options = [
                "Accompanied by nausea",
                "Dizziness and lightheadedness",
                "Chills and cold sweat",
                "No other physical symptoms",
            ]
        return _format_chips(raw_options, current_state, is_slot=True)

    # Location
    if any(
        w in text
        for w in [
            "where",
            "location",
            "part of your",
            "which side",
            "whereabouts",
            "where in",
            "which area",
            "affected region",
            "where in your body",
        ]
    ):
        known_locs = " ".join(slots.get("location", [])).lower()
        if "head" in known_locs or "head" in text or "migraine" in text or "temple" in text:
            raw_options = [
                "Forehead and temples",
                "Top of head (vertex)",
                "Back of head (occiput)",
                "Behind my eyes",
            ]
        elif "stomach" in known_locs or "abdomen" in known_locs or "stomach" in text or "nausea" in text:
            raw_options = [
                "Pit of stomach (epigastrium)",
                "Lower abdomen & cramping",
                "All across my stomach",
                "Around my navel area",
            ]
        elif "chest" in known_locs or "chest" in text or "heart" in text or "breath" in text:
            raw_options = [
                "Center of my chest",
                "Left side around heart",
                "Upper chest and lungs",
                "Tightness across my ribs",
            ]
        elif "throat" in known_locs or "throat" in text:
            raw_options = [
                "Right side of throat",
                "Left side and tonsils",
                "Deep down in the throat",
                "Larynx and voice box",
            ]
        elif "back" in known_locs or "back" in text or "spine" in text or "lumbar" in text:
            raw_options = [
                "Lower lumbar area",
                "Upper back between shoulders",
                "Along the entire spine",
                "Sacrum and tailbone",
            ]
        elif "joint" in known_locs or "knee" in known_locs or "joint" in text or "limb" in text:
            raw_options = [
                "Knees and ankles",
                "Hands and wrists",
                "Shoulders and elbows",
                "Small finger joints",
            ]
        else:
            raw_options = [
                "In my head and temples",
                "In my stomach and abdomen",
                "In my chest and throat",
                "In my lower back and joints",
            ]
        return _format_chips(raw_options, current_state, is_slot=True)

    # Sensation
    if any(
        w in text
        for w in [
            "sensation",
            "feel like",
            "kind of pain",
            "type of",
            "throbbing",
            "burning",
            "stabbing",
            "describe the",
            "how does it",
            "stitching",
            "dull ache",
            "heavy pressure",
            "shooting pain",
            "cramping",
        ]
    ):
        if is_practitioner:
            raw_options = [
                "Throbbing / Pulsating rhythm",
                "Sharp / Stabbing pain",
                "Burning / Acrid heat",
                "Dull ache / Heavy pressure",
            ]
        else:
            raw_options = [
                "Sharp, stabbing pain",
                "Dull, heavy pressure",
                "Burning heat and soreness",
                "Pulsating, throbbing rhythm",
            ]
        return _format_chips(raw_options, current_state, is_slot=True)

    # Modality
    if any(
        w in text
        for w in [
            "made this worse",
            "made it worse",
            "makes this worse",
            "makes it worse",
            "make it worse",
            "aggravat",
            "flare",
            "trigger",
            "worse from",
            "bring relief",
            "brings relief",
            "brings you any relief",
            "relief",
            "relieve",
            "relieved",
            "comfort",
            "soothe",
            "better from",
            "relieved by",
            "modality",
            "modalities",
            "improves",
            "ameliorat",
            "cold compress",
            "warmth",
            "motion or rest",
        ]
    ):
        if is_practitioner:
            raw_options = [
                "Worse: Motion & physical exertion",
                "Worse: Cold air & draft",
                "Better: Warmth & hot applications",
                "Better: Absolute rest in dark",
            ]
        else:
            raw_options = [
                "Worse in heat & bright sun",
                "Worse from motion or walking",
                "Better with cold compresses",
                "Better resting in a dark room",
            ]
        return _format_chips(raw_options, current_state, is_slot=True)

    # Temporal
    if any(
        w in text
        for w in [
            "what time",
            "time of day",
            "time pattern",
            "when does",
            "morning or night",
            "day or night",
            "waking up",
            "periodicity",
            "hour",
            "clock",
            "midnight",
            "temporal",
            "when did it start",
            "how long has this",
            "specific time",
        ]
    ):
        if is_practitioner:
            raw_options = [
                "Aggravation: Morning on waking",
                "Aggravation: 2-3 AM (Night)",
                "Aggravation: 3-5 PM (Afternoon)",
                "No distinct temporal pattern",
            ]
        else:
            raw_options = [
                "Worse in morning on waking",
                "Worse after midnight (2-3 AM)",
                "Worse in afternoon (around 3-4 PM)",
                "No specific time pattern",
            ]
        return _format_chips(raw_options, current_state, is_slot=True)

    # Mental/Emotional
    if any(
        w in text
        for w in [
            "mood",
            "stress",
            "emotion",
            "feeling mentally",
            "anxious",
            "anxiety",
            "mind",
            "irritab",
            "peace of mind",
            "emotional",
            "mental",
            "restless",
            "depress",
            "tearful",
            "fears",
        ]
    ):
        if is_practitioner:
            raw_options = [
                "Restless, anxious, pacing",
                "Irritable, intolerant of noise",
                "Depressed, silent, tearful",
                "Apathetic and indifferent",
            ]
        else:
            raw_options = [
                "Restless, anxious, and uneasy",
                "Irritable and easily angered",
                "Depressed, tired, and quiet",
                "My mood is relatively calm",
            ]
        return _format_chips(raw_options, current_state, is_slot=True)

    # Review / Confirmation / Clarification / Readiness
    if any(
        w in text
        for w in [
            "accurate",
            "summarize",
            "anything else",
            "sound right",
            "add anything",
            "confirm",
            "covers it",
            "covers all",
            "got it right",
            "proceed",
            "repertoriz",
            "ready to review",
            "reflect your symptoms",
            "ready",
        ]
    ):
        if is_practitioner:
            return [
                "Totality accurate as recorded",
                "Add missing modality",
                "Add mental general",
                "Totality complete",
            ]
        return [
            "Yes, that covers all my symptoms!",
            "Please proceed to repertorization",
            "I also want to add another detail",
            "Ready to view my remedies",
        ]

    # Impact on daily life / relationships / coping
    if any(
        w in text
        for w in [
            "daily life",
            "relationships",
            "affecting",
            "coping",
            "manage",
            "interfere",
            "routine",
        ]
    ):
        raw_options = [
            "Yes, deeply affecting my daily life",
            "I struggle to get through each day",
            "Mostly overwhelming when alone",
            "I try to hide it from others",
        ]
        return _format_chips(raw_options, current_state)

    # Hopelessness / Despair / Grief
    if any(w in text for w in ["hopeless", "despair", "grief", "forsaken", "weep", "tearful"]):
        raw_options = [
            "I feel completely hopeless & forsaken",
            "Weeping easily from any emotional upset",
            "Worse when alone and thinking",
            "I feel utterly exhausted by it",
        ]
        return _format_chips(raw_options, current_state)

    # Adaptive state-based fallback
    if current_state:
        return _format_chips(get_state_fallback(current_state), current_state)

    return [
        "Yes, exactly like that",
        "Not quite, let me explain",
        "Please analyze my remedies now",
    ]
