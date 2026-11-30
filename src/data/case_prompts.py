"""Prompt templates for Phase 1 synthetic clinical case generation."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

CASE_GENERATION_SYSTEM_PROMPT = """You are an expert clinical vignette simulator specializing in homeopathic and general medical symptom expression.
Your task is to generate realistic, first-person conversational patient narratives based on rubrics from Kent's Repertory of Homeopathic Materia Medica.

For each rubric, produce a natural patient statement (2-4 sentences) expressing that exact symptom pattern, along with extracted character-level entity annotations.

The 7 symptom dimensions to extract are:
- LOC: Anatomical location or organ (e.g., "forehead", "temples", "chest", "stomach")
- SEN: Sensation description (e.g., "throbbing ache", "sharp stitching pain", "heaviness", "foggy")
- MOD_AGG: Aggravation modality / worse from (e.g., "worse from noise", "worse in warm room", "aggravated by cold air")
- MOD_AMEL: Amelioration modality / better from (e.g., "better lying on right side", "relieved by hard pressure", "improved outdoors")
- CONC: Concomitant symptom occurring simultaneously (e.g., "with sudden nausea", "accompanied by cold sweating")
- TEMP: Temporal modality or time factor (e.g., "every morning around 5 AM", "at twilight", "worse after midnight")
- MENT: Mental, emotional, or psychological state (e.g., "feeling abandoned", "dread of crowded spaces", "extreme restlessness", "irritable")

CRITICAL OUTPUT RULES:
1. Return ONLY a valid JSON object. No conversational preamble, no markdown formatting blocks outside JSON.
2. The JSON object must contain two top-level keys:
   - "narrative": A natural, first-person patient quote (2 to 4 sentences).
   - "entities": A list of extracted entities. Each entity must have:
     - "text": The exact substring from "narrative".
     - "label": One of ["LOC", "SEN", "MOD_AGG", "MOD_AMEL", "CONC", "TEMP", "MENT"].
     - "start": 0-indexed start character index in "narrative".
     - "end": 0-indexed end character index (exclusive) in "narrative" such that narrative[start:end] == text.
3. Every entity must match the primary Kent rubric and any secondary contextual modalities mentioned.
"""

FEW_SHOT_EXAMPLES: List[Dict[str, Any]] = [
    {
        "rubric": "MIND > ABSENT-MINDED > morning",
        "narrative": "Doctor, I feel terribly absent-minded every morning after waking up. My thoughts wander constantly, and I can barely concentrate until midday.",
        "entities": [
            {"text": "absent-minded", "label": "MENT", "start": 23, "end": 36},
            {"text": "every morning", "label": "TEMP", "start": 37, "end": 50},
            {
                "text": "thoughts wander constantly",
                "label": "MENT",
                "start": 72,
                "end": 98,
            },
            {"text": "barely concentrate", "label": "MENT", "start": 109, "end": 127},
            {"text": "until midday", "label": "TEMP", "start": 128, "end": 140},
        ],
    },
    {
        "rubric": "MIND > FEAR > dark, in the",
        "narrative": "Whenever night falls, I am gripped by an intense fear in the dark. My chest tightens with trembling panic, and I cannot sleep unless all lights remain on.",
        "entities": [
            {"text": "intense fear", "label": "MENT", "start": 41, "end": 53},
            {"text": "in the dark", "label": "MOD_AGG", "start": 54, "end": 65},
            {"text": "chest", "label": "LOC", "start": 70, "end": 75},
            {"text": "tightens", "label": "SEN", "start": 76, "end": 84},
            {"text": "trembling panic", "label": "CONC", "start": 90, "end": 105},
        ],
    },
]


def build_case_generation_prompt(
    rubric_path: str,
    top_remedies: Optional[List[str]] = None,
    include_examples: bool = True,
    variation_instruction: Optional[str] = None,
) -> str:
    """Build user prompt for generating a clinical case vignette from a rubric."""
    prompt_parts: List[str] = []

    if include_examples and FEW_SHOT_EXAMPLES:
        prompt_parts.append("### Reference Examples:")
        for idx, ex in enumerate(FEW_SHOT_EXAMPLES, start=1):
            ex_narrative = ex["narrative"]
            ex_entities = ex["entities"]
            prompt_parts.append(
                f"Example {idx}:\n"
                f"Rubric: {ex['rubric']}\n"
                f"Output:\n"
                f'{{\n  "narrative": "{ex_narrative}",\n'
                f'  "entities": {ex_entities}\n}}\n'
            )

    prompt_parts.append("### Target Task:")
    prompt_parts.append(f"Kent Repertory Rubric: {rubric_path}")
    if top_remedies:
        valid_rems = [str(r) for r in top_remedies[:5] if r]
        if valid_rems:
            remedy_str = ", ".join(valid_rems)
            prompt_parts.append(f"Associated Key Remedies for clinical flavor: {remedy_str}")

    if variation_instruction:
        prompt_parts.append(f"Patient Presentation Archetype & Style:\n{variation_instruction}")

    prompt_parts.append(
        "Generate a authentic first-person clinical patient narrative and exact character entity spans."
        " Return ONLY valid JSON with 'narrative' and 'entities' keys."
    )

    return "\n\n".join(prompt_parts)
