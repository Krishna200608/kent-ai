"""WP1 unit tests: clinical negation cues, colon splitting, insight qualifiers, and intolerance rules."""

from __future__ import annotations

from src.models.text_rules import (
    extract_negated_spans,
    find_insight_spans,
    has_unnegated_pattern_match,
    is_span_negated,
    split_clinical_clauses,
)


class TestWP1NegationAndInsight:
    """Verify V1 fixes across offset and non-offset paths in text_rules."""

    def test_inability_cues_do_not_negate_symptoms_on_either_path(self):
        text = "I can't sit still: I pace, I can't concentrate, and I cannot tolerate strangers."
        for phrase in (
            "sit still",
            "can't sit still",
            "pace",
            "concentrate",
            "can't concentrate",
            "strangers",
        ):
            s = text.index(phrase)
            e = s + len(phrase)
            assert is_span_negated(text, phrase, span_start=s, span_end=e) is False
            assert is_span_negated(text, phrase) is False
        assert extract_negated_spans(text) == []

    def test_colon_splits_clauses_without_splitting_clock_times(self):
        text = "At 3:30 a.m. I wake up. I can't sit still: I pace and have no nausea: only fear."
        clauses = [c[2] for c in split_clinical_clauses(text)]
        assert any("3:30 a.m." in c for c in clauses)
        assert any(c.strip() == "I can't sit still" for c in clauses)
        assert any(c.strip().startswith("only fear") for c in clauses)
        assert (
            is_span_negated(
                text,
                "fear",
                span_start=text.rindex("fear"),
                span_end=text.rindex("fear") + 4,
            )
            is False
        )
        assert (
            is_span_negated(
                text,
                "nausea",
                span_start=text.index("nausea"),
                span_end=text.index("nausea") + 6,
            )
            is True
        )

    def test_negation_terminates_at_but_however_although_and_i_verb(self):
        text = "I have no fear of heights, but I get anxious in crowds."
        assert (
            is_span_negated(text, "fear of heights", span_start=10, span_end=25) is True
        )
        assert is_span_negated(text, "fear of heights") is True
        idx_anx = text.index("anxious in crowds")
        assert (
            is_span_negated(
                text, "anxious in crowds", span_start=idx_anx, span_end=idx_anx + 17
            )
            is False
        )
        assert is_span_negated(text, "anxious in crowds") is False

        no_comma = "No headache but I feel dizzy and I get nausea later"
        assert is_span_negated(no_comma, "headache", span_start=3, span_end=11) is True
        assert (
            is_span_negated(
                no_comma,
                "dizzy",
                span_start=no_comma.index("dizzy"),
                span_end=no_comma.index("dizzy") + 5,
            )
            is False
        )

        conj = "No vomiting and I get anxious at dusk"
        assert (
            is_span_negated(
                conj,
                "anxious",
                span_start=conj.index("anxious"),
                span_end=conj.index("anxious") + 7,
            )
            is False
        )

    def test_insight_qualifier_does_not_create_denial_and_keeps_symptom(self):
        text1 = "I felt someone standing behind me even though I knew nobody was there."
        insights1 = find_insight_spans(text1)
        assert len(insights1) == 1
        assert "nobody was there" in insights1[0][2].lower()
        assert extract_negated_spans(text1) == []
        s1 = text1.index("someone standing behind me")
        assert (
            is_span_negated(
                text1, "someone standing behind me", span_start=s1, span_end=s1 + 26
            )
            is False
        )
        assert is_span_negated(text1, "someone standing behind me") is False

        text2 = "I fear darkness even though I know it's irrational."
        insights2 = find_insight_spans(text2)
        assert len(insights2) == 1
        assert "irrational" in insights2[0][2].lower()
        assert (
            is_span_negated(text2, "fear darkness", span_start=2, span_end=15) is False
        )

    def test_modality_prefix_blocks_negated_relief_but_keeps_intolerance(self):
        assert (
            has_unnegated_pattern_match("I can't get better with warmth", r"\bbetter\b")
            is False
        )
        assert (
            has_unnegated_pattern_match("Warmth does not help at all", r"\bhelp\b")
            is False
        )
        assert (
            has_unnegated_pattern_match("I can't tolerate strangers", r"\btolerate\b")
            is True
        )
        assert has_unnegated_pattern_match("I can't stand noise", r"\bstand\b") is True
        assert (
            has_unnegated_pattern_match("I can't bear being contradicted", r"\bbear\b")
            is True
        )

    def test_explicit_denials_and_absence_verbs_still_negate(self):
        text = "I don't have fever, she doesn't have dizziness, haven't had vomiting, without trembling."
        for term in ("fever", "dizziness", "vomiting", "trembling"):
            s = text.index(term)
            assert (
                is_span_negated(text, term, span_start=s, span_end=s + len(term))
                is True
            )
            assert is_span_negated(text, term) is True

        non_absence = "I don't know why I feel anxious."
        assert (
            is_span_negated(
                non_absence,
                "anxious",
                span_start=non_absence.index("anxious"),
                span_end=non_absence.index("anxious") + 7,
            )
            is False
        )
