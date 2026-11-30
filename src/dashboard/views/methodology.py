"""Methodology & Classical Homeopathic Foundations View (Phase 7 & UI Overhaul).

Displays:
- Dr. J. T. Kent's Totality Principles and hierarchical symptom evaluation.
- Grade weights and totality scoring formula derived from constants.
- 7 totality dimensions and clinical scope definitions.
- Evaluation benchmarks with plain-language explanations.
- Full investigational clinical research notice (§3).
"""

from __future__ import annotations

import streamlit as st

from src.dashboard.constants import (
    EVALUATION_METRICS,
    GRADE_WEIGHTS,
    MODEL_DISPLAY_NAME,
    SCOPE_ALL_COUNT,
    SCOPE_MIND_COUNT,
    get_canonical_dimensions,
)


def render_methodology_view() -> None:
    """Render Tab 5: Classical Methodology & Clinical Decision-Support Foundations."""
    st.html(
        """
        <h2 class="kent-page-title">Methodology &amp; Totality Principles</h2>
        <div class="kent-subtitle">
            Classical homeopathic repertorization grounded in Dr. James Tyler Kent's framework, paired with biomedical NLP.
        </div>
        <div class="kent-spacer-md"></div>
        """
    )

    c_left, c_right = st.columns(2)

    # 1. Classical Totality Principles
    with c_left:
        with st.container(border=True):
            st.html('<div class="kent-card-title">1. Dr. J. T. Kent\'s Totality Principles</div><div class="kent-spacer-sm"></div>')
            w3 = GRADE_WEIGHTS.get(3, 3.0)
            w2 = GRADE_WEIGHTS.get(2, 2.0)
            w1 = GRADE_WEIGHTS.get(1, 1.0)
            st.markdown(
                f"""
                Classical homeopathic repertorization evaluates the whole patient hierarchically according to Kentian principles:

                1. **Mental & Emotional Generals (Paramount)**: Will, affections, fears, intellect, grief, memory, and anxiety.
                2. **Physical Generals**: Reactions to temperature, weather, motion, food aversions, and diurnal rhythms.
                3. **Particular Symptoms (Localities)**: Specific bodily organs, localized sensations, and regional modalities.

                **Totality Scoring Formula:**
                - **Grade 3 (Bold · Confirmed)**: **{w3:.1f}×** weighting (repeatedly verified in provings and clinical practice)
                - **Grade 2 (Italic · Qualified)**: **{w2:.1f}×** weighting (confirmed by clinical observation)
                - **Grade 1 (Roman · Observed)**: **{w1:.1f}×** weighting (prover observation without broad clinical confirmation)
                - **Specificity Multiplier**: Computed via inverse rubric frequency, prioritizing uncommon characteristic keynotes over broad non-discriminating rubrics.
                """
            )

        with st.container(border=True):
            st.html('<div class="kent-card-title">2. The 7 Totality Dimensions</div><div class="kent-spacer-sm"></div>')
            st.markdown(
                "Clinical narrative is segmented into **7 totality dimensions** to construct a complete homeopathic symptom profile:"
            )
            dims = get_canonical_dimensions(scope="MIND focus")
            for idx, d in enumerate(dims, start=1):
                star = (
                    " &middot; <span class='dim-flag-paramount'>Paramount</span>"
                    if d.is_paramount
                    else (
                        " &middot; <span class='dim-flag-rec'>Recommended</span>"
                        if d.is_recommended
                        else ""
                    )
                )
                st.html(
                    f"""
                    <div class="meth-dim-row">
                        <div><strong>{idx}. {d.label}</strong> <code class="mono-code">({d.code})</code>{star}</div>
                        <div class="meth-dim-hint">{d.hint}</div>
                    </div>
                    """
                )

    # 2. NLP Architecture & Evaluation
    with c_right:
        with st.container(border=True):
            st.html('<div class="kent-card-title">3. Biomedical Encoders &amp; Inference Architecture</div><div class="kent-spacer-sm"></div>')
            st.markdown(
                f"""
                Kent-AI combines specialized biomedical language models with local generative arbitration:

                - **BioLinkBERT-Base (110M)**: Pretrained on PubMed citation graphs for high-precision entity span recognition.
                - **PubMedBERT (110M)**: In-domain clinical vocabulary achieving high rubric retrieval recall.
                - **Vector Repertory Index**: ChromaDB persistent index over {SCOPE_MIND_COUNT:,} Chapter 1 (MIND) rubrics (all 37 chapters with {SCOPE_ALL_COUNT:,} rubrics planned for v2.0).
                - **Two-Stage Hybrid Engine**: High-recall dense ensemble mining paired with **{MODEL_DISPLAY_NAME}** running locally via Ollama for zero-leakage clinical intake arbitration.
                """
            )

        with st.container(border=True):
            st.html('<div class="kent-card-title">4. Verified Evaluation Benchmarks</div><div class="kent-spacer-sm"></div>')
            for _m_key, m_info in EVALUATION_METRICS.items():
                st.html(
                    f"""
                    <div class="metric-row-item">
                        <div class="metric-row-top">
                            <strong>{m_info['label']}</strong>
                            <span class="metric-row-val">{m_info['value']}</span>
                        </div>
                        <div class="kent-muted">{m_info['plain_explanation']}</div>
                    </div>
                    """
                )

    # 3. Full Investigational Clinical Notice
    with st.container(border=True):
        st.html('<div class="kent-card-title">5. Clinical Decision-Support Notice</div><div class="kent-spacer-sm"></div>')
        st.markdown(
            """
            Kent-AI is an investigational software platform designed to assist qualified practitioners by organizing and repertorizing clinical narrative.

            **It does not provide medical diagnoses, treatment directives, or autonomous prescriptions.**

            All repertorization rubrics, remedy rankings, and differential indications must be evaluated by a certified medical or homeopathic practitioner alongside primary Materia Medica literature and formal clinical judgment. All patient consultations remain confidential and stored locally on the host device.
            """
        )

