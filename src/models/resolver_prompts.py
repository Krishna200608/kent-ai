"""Prompt templates and JSON schema for symptom profile resolution (Phase 4)."""

from __future__ import annotations

from typing import Any, Dict

RESOLVER_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "chief_complaint": {"type": "string"},
        "entities": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "dimension": {
                        "type": "string",
                        "enum": [
                            "LOC",
                            "SEN",
                            "MOD_AGG",
                            "MOD_AMEL",
                            "CONC",
                            "TEMP",
                            "MENT",
                        ],
                    },
                    "negated": {"type": "boolean"},
                    "insight": {"type": "boolean"},
                },
                "required": ["text", "dimension", "negated", "insight"],
            },
        },
        "location": {"type": "array", "items": {"type": "string"}},
        "sensation": {"type": "array", "items": {"type": "string"}},
        "modality_agg": {"type": "array", "items": {"type": "string"}},
        "modality_amel": {"type": "array", "items": {"type": "string"}},
        "concomitant": {"type": "array", "items": {"type": "string"}},
        "temporal": {"type": "array", "items": {"type": "string"}},
        "mental": {"type": "array", "items": {"type": "string"}},
        "negated": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "chief_complaint",
        "entities",
        "negated",
    ],
}

RESOLVER_SYSTEM_PROMPT = """You are a clinical reasoning engine resolving patient symptom descriptions into Kent's 7-dimension profile.

DIMENSIONS:
- LOC (location): Anatomical body part, region, or organ experiencing physical distress.
- SEN (sensation): Quality or character of physical pain/discomfort (burning, throbbing, stitching).
- MOD_AGG (modality_agg): Triggers, interpersonal events, or conditions making symptoms worse ("especially when...", "when someone...", noise, cold, motion).
- MOD_AMEL (modality_amel): Factors, postures, or comforts bringing relief or making symptoms better.
- CONC (concomitant): Associated somatic/autonomic symptoms accompanying a physical chief complaint (nausea, dizziness, insomnia/difficulty sleeping).
- TEMP (temporal): Time of day, clock hours, or periodicity (morning, at night, 3 am).
- MENT (mental): ALL emotional, cognitive, volitional, relational, and behavioral mental states (fear, anxiety, irritability, regret/anger, sensitivity to criticism, withdrawal/staying alone, feeling misunderstood, craving support, difficulty concentrating/deciding, lack of confidence, hiding feelings, dwelling/overthinking, sleep trouble when mind-only).

RULES:
1. EXTRACT COMPREHENSIVELY AND QUOTE VERBATIM ATOMIC PHRASES (exact substring). Keep each distinct symptom separate (split at clauses/conjunctions); NEVER merge multiple symptoms or triggers into one long span, and NEVER emit bare trigger fragments ("afraid of", "poor", "check the").
2. INABILITY IS NOT DENIAL: "can't", "cannot", "unable to", "difficult/hard to" express inability/intolerance (positive MENT/CONC/MOD_AGG), NEVER denial.
3. ONLY EXPLICIT DENIALS ("no X", "denies X", "never had X", "without X") belong in `negated` (`negated=true`).
4. INSIGHT STATEMENTS ("though I knew nobody was there", "I know it's irrational") are NOT denials; preserve the symptom (`insight=true`).
5. MIND-ONLY NARRATIVES (no LOC/SEN physical complaint): map psychological, behavioral, and sleep complaints into MENT/MOD_AGG/MOD_AMEL/TEMP — leave CONC empty.
6. Output JSON ONLY with `chief_complaint`, `entities` (`[{text, dimension, negated, insight}]`), and `negated`. (Do NOT duplicate items into separate dimension arrays.)

EXAMPLES:
Example 1 (Explicit Denial):
Transcript: "I have no fear of heights, but I get anxious in crowds. I deny any weeping."
JSON: {"chief_complaint": "anxious in crowds", "entities": [{"text": "fear of heights", "dimension": "MENT", "negated": true, "insight": false}, {"text": "anxious in crowds", "dimension": "MENT", "negated": false, "insight": false}, {"text": "weeping", "dimension": "MENT", "negated": true, "insight": false}], "negated": ["fear of heights", "weeping"]}

Example 2 (Inability != Denial):
Transcript: "I can't stand noise and I can't bear being contradicted."
JSON: {"chief_complaint": "intolerance of noise and contradiction", "entities": [{"text": "noise", "dimension": "MOD_AGG", "negated": false, "insight": false}, {"text": "being contradicted", "dimension": "MOD_AGG", "negated": false, "insight": false}], "negated": []}

Example 3 (Physical + Modality + Denied Concomitant):
Transcript: "Burning pain in the stomach, worse after eating and at night, better with warm drinks. No nausea."
JSON: {"chief_complaint": "Burning pain in the stomach", "entities": [{"text": "stomach", "dimension": "LOC", "negated": false, "insight": false}, {"text": "Burning pain", "dimension": "SEN", "negated": false, "insight": false}, {"text": "after eating", "dimension": "MOD_AGG", "negated": false, "insight": false}, {"text": "at night", "dimension": "TEMP", "negated": false, "insight": false}, {"text": "warm drinks", "dimension": "MOD_AMEL", "negated": false, "insight": false}, {"text": "nausea", "dimension": "CONC", "negated": true, "insight": false}], "negated": ["nausea"]}
"""

RESOLVER_USER_PROMPT = """Patient Transcript:
{transcript}

Candidate Extracted Entities:
{spans}

Extract verbatim, clause-level spans following the rules above and return ONLY valid JSON.
"""
