"""End-to-end clinical pipeline connecting Resolver, ChromaDB, and Remedy Ranker (Phase 5)."""

from __future__ import annotations

import datetime
import logging
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, BinaryIO, Dict, List, Optional, Union
from pathlib import Path

from src.config import get_inference_config
from src.data.kent_db import KentDB
from src.models.case import ClinicalCase
from src.models.modality_rules import extract_modality_and_temporal_spans
from src.models.span_repair import filter_entities_by_confidence, repair_spans
from src.models.span_rules import (
    apply_mind_only_concomitant_rule,
    merge_modality_and_model_spans,
)
from src.models.symptom_ner import SymptomNER
from src.models.resolver import SymptomProfile, SymptomResolver
from src.pipeline.case_summarizer import CaseSummarizer
from src.pipeline.report_generator import generate_json_report, generate_markdown_report
from src.search.embedder import RubricEmbedder
from src.search.ranker import RemedyRanker
from src.search.vector_store import RubricVectorStore

logger = logging.getLogger("orchestrator")


@dataclass
class PatientReport:
    """Structured clinical report containing symptoms, rubrics, and remedies."""

    patient_id: str
    transcript: str
    dimensions: Dict[str, Any]
    matched_rubrics: List[Dict[str, Any]]
    ranked_remedies: List[Dict[str, Any]]
    search_queries: List[str] = field(default_factory=list)
    entities: List[Dict[str, Any]] = field(default_factory=list)
    clinical_summary: str = ""
    timestamp: str = field(
        default_factory=lambda: datetime.datetime.now(datetime.timezone.utc).isoformat()
    )

    def to_dict(self) -> Dict[str, Any]:
        """Convert report to dictionary."""
        return asdict(self)

    def to_json(self) -> str:
        """Convert report to formatted JSON string."""
        return generate_json_report(self.to_dict())

    def to_markdown(self) -> str:
        """Convert report to formatted clinical Markdown."""
        return generate_markdown_report(self.to_dict())


class PipelineOrchestrator:
    """Coordinates full workflow from patient transcript to final report."""

    def __init__(
        self,
        ner: Optional[SymptomNER] = None,
        resolver: Optional[SymptomResolver] = None,
        vector_store: Optional[RubricVectorStore] = None,
        ranker: Optional[RemedyRanker] = None,
        mock_mode: bool = False,
    ) -> None:
        self.mock_mode = mock_mode
        self.ner = ner or SymptomNER(mock_mode=mock_mode)
        self.resolver = resolver or SymptomResolver(mock_mode=mock_mode)

        if vector_store:
            self.vector_store = vector_store
        else:
            embedder = RubricEmbedder(mock_mode=mock_mode)
            self.vector_store = RubricVectorStore(embedder=embedder)

        self.ranker = ranker or RemedyRanker()
        self.summarizer = CaseSummarizer()

    def extract_profile(
        self,
        transcript: str,
        section_id: Optional[int] = None,
    ) -> SymptomProfile:
        """Extract structured 7-dimensional clinical symptom profile without vector search or ranking.

        Args:
            transcript: Patient symptom description or dialogue transcript.
            section_id: Optional Kent chapter filter (unused in extraction, kept for parity).

        Returns:
            SymptomProfile with extracted 7-dim slots, negated items, and raw entity spans.
        """
        raw_entities: List[Dict[str, Any]] = []
        if self.ner is not None:
            try:
                raw_entities = self.ner.extract_entities(transcript)
            except Exception as err:
                logger.warning(
                    "NER extraction failed (%s), proceeding with empty entities.", err
                )
                raw_entities = []

        inf_cfg = get_inference_config()
        repair_cfg = inf_cfg.get("span_repair", {})
        repaired_entities = repair_spans(transcript, raw_entities, repair_cfg)
        filtered_entities = filter_entities_by_confidence(
            repaired_entities,
            min_confidence=float(inf_cfg.get("min_confidence", 0.38)),
            multi_vote_bypass=int(inf_cfg.get("multi_vote_bypass", 2)),
        )
        mod_entities = extract_modality_and_temporal_spans(transcript)
        merged_entities = merge_modality_and_model_spans(
            transcript, filtered_entities, mod_entities
        )
        arbitrated_entities = apply_mind_only_concomitant_rule(merged_entities)
        profile: SymptomProfile = self.resolver.resolve(
            transcript, raw_entities=arbitrated_entities
        )
        ner_is_real = self.ner is not None and not getattr(self.ner, "mock_mode", True)
        if self.mock_mode:
            profile.extraction_mode = "mock"
        elif getattr(self.resolver, "last_call_used_llm", False):
            profile.extraction_mode = "llm"
        elif ner_is_real:
            profile.extraction_mode = "encoder_only"
        else:
            profile.extraction_mode = "heuristic_fallback"
        return profile

    def extract_profile_from_audio(
        self,
        audio_input: Union[str, Path, bytes, BinaryIO],
        transcriber: Optional[Any] = None,
        section_id: Optional[int] = None,
        initial_prompt: Optional[str] = None,
    ) -> Any:
        """Transcribe local audio, normalize clinical text, and extract 7 dimensions with ASR*NER confidence."""
        from src.speech.transcriber import run_speech_extraction

        return run_speech_extraction(
            profile_extractor=self.extract_profile,
            audio_input=audio_input,
            transcriber=transcriber,
            section_id=section_id,
            initial_prompt=initial_prompt,
            mock_mode=self.mock_mode,
        )

    def process_transcript(
        self,
        transcript: str,
        patient_id: Optional[str] = None,
        top_rubrics_per_query: int = 3,
        top_remedies: int = 10,
        section_id: Optional[int] = None,
    ) -> PatientReport:
        """Execute end-to-end repertorization on transcript.

        Args:
            transcript: Patient symptom description or dialogue transcript.
            patient_id: Unique patient identifier (default auto-generated UUID).
            top_rubrics_per_query: Number of candidate rubrics to retrieve per generated query.
            top_remedies: Number of top candidate remedies to rank.
            section_id: Optional Kent chapter filter (e.g. 1 for MIND).

        Returns:
            Structured PatientReport instance.
        """
        pid = patient_id or f"PT-{uuid.uuid4().hex[:8].upper()}"

        # 1 & 2. Extract profile (NER + resolver)
        profile: SymptomProfile = self.extract_profile(
            transcript, section_id=section_id
        )
        queries = profile.get_search_queries()

        # 3. Retrieve candidate rubrics across generated queries
        matched_rubrics_dict: Dict[int, Dict[str, Any]] = {}

        for query_str in queries:
            try:
                candidates = self.vector_store.query(
                    query_text=query_str,
                    top_k=top_rubrics_per_query,
                    section_id=section_id,
                )
                for cand in candidates:
                    r_id = cand["rubric_id"]
                    if r_id not in matched_rubrics_dict:
                        matched_rubrics_dict[r_id] = cand
                    else:
                        # Keep maximum similarity score
                        if (
                            cand["similarity"]
                            > matched_rubrics_dict[r_id]["similarity"]
                        ):
                            matched_rubrics_dict[r_id] = cand
            except Exception:
                continue

        matched_rubrics = sorted(
            matched_rubrics_dict.values(),
            key=lambda x: x.get("similarity", 0.0),
            reverse=True,
        )

        # 4. Rank remedies according to classical totality
        ranked_remedies = self.ranker.rank(matched_rubrics, top_n=top_remedies)

        return PatientReport(
            patient_id=pid,
            transcript=transcript,
            dimensions=profile.to_dict(),
            matched_rubrics=matched_rubrics,
            ranked_remedies=ranked_remedies,
            search_queries=queries,
            entities=profile.raw_entities,
        )

    def repertorize_case(
        self,
        case: ClinicalCase,
        top_rubrics_per_query: int = 3,
        top_remedies: int = 20,
    ) -> PatientReport:
        """Execute clinical repertorization directly from a typed ClinicalCase object.

        Guarantees 100% data consistency: consumes case.dimensions directly,
        retrieves matching rubrics using case.get_search_queries() and case.selected_rubric_ids,
        filters out case.muted_rubric_ids, enforces case.eliminatory_rubric_ids,
        and applies case.section_id scope.
        """
        queries = case.get_search_queries()
        sec_id = case.section_id

        matched_rubrics_dict: Dict[int, Dict[str, Any]] = {}
        db = KentDB()

        # 1. Include manually selected rubrics from explorer or previous steps
        if case.selected_rubric_ids:
            for r_id in case.selected_rubric_ids:
                try:
                    r_id_int = int(r_id)
                    r_info = db.get_rubric_by_id(r_id_int)
                    if r_info:
                        matched_rubrics_dict[r_id_int] = {
                            "rubric_id": r_id_int,
                            "path": r_info.get("path", f"Rubric #{r_id_int}"),
                            "label": r_info.get("label", ""),
                            "section_id": r_info.get("section_id"),
                            "section_name": r_info.get("section_name", ""),
                            "similarity": 1.0,
                            "remedy_count": r_info.get("remedy_count", 0),
                            "matched_symptom": "Clinician Added",
                        }
                except Exception:
                    pass

        # 2. Query vector store across synthesized symptom queries
        for query_str in queries:
            try:
                candidates = self.vector_store.query(
                    query_text=query_str,
                    top_k=top_rubrics_per_query,
                    section_id=sec_id,
                )
                for cand in candidates:
                    r_id = cand["rubric_id"]
                    if r_id is None:
                        continue
                    cand["matched_symptom"] = query_str
                    if r_id not in matched_rubrics_dict:
                        matched_rubrics_dict[r_id] = cand
                    else:
                        if cand.get("similarity", 0) > matched_rubrics_dict[r_id].get(
                            "similarity", 0
                        ):
                            matched_rubrics_dict[r_id] = cand
            except Exception:
                continue

        # 3. Mark muted rubrics without dropping them from report
        muted_set = set(case.muted_rubric_ids or [])
        all_matched_rubrics = list(matched_rubrics_dict.values())
        for r in all_matched_rubrics:
            r_id = r.get("rubric_id")
            r["muted"] = r_id in muted_set

        # Sort all rubrics by similarity descending
        all_matched_rubrics.sort(key=lambda x: x.get("similarity", 0.0), reverse=True)

        active_rubrics = [r for r in all_matched_rubrics if not r.get("muted")]
        elim_rubrics = [
            i for i in (case.eliminatory_rubric_ids or []) if i not in muted_set
        ]

        # 4. Rank remedies according to case ranking_mode and active eliminatory rubrics
        ranked_remedies = self.ranker.rank(
            active_rubrics,
            top_n=top_remedies,
            ranking_mode=case.ranking_mode,
            eliminatory_rubric_ids=elim_rubrics,
        )

        # 5. Synthesize clinical case summary (Physician Brief) if not already generated
        if not getattr(case, "clinical_summary", ""):
            case.clinical_summary = self.summarizer.generate_summary(
                case, use_llm=not self.mock_mode
            )

        report = PatientReport(
            patient_id=case.case_id,
            transcript=case.transcript
            or case.chief_complaint
            or "Structured clinical intake",
            dimensions=dict(case.dimensions),
            matched_rubrics=all_matched_rubrics,
            ranked_remedies=ranked_remedies,
            search_queries=queries,
            entities=[],
            clinical_summary=getattr(case, "clinical_summary", ""),
        )
        case.report_data = report.to_dict()
        return report


def rescore_report(
    ranker: RemedyRanker,
    report: PatientReport,
    case: ClinicalCase,
    top_n: int = 20,
) -> PatientReport:
    """Rescore report when rubrics are muted or eliminatory constraints change, without vector search."""
    muted = set(case.muted_rubric_ids or [])
    for r in report.matched_rubrics:
        raw_id = r.get("rubric_id") if r.get("rubric_id") is not None else r.get("id")
        try:
            r_id = int(raw_id)
        except (ValueError, TypeError):
            r_id = raw_id
        r["muted"] = r_id in muted
    active = [r for r in report.matched_rubrics if not r.get("muted")]
    elim = [i for i in (case.eliminatory_rubric_ids or []) if i not in muted]
    report.ranked_remedies = ranker.rank(
        active,
        top_n=top_n,
        ranking_mode=case.ranking_mode,
        eliminatory_rubric_ids=elim,
    )
    if not getattr(report, "clinical_summary", "") and getattr(
        case, "clinical_summary", ""
    ):
        report.clinical_summary = getattr(case, "clinical_summary", "")
    case.report_data = report.to_dict()
    return report
