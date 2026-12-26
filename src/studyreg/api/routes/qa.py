"""Protected program-scoped cited Q&A endpoint."""

from __future__ import annotations

import threading
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from studyreg.api.dependencies import (
    get_authorization_policy,
    get_current_human_principal,
    get_request_settings,
    get_study_program_repository,
    map_authorization_error_to_response,
)
from studyreg.api.rate_limit import InMemoryRateLimiter, enforce_rate_limit
from studyreg.config import Settings
from studyreg.db import get_db_session
from studyreg.providers import create_embedding_provider, create_llm_client
from studyreg.providers.exceptions import ProviderError
from studyreg.qa import (
    AnswerGenerationProvider,
    EvidenceContextBuilder,
    LLMAnswerGenerationProvider,
    MockAnswerGenerationProvider,
    QuestionAnsweringService,
)
from studyreg.qa.cache import ExactAnswerCache
from studyreg.repositories import StudyProgramRepository
from studyreg.retrieval import create_hybrid_retriever
from studyreg.schemas.qa import QACitationResponse, QARequest, QAResponse
from studyreg.security import AuthorizationError, AuthorizationPolicy, HumanPrincipal

router = APIRouter(prefix="/api/v1/programs", tags=["qa"])
_QA_SERVICE_LOCK = threading.Lock()
_QA_RATE_LIMITER = InMemoryRateLimiter(max_requests=60, window_seconds=60.0)


def get_qa_service(
    request: Request,
    settings: Annotated[Settings, Depends(get_request_settings)],
) -> QuestionAnsweringService:
    """Resolve QuestionAnsweringService from app.state or construct once per app instance."""
    override = getattr(request.app.state, "qa_service", None)
    if override is not None:
        return override

    with _QA_SERVICE_LOCK:
        cached = getattr(request.app.state, "qa_service", None)
        if cached is not None:
            return cached

        embedding_provider = create_embedding_provider(settings)
        retriever = create_hybrid_retriever(settings)

        answer_provider: AnswerGenerationProvider | None = None
        if settings.LLM_PROVIDER == "mock":
            answer_provider = MockAnswerGenerationProvider(model_id=settings.LLM_MODEL)
        else:
            try:
                llm_client = create_llm_client(settings)
                answer_provider = LLMAnswerGenerationProvider(llm_client)
            except ProviderError:
                answer_provider = None

        service = QuestionAnsweringService(
            embedding_provider=embedding_provider,
            retriever=retriever,
            answer_provider=answer_provider,
            evidence_builder=EvidenceContextBuilder(max_chunks=settings.FINAL_CONTEXT_TOP_K),
            answer_cache=ExactAnswerCache(max_entries=256, ttl_seconds=86400.0),
            generation_timeout_seconds=settings.LLM_TIMEOUT_SECONDS,
        )
        request.app.state.qa_service = service
        return service


@router.post(
    "/{program_id}/qa",
    response_model=QAResponse,
    summary="Answer a regulation question with verified citations or safe abstention",
)
def ask_program_question(
    program_id: uuid.UUID,
    payload: QARequest,
    request: Request,
    principal: Annotated[HumanPrincipal, Depends(get_current_human_principal)],
    policy: Annotated[AuthorizationPolicy, Depends(get_authorization_policy)],
    session: Annotated[Session, Depends(get_db_session)],
    program_repo: Annotated[StudyProgramRepository, Depends(get_study_program_repository)],
    qa_service: Annotated[QuestionAnsweringService, Depends(get_qa_service)],
) -> QAResponse | JSONResponse:
    """Execute authorized, evidence-grounded Q&A for a single study program."""
    enforce_rate_limit(
        _QA_RATE_LIMITER,
        request,
        user_id=str(principal.user_id),
        bucket="qa",
    )
    try:
        policy.require_program_access(
            principal,
            study_program_id=program_id,
            allow_public_only=False,
        )
    except AuthorizationError as exc:
        return map_authorization_error_to_response(exc)

    program = program_repo.get_by_id(session, program_id)
    if program is None or (not program.is_active and not principal.is_platform_admin):
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Study program was not found.", "error_code": "PROGRAM_NOT_FOUND"},
        )

    result = qa_service.answer_question(
        session,
        principal=principal,
        study_program_id=program.id,
        institution_id=program.institution_id,
        question=payload.question,
        regulation_version_id=payload.regulation_version_id,
        effective_on=payload.effective_on,
        policy=policy,
    )
    return QAResponse(
        status=result.status,
        abstained=result.abstained,
        abstention_reason=result.abstention_reason,
        answer=result.answer,
        citations=[
            QACitationResponse(
                chunk_id=c.chunk_id,
                source_document_id=c.source_document_id,
                regulation_id=c.regulation_id,
                regulation_version_id=c.regulation_version_id,
                section_id=c.section_id,
                page_start=c.page_start,
                page_end=c.page_end,
                language=c.language,
                excerpt=c.excerpt,
                rrf_score=c.rrf_score,
                rerank_score=c.rerank_score,
            )
            for c in result.citations
        ],
        reranked=result.reranked,
        retrieval_fallback_reason=result.retrieval_fallback_reason,
        provider_id=result.provider_id,
        model_id=result.model_id,
        multi_regulation_used=result.multi_regulation_used,
        regulations_consulted_count=result.regulations_consulted_count,
        cross_reference_hops=result.cross_reference_hops,
        unresolved_references=list(result.unresolved_references),
        inaccessible_references=list(result.inaccessible_references),
        conflicting_provisions=result.conflicting_provisions,
        conflict_detail=result.conflict_detail,
    )
