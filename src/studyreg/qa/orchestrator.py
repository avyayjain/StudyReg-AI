"""Bounded, authorization-enforced multi-regulation cross-reference orchestrator."""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date

from sqlalchemy.orm import Session

from studyreg.crossref import (
    CrossReferenceExtractor,
    CrossReferenceResolver,
    ExtractedCrossReference,
)
from studyreg.qa.evidence import detect_evidence_conflict
from studyreg.retrieval.base import RetrieverProvider
from studyreg.retrieval.schemas import HybridRetrievalResult, RerankedCandidate
from studyreg.retrieval.scope import build_retrieval_scope
from studyreg.security.authorization import AuthorizationPolicy
from studyreg.security.principals import AuthenticatedPrincipal


@dataclass(frozen=True, slots=True)
class OrchestratorConfig:
    """Explicit bounds for deterministic multi-regulation cross-reference traversal."""

    max_hops: int = 2
    max_references_per_hop: int = 5
    max_graph_nodes: int = 15
    max_retrieved_chunks: int = 6
    timeout_seconds: float = 15.0

    def __post_init__(self) -> None:
        if self.max_hops < 0 or self.max_hops > 4:
            raise ValueError("max_hops must be between 0 and 4.")
        if self.max_references_per_hop < 1 or self.max_references_per_hop > 20:
            raise ValueError("max_references_per_hop must be between 1 and 20.")
        if self.max_graph_nodes < 1 or self.max_graph_nodes > 50:
            raise ValueError("max_graph_nodes must be between 1 and 50.")
        if self.max_retrieved_chunks < 1:
            raise ValueError("max_retrieved_chunks must be at least 1.")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")


@dataclass(frozen=True, slots=True)
class OrchestratedRetrievalResult:
    """Combined retrieval result plus bounded multi-regulation traversal metadata."""

    retrieval: HybridRetrievalResult
    multi_regulation_used: bool
    regulations_consulted_count: int
    cross_reference_hops: int
    unresolved_references: tuple[str, ...]
    inaccessible_references: tuple[str, ...]
    conflicting_provisions: bool
    conflict_detail: str | None


class CrossReferenceOrchestrator:
    """Deterministic, bounded state-machine orchestrator for multi-regulation retrieval."""

    def __init__(
        self,
        *,
        retriever: RetrieverProvider,
        extractor: CrossReferenceExtractor | None = None,
        resolver: CrossReferenceResolver | None = None,
        config: OrchestratorConfig | None = None,
    ) -> None:
        self._retriever = retriever
        self._extractor = extractor or CrossReferenceExtractor()
        self._resolver = resolver or CrossReferenceResolver()
        self._config = config or OrchestratorConfig()

    def run(
        self,
        session: Session,
        *,
        principal: AuthenticatedPrincipal,
        study_program_id: uuid.UUID,
        institution_id: uuid.UUID,
        question: str,
        query_vector: Sequence[float],
        regulation_version_id: uuid.UUID | None = None,
        effective_on: date | None = None,
        policy: AuthorizationPolicy | None = None,
    ) -> OrchestratedRetrievalResult:
        started_at = time.monotonic()

        # Step 1: Resolve initial authorized scope and retrieve initial evidence
        base_scope = build_retrieval_scope(
            principal,
            session=session,
            study_program_id=study_program_id,
            institution_id=institution_id,
            regulation_version_id=regulation_version_id,
            effective_on=effective_on,
            policy=policy,
        )
        initial_retrieval = self._retriever.retrieve(
            session,
            query=question,
            query_vector=query_vector,
            scope=base_scope,
        )

        combined_by_chunk_id: dict[uuid.UUID, RerankedCandidate] = {
            c.chunk_id: c for c in initial_retrieval.candidates
        }
        frontier_candidates: list[RerankedCandidate] = list(initial_retrieval.candidates)
        visited_versions: set[uuid.UUID] = {
            c.regulation_version_id for c in initial_retrieval.candidates
        }
        if regulation_version_id is not None:
            visited_versions.add(regulation_version_id)
        consulted_regulations: set[uuid.UUID] = {
            c.regulation_id for c in initial_retrieval.candidates
        }

        unresolved_refs: list[str] = []
        inaccessible_refs: list[str] = []
        seen_unresolved: set[str] = set()
        seen_inaccessible: set[str] = set()
        amendment_cues: list[str] = []
        hops_executed = 0

        # Step 2: Bounded cross-reference expansion
        for hop in range(1, self._config.max_hops + 1):
            if not frontier_candidates:
                break
            if len(visited_versions) >= self._config.max_graph_nodes:
                break
            if (time.monotonic() - started_at) >= self._config.timeout_seconds:
                break

            extracted_all: list[ExtractedCrossReference] = []
            for cand in frontier_candidates:
                extracted_all.extend(
                    self._extractor.extract_from_text(
                        cand.content,
                        source_document_id=cand.source_document_id,
                        source_regulation_id=cand.regulation_id,
                        source_regulation_version_id=cand.regulation_version_id,
                        source_page_number=cand.page_start,
                        source_section_id=cand.section_id,
                    )
                )

            if not extracted_all:
                break

            resolved_refs = self._resolver.resolve(
                session,
                institution_id=institution_id,
                references=extracted_all,
            )

            next_frontier: list[RerankedCandidate] = []
            refs_this_hop = 0

            for ref in resolved_refs:
                if refs_this_hop >= self._config.max_references_per_hop:
                    break
                if len(visited_versions) >= self._config.max_graph_nodes:
                    break
                if (time.monotonic() - started_at) >= self._config.timeout_seconds:
                    break

                if ref.relationship_type in ("AMENDS", "SUPERSEDES", "REPEALS"):
                    amendment_cues.append(f"{ref.relationship_type}: {ref.referenced_text}")

                if ref.resolution_status in ("unresolved", "ambiguous"):
                    label = f"{ref.referenced_text} ({ref.resolution_status})"
                    if label not in seen_unresolved:
                        seen_unresolved.add(label)
                        unresolved_refs.append(label)
                    continue

                target_ver_id = ref.target_regulation_version_id
                if target_ver_id is None or target_ver_id in visited_versions:
                    continue

                refs_this_hop += 1
                visited_versions.add(target_ver_id)

                # Mandatory per-hop authorization, applicability, and effective-date scope
                hop_scope = build_retrieval_scope(
                    principal,
                    session=session,
                    study_program_id=study_program_id,
                    institution_id=institution_id,
                    regulation_version_id=target_ver_id,
                    effective_on=effective_on,
                    policy=policy,
                )
                hop_query = f"{question} {ref.normalized_identifier}".strip()
                hop_result = self._retriever.retrieve(
                    session,
                    query=hop_query,
                    query_vector=query_vector,
                    scope=hop_scope,
                )
                if not hop_result.candidates:
                    label = f"{ref.referenced_text} (inaccessible_or_inapplicable)"
                    if label not in seen_inaccessible:
                        seen_inaccessible.add(label)
                        inaccessible_refs.append(label)
                    continue

                for hop_cand in hop_result.candidates:
                    consulted_regulations.add(hop_cand.regulation_id)
                    if hop_cand.chunk_id not in combined_by_chunk_id:
                        combined_by_chunk_id[hop_cand.chunk_id] = hop_cand
                        next_frontier.append(hop_cand)

            if next_frontier:
                hops_executed = hop
                frontier_candidates = next_frontier
            else:
                if refs_this_hop > 0:
                    hops_executed = hop
                break

        # Deterministic ranking & bounded chunk selection
        ordered_candidates = sorted(
            combined_by_chunk_id.values(),
            key=lambda c: (
                -(c.rerank_score if c.rerank_score is not None else c.rrf_score),
                str(c.chunk_id),
            ),
        )[: self._config.max_retrieved_chunks]

        # Re-index ranks deterministically
        reranked_candidates = tuple(
            replace(c, rank=idx) for idx, c in enumerate(ordered_candidates, start=1)
        )

        has_numeric_conflict, numeric_detail = detect_evidence_conflict(reranked_candidates)
        conflicting_provisions = has_numeric_conflict
        conflict_detail = numeric_detail
        if not conflicting_provisions and len(consulted_regulations) > 1 and amendment_cues:
            conflict_detail = (
                "Multiple regulations consulted with explicit amendment/supersession cues: "
                + "; ".join(amendment_cues[:3])
            )

        combined_retrieval = HybridRetrievalResult(
            candidates=reranked_candidates,
            reranked=initial_retrieval.reranked,
            fallback_reason=initial_retrieval.fallback_reason,
            reranker_provider=initial_retrieval.reranker_provider,
            reranker_model=initial_retrieval.reranker_model,
            bm25_candidate_count=initial_retrieval.bm25_candidate_count,
            vector_candidate_count=initial_retrieval.vector_candidate_count,
            rrf_candidate_count=len(combined_by_chunk_id),
        )
        return OrchestratedRetrievalResult(
            retrieval=combined_retrieval,
            multi_regulation_used=len(consulted_regulations) > 1,
            regulations_consulted_count=len(consulted_regulations),
            cross_reference_hops=hops_executed,
            unresolved_references=tuple(unresolved_refs),
            inaccessible_references=tuple(inaccessible_refs),
            conflicting_provisions=conflicting_provisions,
            conflict_detail=conflict_detail,
        )
