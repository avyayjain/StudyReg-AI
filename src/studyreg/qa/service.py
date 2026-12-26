"""Evidence-grounded Q&A service with strict provenance and safe abstention."""

from __future__ import annotations

import logging
import uuid
from datetime import date

from sqlalchemy.orm import Session

from studyreg.metrics import metrics
from studyreg.models.validators import sanitize_error_message
from studyreg.providers.embeddings.base import EmbeddingProvider
from studyreg.providers.exceptions import ProviderError
from studyreg.qa.cache import ExactAnswerCache, build_answer_cache_key
from studyreg.qa.evidence import EvidenceContextBuilder
from studyreg.qa.orchestrator import CrossReferenceOrchestrator, OrchestratorConfig
from studyreg.qa.provider import PROMPT_VERSION, AnswerGenerationProvider
from studyreg.qa.schemas import AbstentionReason, EvidenceItem, QACitation, QAResult
from studyreg.retrieval.base import RetrieverProvider
from studyreg.security.authorization import AuthorizationPolicy
from studyreg.security.pii import scrub_pii
from studyreg.security.principals import AuthenticatedPrincipal

logger = logging.getLogger(__name__)

_ABSTENTION_MESSAGES: dict[AbstentionReason, str] = {
    "insufficient_evidence": (
        "I cannot answer this question reliably because the retrieved regulation excerpts "
        "do not contain sufficient supporting evidence."
    ),
    "conflicting_evidence": (
        "I cannot provide a single definitive answer because the retrieved regulation excerpts "
        "contain conflicting provisions."
    ),
    "retrieval_failed": (
        "I cannot answer right now because regulation retrieval is currently unavailable."
    ),
    "generation_unavailable": (
        "I cannot answer right now because the answer generation service is unavailable."
    ),
    "malformed_provider_output": (
        "I cannot answer reliably because the generated response failed structural validation."
    ),
    "ungrounded_generation": (
        "I cannot provide an answer because the generated response lacked valid, verifiable "
        "citations from the retrieved regulation excerpts."
    ),
}


def _safe_error_detail(exc: BaseException) -> str:
    raw = f"{type(exc).__name__}: {exc}"
    cleaned = sanitize_error_message(raw, max_length=240) or type(exc).__name__
    return scrub_pii(cleaned) or type(exc).__name__


def _build_citation(item: EvidenceItem) -> QACitation:
    return QACitation(
        chunk_id=item.chunk_id,
        source_document_id=item.source_document_id,
        regulation_id=item.regulation_id,
        regulation_version_id=item.regulation_version_id,
        section_id=item.section_id,
        page_start=item.page_start,
        page_end=item.page_end,
        language=item.language,
        excerpt=item.sanitized_context_text,
        rrf_score=item.rrf_score,
        rerank_score=item.rerank_score,
    )


class QuestionAnsweringService:
    """Orchestrates authorized scoped retrieval, evidence building, generation, and abstention."""

    def __init__(
        self,
        *,
        embedding_provider: EmbeddingProvider,
        retriever: RetrieverProvider,
        answer_provider: AnswerGenerationProvider | None,
        evidence_builder: EvidenceContextBuilder | None = None,
        orchestrator: CrossReferenceOrchestrator | None = None,
        answer_cache: ExactAnswerCache | None = None,
        generation_timeout_seconds: float = 30.0,
    ) -> None:
        self._embedding_provider = embedding_provider
        self._retriever = retriever
        self._answer_provider = answer_provider
        self._evidence_builder = evidence_builder or EvidenceContextBuilder()
        self._orchestrator = orchestrator or CrossReferenceOrchestrator(
            retriever=retriever,
            config=OrchestratorConfig(max_retrieved_chunks=self._evidence_builder.max_chunks),
        )
        self._answer_cache = answer_cache
        self._generation_timeout_seconds = generation_timeout_seconds

    def _abstain(
        self,
        reason: AbstentionReason,
        *,
        reranked: bool = False,
        retrieval_fallback_reason: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
        multi_regulation_used: bool = False,
        regulations_consulted_count: int = 0,
        cross_reference_hops: int = 0,
        unresolved_references: tuple[str, ...] = (),
        inaccessible_references: tuple[str, ...] = (),
        conflicting_provisions: bool = False,
        conflict_detail: str | None = None,
    ) -> QAResult:
        return QAResult(
            status="abstained",
            abstained=True,
            answer=_ABSTENTION_MESSAGES[reason],
            citations=(),
            abstention_reason=reason,
            reranked=reranked,
            retrieval_fallback_reason=retrieval_fallback_reason,
            provider_id=provider_id,
            model_id=model_id,
            multi_regulation_used=multi_regulation_used,
            regulations_consulted_count=regulations_consulted_count,
            cross_reference_hops=cross_reference_hops,
            unresolved_references=unresolved_references,
            inaccessible_references=inaccessible_references,
            conflicting_provisions=conflicting_provisions,
            conflict_detail=conflict_detail,
        )

    def answer_question(
        self,
        session: Session,
        *,
        principal: AuthenticatedPrincipal,
        study_program_id: uuid.UUID,
        institution_id: uuid.UUID,
        question: str,
        regulation_version_id: uuid.UUID | None = None,
        effective_on: date | None = None,
        policy: AuthorizationPolicy | None = None,
    ) -> QAResult:
        normalized_question = question.strip()
        if not normalized_question:
            return self._abstain("insufficient_evidence")

        try:
            embedding_result = self._embedding_provider.embed_query(normalized_question)
            orchestrated = self._orchestrator.run(
                session,
                principal=principal,
                study_program_id=study_program_id,
                institution_id=institution_id,
                question=normalized_question,
                query_vector=embedding_result.vector,
                regulation_version_id=regulation_version_id,
                effective_on=effective_on,
                policy=policy,
            )
            retrieval_result = orchestrated.retrieval
        except Exception as exc:
            logger.warning(
                "Q&A retrieval stage failed; abstaining safely (detail=%s).",
                _safe_error_detail(exc),
            )
            return self._abstain("retrieval_failed")

        multi_meta: dict[str, object] = {
            "multi_regulation_used": orchestrated.multi_regulation_used,
            "regulations_consulted_count": orchestrated.regulations_consulted_count,
            "cross_reference_hops": orchestrated.cross_reference_hops,
            "unresolved_references": orchestrated.unresolved_references,
            "inaccessible_references": orchestrated.inaccessible_references,
            "conflicting_provisions": orchestrated.conflicting_provisions,
            "conflict_detail": orchestrated.conflict_detail,
        }

        bundle = self._evidence_builder.build(retrieval_result)
        if not bundle.items:
            return self._abstain(
                "insufficient_evidence",
                reranked=bundle.reranked,
                retrieval_fallback_reason=bundle.retrieval_fallback_reason,
                **multi_meta,  # type: ignore[arg-type]
            )

        if bundle.has_conflict or orchestrated.conflicting_provisions:
            logger.warning(
                "Q&A abstaining due to conflicting retrieved evidence (program=%s).",
                study_program_id,
            )
            return self._abstain(
                "conflicting_evidence",
                reranked=bundle.reranked,
                retrieval_fallback_reason=bundle.retrieval_fallback_reason,
                multi_regulation_used=orchestrated.multi_regulation_used,
                regulations_consulted_count=orchestrated.regulations_consulted_count,
                cross_reference_hops=orchestrated.cross_reference_hops,
                unresolved_references=orchestrated.unresolved_references,
                inaccessible_references=orchestrated.inaccessible_references,
                conflicting_provisions=True,
                conflict_detail=orchestrated.conflict_detail or bundle.conflict_detail,
            )

        if self._answer_provider is None:
            logger.warning("Q&A answer generation provider unavailable; abstaining safely.")
            return self._abstain(
                "generation_unavailable",
                reranked=bundle.reranked,
                retrieval_fallback_reason=bundle.retrieval_fallback_reason,
                **multi_meta,  # type: ignore[arg-type]
            )

        provider_id = self._answer_provider.provider_id
        model_id = self._answer_provider.model_id
        evidence_ids = {item.chunk_id for item in bundle.items}
        cache_key: str | None = None
        if self._answer_cache is not None:
            try:
                cache_key = build_answer_cache_key(
                    question=normalized_question,
                    institution_id=institution_id,
                    study_program_id=study_program_id,
                    regulation_version_id=regulation_version_id,
                    effective_on=effective_on,
                    evidence=bundle.items,
                    prompt_version=PROMPT_VERSION,
                    provider_id=provider_id,
                    model_id=model_id,
                )
                cached = self._answer_cache.get(cache_key, valid_chunk_ids=evidence_ids)
                if cached is not None:
                    metrics.increment("qa_cache_hits")
                    return cached
                metrics.increment("qa_cache_misses")
            except Exception as exc:
                logger.warning(
                    "Answer cache lookup failed; falling back to generation (detail=%s).",
                    _safe_error_detail(exc),
                )
                cache_key = None

        try:
            draft = self._answer_provider.generate_answer(
                question=normalized_question,
                evidence=bundle.items,
                timeout_seconds=self._generation_timeout_seconds,
            )
        except ProviderError as exc:
            reason: AbstentionReason = (
                "malformed_provider_output"
                if exc.error_code == "MALFORMED_QA_OUTPUT"
                else "generation_unavailable"
            )
            if reason == "malformed_provider_output":
                metrics.increment("qa_malformed_outputs")
            metrics.increment("qa_abstentions")
            logger.warning(
                "Q&A generation failed; abstaining safely (provider=%s, detail=%s).",
                provider_id,
                _safe_error_detail(exc),
            )
            return self._abstain(
                reason,
                reranked=bundle.reranked,
                retrieval_fallback_reason=bundle.retrieval_fallback_reason,
                provider_id=provider_id,
                model_id=model_id,
            )
        except Exception as exc:
            logger.warning(
                "Q&A generation raised unexpected error; abstaining safely "
                "(provider=%s, detail=%s).",
                provider_id,
                _safe_error_detail(exc),
            )
            return self._abstain(
                "generation_unavailable",
                reranked=bundle.reranked,
                retrieval_fallback_reason=bundle.retrieval_fallback_reason,
                provider_id=provider_id,
                model_id=model_id,
            )

        if draft.status == "abstained":
            return self._abstain(
                "insufficient_evidence",
                reranked=bundle.reranked,
                retrieval_fallback_reason=bundle.retrieval_fallback_reason,
                provider_id=draft.provider_id,
                model_id=draft.model_id,
            )

        if not draft.answer_text.strip() or not draft.cited_chunk_ids:
            logger.warning(
                "Q&A generation returned answer without citations; "
                "abstaining safely (provider=%s).",
                draft.provider_id,
            )
            return self._abstain(
                "ungrounded_generation",
                reranked=bundle.reranked,
                retrieval_fallback_reason=bundle.retrieval_fallback_reason,
                provider_id=draft.provider_id,
                model_id=draft.model_id,
            )

        evidence_by_id = {item.chunk_id: item for item in bundle.items}
        verified_citations: list[QACitation] = []
        seen_ids: set[uuid.UUID] = set()
        for cid in draft.cited_chunk_ids:
            if cid not in evidence_by_id:
                logger.warning(
                    "Q&A generation invented unknown citation chunk_id; "
                    "abstaining safely (provider=%s).",
                    draft.provider_id,
                )
                return self._abstain(
                    "ungrounded_generation",
                    reranked=bundle.reranked,
                    retrieval_fallback_reason=bundle.retrieval_fallback_reason,
                    provider_id=draft.provider_id,
                    model_id=draft.model_id,
                )
            if cid not in seen_ids:
                seen_ids.add(cid)
                verified_citations.append(_build_citation(evidence_by_id[cid]))

        result = QAResult(
            status="answered",
            abstained=False,
            answer=draft.answer_text.strip(),
            citations=tuple(verified_citations),
            abstention_reason=None,
            reranked=bundle.reranked,
            retrieval_fallback_reason=bundle.retrieval_fallback_reason,
            provider_id=draft.provider_id,
            model_id=draft.model_id,
            multi_regulation_used=orchestrated.multi_regulation_used,
            regulations_consulted_count=orchestrated.regulations_consulted_count,
            cross_reference_hops=orchestrated.cross_reference_hops,
            unresolved_references=orchestrated.unresolved_references,
            inaccessible_references=orchestrated.inaccessible_references,
            conflicting_provisions=orchestrated.conflicting_provisions,
            conflict_detail=orchestrated.conflict_detail,
        )
        if self._answer_cache is not None and cache_key is not None:
            try:
                self._answer_cache.put(cache_key, result)
            except Exception as exc:
                logger.warning(
                    "Answer cache store failed; returning validated response (detail=%s).",
                    _safe_error_detail(exc),
                )
        return result
