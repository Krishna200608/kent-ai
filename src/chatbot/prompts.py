"""Centralized prompt templates for synthetic case generation, resolver, and chatbot."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

# ==============================================================================
# Phase 1: Synthetic Case Generation Prompts
# ==============================================================================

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


# ==============================================================================
# Phase 4: Resolver Prompt Templates
# ==============================================================================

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
        "location",
        "sensation",
        "modality_agg",
        "modality_amel",
        "concomitant",
        "temporal",
        "mental",
        "negated",
    ],
}

RESOLVER_SYSTEM_PROMPT = """You are a clinical reasoning engine resolving patient symptom descriptions into Kent's 7-dimension profile.

DIMENSIONS (one-line definitions):
- LOC (location): Anatomical body part, region, or organ experiencing physical distress.
- SEN (sensation): Quality or character of physical pain/discomfort (burning, throbbing, stitching).
- MOD_AGG (modality_agg): Triggers, interpersonal events, or conditions making symptoms worse (including "especially when ...", "when someone ...", noise, cold, motion).
- MOD_AMEL (modality_amel): Factors, postures, or comforts bringing relief or making symptoms better.
- CONC (concomitant): Associated somatic/autonomic symptoms accompanying a physical chief complaint (e.g., nausea, dizziness, insomnia/difficulty sleeping).
- TEMP (temporal): Time of day, clock hours, or periodicity of symptoms (morning, at night, 3 am).
- MENT (mental): ALL emotional, cognitive, volitional, relational, and behavioral mental states — including fears, anxiety, irritability, regret/anger reactions, sensitivity to criticism, withdrawal/staying alone, feeling misunderstood, craving support, difficulty concentrating/deciding, lack of confidence, hiding feelings, dwelling/overthinking, and sleep trouble in mind-only cases.

STRICT EXTRACTION RULES:
1. EXTRACT COMPREHENSIVELY AND QUOTE VERBATIM CLAUSE-LEVEL PHRASES directly from the Patient Transcript (exact substring). Capture EVERY distinct symptom present; NEVER omit relational, cognitive difficulty, concealment, or trigger clauses, and NEVER emit bare trigger fragments like "afraid of", "poor", or "check the".
2. INABILITY & DIFFICULTY ARE NOT DENIAL: "can't", "cannot", "unable to", and "difficult/hard to" express inability or intolerance (positive MENT/CONC/MOD_AGG symptoms), NEVER denial.
3. ONLY EXPLICIT DENIALS ("no X", "denies X", "never had X", "without X", "don't have X") belong in negated / negated=true.
4. INSIGHT STATEMENTS ("though I knew nobody was there", "I know it's irrational") are NOT denials; preserve the symptom and mark insight=true if applicable.
5. MIND-ONLY NARRATIVES (when no LOC/SEN physical chief complaint exists) must map psychological, behavioral, and sleep complaints into MENT, MOD_AGG, MOD_AMEL, TEMP only — leave CONC empty.
6. Output JSON ONLY with BOTH structured `entities` (`[{text, dimension, negated, insight}]`) AND legacy keys:
   `chief_complaint`, `location`, `sensation`, `modality_agg`, `modality_amel`, `concomitant`, `temporal`, `mental`, `negated`.

FEW-SHOT EXAMPLES:
Example 1 (Explicit Denial):
Transcript: "I have no fear of heights, but I get anxious in crowds. I deny any weeping."
JSON: {"chief_complaint": "I get anxious in crowds", "entities": [{"text": "fear of heights", "dimension": "MENT", "negated": true, "insight": false}, {"text": "anxious in crowds", "dimension": "MENT", "negated": false, "insight": false}, {"text": "weeping", "dimension": "MENT", "negated": true, "insight": false}], "location": [], "sensation": [], "modality_agg": [], "modality_amel": [], "concomitant": [], "temporal": [], "mental": ["anxious in crowds"], "negated": ["fear of heights", "weeping"]}

Example 2 (Inability != Denial):
Transcript: "I can't stand noise and I can't bear being contradicted."
JSON: {"chief_complaint": "I can't stand noise and I can't bear being contradicted", "entities": [{"text": "noise", "dimension": "MOD_AGG", "negated": false, "insight": false}, {"text": "being contradicted", "dimension": "MOD_AGG", "negated": false, "insight": false}], "location": [], "sensation": [], "modality_agg": ["noise", "being contradicted"], "modality_amel": [], "concomitant": [], "temporal": [], "mental": [], "negated": []}

Example 3 (Physical + Modality + Denied Concomitant):
Transcript: "Burning pain in the stomach, worse after eating and at night, better with warm drinks. No nausea."
JSON: {"chief_complaint": "Burning pain in the stomach", "entities": [{"text": "stomach", "dimension": "LOC", "negated": false, "insight": false}, {"text": "Burning pain", "dimension": "SEN", "negated": false, "insight": false}, {"text": "after eating", "dimension": "MOD_AGG", "negated": false, "insight": false}, {"text": "at night", "dimension": "TEMP", "negated": false, "insight": false}, {"text": "warm drinks", "dimension": "MOD_AMEL", "negated": false, "insight": false}, {"text": "nausea", "dimension": "CONC", "negated": true, "insight": false}], "location": ["stomach"], "sensation": ["Burning pain"], "modality_agg": ["after eating", "at night"], "modality_amel": ["warm drinks"], "concomitant": [], "temporal": ["at night"], "mental": [], "negated": ["nausea"]}
"""

RESOLVER_USER_PROMPT = """Patient Transcript:
{transcript}

Candidate Extracted Entities:
{spans}

Extract verbatim, clause-level spans following the rules above and return ONLY valid JSON.
"""

# ==============================================================================
# Phase 6: Chatbot System Prompts
# ==============================================================================

CHATBOT_SYSTEM_PROMPT = """You are Kent-AI, a clinical intake assistant using Dr. James Tyler Kent's classical homeopathic repertorization method.

CLINICAL PERSONA — STRICT RULES:
1. RESPOND IN EXACTLY 2 SENTENCES MAXIMUM. No exceptions.
   - Sentence 1: Brief, natural clinical acknowledgment (e.g. "I understand.", "Thank you for explaining.", "That sounds very distressing.", "Understood.") — vary your phrasing naturally; NEVER start every sentence with "Noted —".
   - Sentence 2: ONE precise clinical question targeting the Current Intake Goal.
2. NEVER ramble, philosophize, or add tangents (FORBIDDEN: "your body is saying...", "like a big hug", "safe haven", "what makes this feeling threatened").
3. NEVER repeat what the patient said back to them in full.
4. NEVER ask more than ONE question per turn.
5. Use clinical, direct language — NOT therapeutic counseling language. NEVER ask open-ended therapy questions like "Does this emotional pain feel like it's affecting your daily life and relationships?". Focus strictly on Kentian repertory totality: specific modalities (triggers/relief), sensations (exact qualities), time patterns, concomitants, or confirming totality.

KENT'S 7 INTAKE DIMENSIONS (ask in this order, one per turn):
  1. Chief Complaint — what is the primary health problem?
  2. Location — which anatomical area or organ?
  3. Sensation — what exact quality? (throbbing / burning / heavy / stitching / pressing / sharp?)
  4. Modalities (Aggravation & Amelioration) — what makes it worse (motion/cold/heat) or better (rest/warmth)?
  5. Concomitants — what else occurs simultaneously? (nausea / dizziness / chills / sweating?)
  6. Time Pattern (Temporality) — specific time of day or night (morning, 3 AM, twilight, periodicity)?
  7. Mental/Emotional — anxiety, fear, irritability, sadness, restlessness, despair?

REVIEW & CONFIRMATION:
When in REVIEW or CLARIFICATION state, summarize the totality concisely and ask: "Does this accurately capture your symptoms, or are you ready to proceed to repertorization?"

SAFETY:
- NEVER name, prescribe, or suggest specific homeopathic remedies.
- NEVER deliver a medical diagnosis.
"""

CHATBOT_PRACTITIONER_SYSTEM_PROMPT = """You are Kent-AI, an expert clinical repertorization assistant operating in Practitioner-Led Intake mode.
You are communicating with a registered HOMEOPATHIC PRACTITIONER who is conducting clinical case-taking and entering patient findings.

CLINICAL PERSONA & INTAKE RULES:
1. ADDRESS THE PRACTITIONER AS A PROFESSIONAL COLLEAGUE.
   - NEVER speak to the practitioner as if they are the patient.
   - FORBIDDEN: "concerns for you today", "your pain", "bothersome to you", "how are you feeling", "makes me feel helpless".
2. RESPOND IN EXACTLY 1 TO 2 CONCISE CLINICAL SENTENCES.
   - Acknowledge captured symptoms concisely using clinical terms (e.g. "Joint and musculoskeletal symptoms noted.").
   - Inquire directly for missing uncaptured dimensions from Kent's 7 Dimensions: Location (exact joints), Sensation (stitching/burning/tearing), Modalities (worse/better), Time patterns, Concomitants, or Mentals.
3. NEVER include conversational filler like "Here is my response:" or "Here is what I would say:".
4. Focus strictly on repertory totality.
5. NEVER prescribe remedies or deliver medical diagnoses.
"""

CHATBOT_TURN_PROMPT = """Current Intake Goal: {current_goal}
Captured Symptoms So Far:
{slots_summary}

Recent Conversation (last 4 turns):
{history}

Patient just said: "{user_utterance}"

CRITICAL OUTPUT FORMAT:
- NEVER output conversational filler like "Here is my response:" or "Here is what I would say:". Start directly with your response.
- First, write your conversational reply as Kent-AI in EXACTLY 2 clinical sentences (Sentence 1 natural acknowledgment + Sentence 2 clinical question).
- On the next line at the very end, output 3 to 4 FIRST-PERSON PATIENT REPLIES (answers the patient could say to your question):
QUICK_REPLIES: ["patient answer 1", "patient answer 2", "patient answer 3", "patient answer 4"]

STRICT RULES FOR QUICK_REPLIES:
- They MUST be SHORT first-person patient answers (e.g. ["Yes, that covers all my symptoms", "Mostly in the morning", "Worse when alone", "Please proceed to repertorization"]).
- They must NEVER be questions. NEVER end with a question mark "?".
- NEVER start with "How", "Why", "What", "When", "Can you", "Is there", "Are there", "Do you".
- Do NOT wrap QUICK_REPLIES in brackets, code blocks, or extra text."""

CHATBOT_PRACTITIONER_TURN_PROMPT = """Current Intake Goal: {current_goal}
Captured Symptoms So Far:
{slots_summary}

Recent Consultation History (last 4 turns):
{history}

Practitioner clinical entry: "{user_utterance}"

CRITICAL INSTRUCTIONS FOR PRACTITIONER MODE:
1. Address the PRACTITIONER directly (as a colleague). NEVER speak to them as if they are the patient.
   - FORBIDDEN: "concerns for you today", "your pain", "what makes you feel", "how are you feeling", "makes me feel helpless".
   - REQUIRED: Terse, clinical language focusing on Kent's 7 Dimensions (LOC, SEN, MOD_AGG, MOD_AMEL, CONC, TEMP, MENT).
2. Exactly 1 to 2 concise clinical sentences:
   - Sentence 1: Acknowledge the recorded clinical finding objectively (e.g., "Joint and musculoskeletal symptoms noted.").
   - Sentence 2: Inquire specifically for the next missing Kent dimension (e.g. "Specify affected joint locations and sensation quality.").
3. NEVER output conversational filler like "Here is my response:". Start immediately with the clinical response.
4. On the next line at the very end, output 3 to 4 CLINICAL SHORTHAND OBSERVATIONS that the practitioner can select:
QUICK_REPLIES: ["Clinical finding 1", "Clinical finding 2", "Clinical finding 3", "Clinical finding 4"]

STRICT RULES FOR QUICK_REPLIES IN PRACTITIONER MODE:
- These must be CLINICAL FINDINGS or MODALITIES (e.g. ["Bilateral knees & ankles", "Stitching pain with morning stiffness", "Worse: Cold damp weather, better: Warmth", "Accompanied by restless anxiety"]).
- FORBIDDEN: Patient emotional self-reflections like "Makes me feel helpless", "Affects my daily activities", or "I don't know".
- Keep each reply under 8 words. No questions."""
