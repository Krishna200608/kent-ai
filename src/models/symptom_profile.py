"""Structured 7-dimension SymptomProfile model and compound-span refinement helper."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
from typing import Any, Dict, List

from src.config import get_chromadb_config
from src.models.postprocess import enforce_boundary_invariant
from src.models.text_rules import split_clinical_clauses
from src.search.query_normalizer import (
    is_valid_query_span,
    load_rubric_phrase_map,
    normalize_query_phrase,
)

_ATOMIC_GLUE_WORDS = frozenset(
    {
        "i",
        "me",
        "my",
        "myself",
        "we",
        "it",
        "feel",
        "felt",
        "feeling",
        "get",
        "am",
        "is",
        "are",
        "was",
        "at",
        "times",
        "often",
        "frequently",
        "sometimes",
        "very",
        "also",
        "and",
        "or",
        "but",
        "yet",
        "although",
        "though",
        "because",
        "since",
        "when",
        "while",
        "making",
        "to",
        "the",
        "a",
        "an",
        "these",
        "those",
        "this",
        "that",
        "from",
        "others",
    }
)


def _refine_compound_llm_entities(
    transcript: str,
    llm_entities: List[Dict[str, Any]],
    stage1_entities: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Trim cross-dimension trailing clauses from LLM spans and keep atomic Stage 1 spans over mega-spans."""
    if not transcript or not llm_entities or not stage1_entities:
        return [dict(e) for e in llm_entities]

    refined: List[Dict[str, Any]] = []
    for raw_ex in llm_entities:
        ex = dict(raw_ex)
        ex_s, ex_e = ex.get("start"), ex.get("end")
        if ex_s is None or ex_e is None:
            refined.append(ex)
            continue
        s_start, s_end = int(ex_s), int(ex_e)
        ex_lbls = {str(lb).upper() for lb in (ex.get("labels") or [ex.get("label", "")]) if str(lb).strip()}

        # 1. Trim trailing/leading cross-dimension Stage 1 spans (e.g. MENT swallowing ', especially when...')
        for s1 in stage1_entities:
            s1_s, s1_e = s1.get("start"), s1.get("end")
            if s1_s is None or s1_e is None:
                continue
            r_s, r_e = int(s1_s), int(s1_e)
            s1_lbls = {str(lb).upper() for lb in (s1.get("labels") or [s1.get("label", "")]) if str(lb).strip()}
            if not (s_start <= r_s and r_e <= s_end) or (ex_lbls & s1_lbls):
                continue
            if r_s > s_start and re.search(r"[,;]\s*$", transcript[s_start:r_s]):
                s_end = r_s
                while s_end > s_start and (transcript[s_end - 1].isspace() or transcript[s_end - 1] in ",.;:"):
                    s_end -= 1
            elif r_e < s_end and re.match(r"^\s*[,;]", transcript[r_e:s_end]):
                s_start = r_e
                while s_start < s_end and (transcript[s_start].isspace() or transcript[s_start] in ",.;:"):
                    s_start += 1

        if s_end <= s_start:
            continue
        ex["start"] = s_start
        ex["end"] = s_end
        ex["text"] = transcript[s_start:s_end]

        # 2. If a multi-clause / >=7-word LLM span encloses >=2 disjoint Stage 1 spans covering its content,
        #    drop the compound mega-span so Stage 1 emits clean atomic rubrics instead of subsuming them.
        ex_words = re.findall(r"[a-z0-9']+", ex["text"].lower())
        is_compound = len(ex_words) >= 7 or len(split_clinical_clauses(ex["text"])) >= 2
        if is_compound:
            inside = [
                s1
                for s1 in stage1_entities
                if s1.get("start") is not None
                and s1.get("end") is not None
                and s_start <= int(s1["start"])
                and int(s1["end"]) <= s_end
            ]
            inside.sort(key=lambda s1: (int(s1["start"]), -(int(s1["end"]) - int(s1["start"]))))
            disjoint: List[Dict[str, Any]] = []
            cur_end = -1
            for s1 in inside:
                r_s, r_e = int(s1["start"]), int(s1["end"])
                if r_s >= cur_end:
                    disjoint.append(s1)
                    cur_end = r_e
            if len(disjoint) >= 2:
                ex_content = {w for w in ex_words if w not in _ATOMIC_GLUE_WORDS}
                covered_content: set[str] = set()
                for s1 in disjoint:
                    covered_content.update(
                        w
                        for w in re.findall(r"[a-z0-9']+", str(s1.get("text", "")).lower())
                        if w not in _ATOMIC_GLUE_WORDS
                    )
                if not ex_content or (len(ex_content & covered_content) / len(ex_content)) >= 0.55:
                    continue

        refined.append(ex)

    return enforce_boundary_invariant(transcript, refined)


@dataclass
class SymptomProfile:
    """Structured 7-dimensional clinical symptom profile."""

    chief_complaint: str = ""
    location: List[str] = field(default_factory=list)
    sensation: List[str] = field(default_factory=list)
    modality_agg: List[str] = field(default_factory=list)
    modality_amel: List[str] = field(default_factory=list)
    concomitant: List[str] = field(default_factory=list)
    temporal: List[str] = field(default_factory=list)
    mental: List[str] = field(default_factory=list)
    negated: List[str] = field(default_factory=list)
    raw_entities: List[Dict[str, Any]] = field(default_factory=list)
    extraction_mode: str = "mock"

    def to_dict(self) -> Dict[str, Any]:
        """Convert profile to serializable dictionary."""
        return asdict(self)

    def get_search_queries(self) -> List[str]:
        """Generate normalized, deduplicated, priority-ordered queries for ChromaDB search.

        Deterministic priority order:
            mental > modality-linked mental > time-linked > physical
        Skips spans ending in function words or invalid <2-token noise fragments,
        normalizes colloquial speech via ``src.search.query_normalizer``, and caps at
        ``search.max_queries`` (default 24).
        """
        norm_cfg = load_rubric_phrase_map()
        search_cfg = get_chromadb_config().get("search", {}) or {}
        max_queries = int(search_cfg.get("max_queries", 24))

        def _prep(items: List[str]) -> List[str]:
            out: List[str] = []
            for raw in items:
                if not is_valid_query_span(raw, norm_cfg):
                    continue
                norm = normalize_query_phrase(raw, norm_cfg)
                if norm and norm not in out:
                    out.append(norm)
            return out

        locs = _prep(self.location)
        sens_list = _prep(self.sensation)
        loc = " ".join(locs)
        sens = " ".join(sens_list)
        aggs = _prep(self.modality_agg)
        amels = _prep(self.modality_amel)
        times = _prep(self.temporal)
        mentals = _prep(self.mental)
        concs = _prep(self.concomitant)

        mental_queries: List[str] = []
        modality_mental_queries: List[str] = []
        time_linked_queries: List[str] = []
        physical_queries: List[str] = []

        # 1. Mental (highest repertorization priority)
        for m in mentals:
            mental_queries.append(f"mind {m}")

        # 2. Modality-linked mental
        for m in mentals:
            for a in aggs:
                modality_mental_queries.append(f"mind {m} worse from {a}")
            for b in amels:
                modality_mental_queries.append(f"mind {m} better from {b}")

        # 3. Time-linked (mental + physical temporal)
        for t in times:
            if loc or sens:
                time_linked_queries.append(f"{loc} {sens} {t}".strip())
            else:
                time_linked_queries.append(t)
        for m in mentals:
            for t in times:
                time_linked_queries.append(f"mind {m} {t}")

        # 4. Physical (location + sensation + physical modalities + concomitants)
        if loc and sens:
            physical_queries.append(f"{loc} {sens}".strip())
        elif loc:
            physical_queries.append(loc)
        elif sens:
            physical_queries.append(sens)

        for a in aggs:
            q = f"{loc} {sens} worse from {a}".strip() if (loc or sens) else f"worse from {a}"
            physical_queries.append(q)

        for b in amels:
            q = f"{loc} {sens} better from {b}".strip() if (loc or sens) else f"better from {b}"
            physical_queries.append(q)

        for c in concs:
            q = f"{loc} with {c}".strip() if loc else c
            physical_queries.append(q)

        ordered_candidates = mental_queries + modality_mental_queries + time_linked_queries + physical_queries

        if not ordered_candidates and self.chief_complaint:
            cc_norm = normalize_query_phrase(self.chief_complaint, norm_cfg)
            if cc_norm:
                ordered_candidates.append(cc_norm)

        # Deduplicate while preserving priority order and enforce max_queries cap
        seen: set[str] = set()
        unique_queries: List[str] = []
        for q in ordered_candidates:
            cleaned = " ".join(q.split())
            if not cleaned:
                continue
            key = cleaned.lower()
            if key not in seen:
                seen.add(key)
                unique_queries.append(cleaned)
                if len(unique_queries) >= max_queries:
                    break

        return unique_queries
