"""Two-Stage Hybrid Clinical Pipeline: Biomedical Encoders + LLM Arbitrator (Week 3 Plan).

Implements Paradigm 2:
- Stage 1: High-throughput token span mining via Biomedical Encoder Ensemble (BioLinkBERT, PubMedBERT, etc.)
- Stage 2: Contextual arbitration, negation resolution, and 7-dimension JSON assembly via Fine-Tuned LLM Arbitrator.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Union

from src.config import get_inference_config, get_project_root
from src.models.ensemble import EnsembleNER
from src.models.llm_dataset import CANONICAL_DIMENSIONS, clean_llm_json_response
from src.models.postprocess import postprocess_extraction
from src.models.resolver import SymptomProfile, SymptomResolver
from src.pipeline.orchestrator import PatientReport, PipelineOrchestrator
from src.search.embedder import RubricEmbedder
from src.search.ranker import RemedyRanker
from src.search.vector_store import RubricVectorStore

logger = logging.getLogger("hybrid_pipeline")


@dataclass
class HybridArbitrationResult:
    """Detailed trace of two-stage hybrid extraction and arbitration."""

    raw_candidate_entities: List[Dict[str, Any]]
    unanimous_entities: List[Dict[str, Any]]
    contested_entities: List[Dict[str, Any]]
    arbitrated_profile: Dict[str, List[str]]
    negated_entities: List[str] = field(default_factory=list)
    arbitration_mode: str = "llm"  # "llm" or "heuristic_fallback"
    final_entities: List[Dict[str, Any]] = field(default_factory=list)


class HybridPipelineOrchestrator:
    """Coordinates Paradigm 2 two-stage repertorization: Encoders + LLM Arbitrator."""

    def __init__(
        self,
        ensemble: Optional[EnsembleNER] = None,
        llm_model_path: Optional[Union[str, Path]] = None,
        vector_store: Optional[RubricVectorStore] = None,
        ranker: Optional[RemedyRanker] = None,
        mock_mode: bool = False,
    ) -> None:
        """Initialize Hybrid Pipeline.

        Args:
            ensemble: Initialized EnsembleNER instance.
            llm_model_path: Path to fine-tuned LLM adapter (e.g. data/models/qwen_homeoQLoRA).
            vector_store: ChromaDB vector store over Kent's Repertory rubrics.
            ranker: Classical Kentian remedy ranker.
            mock_mode: If True, uses deterministic rule-based mock arbitration.
        """
        self.mock_mode = mock_mode
        self.root = get_project_root()

        # 1. Stage 1: Encoder Ensemble
        self.ensemble = ensemble or EnsembleNER(mock_mode=mock_mode)

        # 2. Stage 2: Local LLM Arbitrator or Fallback Resolver
        self.llm_model_path = Path(llm_model_path or (self.root / "data" / "models" / "qwen_homeoQLoRA"))
        self.fallback_resolver = SymptomResolver(mock_mode=mock_mode)

        # 3. Downstream Vector Store and Ranker
        if vector_store is not None:
            self.vector_store = vector_store
        else:
            embedder = RubricEmbedder(mock_mode=mock_mode)
            self.vector_store = RubricVectorStore(embedder=embedder, in_memory=mock_mode)
        self.ranker = ranker or RemedyRanker()
        self._case_orchestrator: Optional[PipelineOrchestrator] = None

    def arbitrate_candidates(
        self,
        narrative: str,
        candidates: List[Dict[str, Any]],
    ) -> HybridArbitrationResult:
        """Stage 2: Reconcile candidate spans via live LLM resolver when online, else clause consensus.

        Args:
            narrative: Raw clinical dialogue or narrative.
            candidates: List of entity dictionaries mined by the encoder ensemble.

        Returns:
            HybridArbitrationResult containing separated unanimous/contested spans and final profile.
        """
        unanimous: List[Dict[str, Any]] = []
        contested: List[Dict[str, Any]] = []

        for c in candidates:
            if c.get("is_unanimous", False):
                unanimous.append(c)
            else:
                contested.append(c)

        profile: Dict[str, List[str]] = {dim: [] for dim in CANONICAL_DIMENSIONS}
        negated_list: List[str] = []

        # Attempt live LLM arbitration when enabled and reachable
        if not self.mock_mode and self.fallback_resolver is not None:
            resolved = self.fallback_resolver.resolve(narrative, raw_entities=candidates)
            if getattr(self.fallback_resolver, "last_call_used_llm", False):
                profile["LOC"] = list(resolved.location)
                profile["SEN"] = list(resolved.sensation)
                profile["MOD_AGG"] = list(resolved.modality_agg)
                profile["MOD_AMEL"] = list(resolved.modality_amel)
                profile["CONC"] = list(resolved.concomitant)
                profile["TEMP"] = list(resolved.temporal)
                profile["MENT"] = list(resolved.mental)
                return HybridArbitrationResult(
                    raw_candidate_entities=candidates,
                    unanimous_entities=unanimous,
                    contested_entities=contested,
                    arbitrated_profile=profile,
                    negated_entities=list(resolved.negated),
                    arbitration_mode="llm",
                    final_entities=list(resolved.raw_entities),
                )

        # Clause- and offset-aware deterministic fallback arbitration via unified postprocess
        # Keep contested spans visible (contested=True) instead of silently dropping them
        min_conf_floor = float(get_inference_config().get("min_confidence", 0.38))
        for c in candidates:
            if not str(c.get("text", "")).strip():
                continue
            conf = float(c.get("confidence", 0.5))
            c["contested"] = bool(
                c.get("contested", not c.get("is_unanimous", False))
                or (conf < min_conf_floor and int(c.get("votes", 1)) < 2)
            )

        pp = postprocess_extraction(narrative, candidates, mode="arbitrate")
        profile = pp.to_label_dict()
        negated_list = pp.negated

        return HybridArbitrationResult(
            raw_candidate_entities=candidates,
            unanimous_entities=unanimous,
            contested_entities=contested,
            arbitrated_profile=profile,
            negated_entities=negated_list,
            arbitration_mode="mock" if self.mock_mode else "heuristic_consensus",
            final_entities=list(pp.active_entities),
        )

    def extract_profile(
        self,
        transcript: str,
        section_id: Optional[int] = None,
    ) -> SymptomProfile:
        """Stage 1 + Stage 2: Mine candidate entities and arbitrate 7-dim profile without vector search or ranking.

        Args:
            transcript: Patient symptom description or dialogue transcript.
            section_id: Optional Kent chapter filter (unused in extraction, kept for parity).

        Returns:
            SymptomProfile with extracted 7-dim slots, negated items, and raw entity spans.
        """
        # Stage 1: Mine candidate entities using Encoder Ensemble with config-driven floors
        inf_cfg = get_inference_config()
        cfg_min_votes = int(inf_cfg.get("min_votes", 1))
        cfg_min_conf = float(inf_cfg.get("min_confidence", 0.38))
        repair_cfg = inf_cfg.get("span_repair", {})

        candidates = self.ensemble.extract_entities(
            transcript,
            min_votes=cfg_min_votes,
            min_confidence=(min(cfg_min_conf, 0.20) if cfg_min_votes <= 1 else cfg_min_conf),
        )
        for cand in candidates:
            conf = float(cand.get("confidence", 0.5))
            is_unanimous = bool(cand.get("is_unanimous", False))
            cand["contested"] = bool(not is_unanimous or (conf < cfg_min_conf and int(cand.get("votes", 1)) < 2))
        candidates = postprocess_extraction(
            transcript,
            candidates,
            mode="hybrid",
            repair_config=repair_cfg,
            filter_negation=False,
        ).entities

        # Stage 2: Contextual Arbitration and Negation Filtering
        arbitration = self.arbitrate_candidates(transcript, candidates)
        profile_dict = arbitration.arbitrated_profile

        ext_mode = "mock" if self.mock_mode else arbitration.arbitration_mode
        if ext_mode == "heuristic_consensus":
            ens_is_real = bool(
                not getattr(self.ensemble, "mock_mode", True)
                and any(not getattr(m, "mock_mode", True) for m in getattr(self.ensemble, "models", {}).values())
            )
            ext_mode = "encoder_only" if ens_is_real else "heuristic_fallback"

        return SymptomProfile(
            chief_complaint=transcript[:100],
            location=profile_dict.get("LOC", []),
            sensation=profile_dict.get("SEN", []),
            modality_agg=profile_dict.get("MOD_AGG", []),
            modality_amel=profile_dict.get("MOD_AMEL", []),
            concomitant=profile_dict.get("CONC", []),
            temporal=profile_dict.get("TEMP", []),
            mental=profile_dict.get("MENT", []),
            negated=arbitration.negated_entities,
            raw_entities=arbitration.final_entities or candidates,
            extraction_mode=ext_mode,
        )

    def extract_profile_from_audio(
        self,
        audio_input: Union[str, Path, bytes, BinaryIO],
        transcriber: Optional[Any] = None,
        section_id: Optional[int] = None,
        initial_prompt: Optional[str] = None,
    ) -> Any:
        """Transcribe audio locally and extract 7 dimensions via Hybrid Ensemble + Arbitrator."""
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
        """Execute end-to-end Hybrid repertorization (Paradigm 2)."""
        pid = patient_id or "PT-HYBRID"

        # Stage 1 & 2: Extract profile
        symptom_profile = self.extract_profile(transcript, section_id=section_id)
        profile_dict = {
            "LOC": symptom_profile.location,
            "SEN": symptom_profile.sensation,
            "MOD_AGG": symptom_profile.modality_agg,
            "MOD_AMEL": symptom_profile.modality_amel,
            "CONC": symptom_profile.concomitant,
            "TEMP": symptom_profile.temporal,
            "MENT": symptom_profile.mental,
        }
        candidates = symptom_profile.raw_entities

        search_queries = symptom_profile.get_search_queries()
        if not search_queries:
            search_queries = [transcript[:120]]

        # Stage 3: Downstream Vector Search over 74,513 Kent Rubrics
        matched_rubrics_dict: Dict[Any, Dict[str, Any]] = {}

        for query in search_queries:
            results = self.vector_store.query(query, top_k=top_rubrics_per_query, section_id=section_id)
            for r in results:
                rid = r.get("rubric_id") if r.get("rubric_id") is not None else r.get("id")
                if rid is None:
                    continue
                if rid not in matched_rubrics_dict:
                    matched_rubrics_dict[rid] = r
                elif float(r.get("similarity", 0.0)) > float(matched_rubrics_dict[rid].get("similarity", 0.0)):
                    matched_rubrics_dict[rid] = r

        matched_rubrics = sorted(
            matched_rubrics_dict.values(),
            key=lambda x: float(x.get("similarity", 0.0)),
            reverse=True,
        )

        # Stage 4: Kentian Classical Remedy Ranking
        ranked_remedies = self.ranker.rank(matched_rubrics, top_n=top_remedies)
        top_ranked = ranked_remedies[:top_remedies]

        # Expose both canonical lowercase keys (used by report_generator) and uppercase aliases
        merged_dimensions = symptom_profile.to_dict()
        merged_dimensions.update(profile_dict)

        return PatientReport(
            patient_id=pid,
            transcript=transcript,
            dimensions=merged_dimensions,
            matched_rubrics=matched_rubrics,
            ranked_remedies=top_ranked,
            search_queries=search_queries,
            entities=candidates,
        )

    def repertorize_case(
        self,
        case: Any,
        top_rubrics_per_query: int = 3,
        top_remedies: int = 20,
    ) -> PatientReport:
        """Repertorize a typed ClinicalCase using dense vector retrieval and classical ranker."""
        if self._case_orchestrator is None:
            self._case_orchestrator = PipelineOrchestrator(
                ner=None,
                vector_store=self.vector_store,
                ranker=self.ranker,
                mock_mode=self.mock_mode,
            )
        return self._case_orchestrator.repertorize_case(
            case,
            top_rubrics_per_query=top_rubrics_per_query,
            top_remedies=top_remedies,
        )
