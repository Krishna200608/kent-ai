"""WP8 unit tests: rubric query normalization, fragment filtering, priority order, and query cap."""

from __future__ import annotations

from scripts.score_extraction import StubFragmentNER, load_gold_cases
from src.models.resolver import SymptomProfile
from src.pipeline.orchestrator import PipelineOrchestrator
from src.search.query_normalizer import is_valid_query_span, normalize_query_phrase


class TestWP8QueryNormalizer:
    """Verify V10 fixes in query_normalizer.py and SymptomProfile.get_search_queries."""

    def test_normalizer_maps_colloquial_phrases_and_strips_fillers(self):
        assert normalize_query_phrase("afraid of failing at work") == "fear failure"
        assert normalize_query_phrase("can't concentrate") == "concentration difficult"
        assert (
            normalize_query_phrase("memory is poor for recent events")
            == "memory weakness recent events"
        )
        assert normalize_query_phrase("feels watched") == "delusions watched"
        assert normalize_query_phrase("I feel terribly restless") == "terribly restless"

    def test_valid_query_span_drops_function_word_endings_and_noise(self):
        assert is_valid_query_span("afraid of") is False
        assert is_valid_query_span("check the") is False
        assert is_valid_query_span("poor") is False
        assert is_valid_query_span("fear failure") is True
        assert is_valid_query_span("fear of failing at work") is True

    def test_gold_case_a_queries_clean_capped_and_priority_ordered(self):
        case_a = next(c for c in load_gold_cases() if c["id"] == "case_a_mind_only")
        orch = PipelineOrchestrator(ner=StubFragmentNER(), mock_mode=True)
        profile = orch.extract_profile(case_a["narrative"], section_id=1)

        queries = profile.get_search_queries()
        assert 1 <= len(queries) <= 24
        assert not any(
            q.lower().endswith(" afraid of") or q.lower() == "afraid of"
            for q in queries
        )
        assert not any("mind check the" in q.lower() for q in queries)
        # Priority: pure mental ("mind ...") appears before modality-linked mental ("worse from" / "better from")
        assert queries[0].startswith("mind ")
        assert "worse from" not in queries[0] and "better from" not in queries[0]
        assert any(
            "fear failure" in q or "concentration difficult" in q for q in queries
        )

    def test_skips_fragment_spans_when_passed_directly_to_profile(self):
        prof = SymptomProfile(
            mental=["afraid of", "poor", "afraid of failing at work"],
            concomitant=["check the"],
        )
        queries = prof.get_search_queries()
        assert queries == ["mind fear failure"]
