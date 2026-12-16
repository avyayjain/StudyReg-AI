"""Shared Flow A/B/C document-to-job_type invariant validation."""

from __future__ import annotations

from typing import Literal

from studyreg.models import IngestionJobType, ProcessingStatus, SourceDocument
from studyreg.worker.exceptions import InvalidJobDocumentStateError

PreconditionPhase = Literal["claim", "commit", "retry"]


def validate_job_document_preconditions(
    job_type: IngestionJobType | str,
    document: SourceDocument,
    *,
    phase: PreconditionPhase,
) -> IngestionJobType:
    """Validate explicit `job_type` against `SourceDocument` committed-corpus state."""
    resolved_type = IngestionJobType(job_type)
    committed_values = (
        document.active_ingestion_job_id,
        document.last_committed_status,
        document.active_preview_generation,
    )
    has_committed_all = all(v is not None for v in committed_values)
    has_committed_any = any(v is not None for v in committed_values)
    if has_committed_any and not has_committed_all:
        raise InvalidJobDocumentStateError(
            "SourceDocument committed-corpus pointer trio is partially populated.",
            error_code="INVALID_JOB_DOCUMENT_STATE",
        )

    doc_status = ProcessingStatus(document.processing_status)

    if resolved_type == IngestionJobType.INITIAL_INGESTION:
        if has_committed_any:
            raise InvalidJobDocumentStateError(
                "initial_ingestion cannot run on a document with a committed corpus.",
                error_code="INVALID_JOB_DOCUMENT_STATE",
            )
        allowed = (
            (ProcessingStatus.PROCESSING,)
            if phase == "commit"
            else (ProcessingStatus.PENDING, ProcessingStatus.FAILED)
        )
        if doc_status not in allowed:
            raise InvalidJobDocumentStateError(
                f"initial_ingestion rejected for document status {doc_status.value!r} in {phase}.",
                error_code="INVALID_JOB_DOCUMENT_STATE",
            )
        return resolved_type

    if resolved_type == IngestionJobType.REINGESTION:
        if not has_committed_all:
            raise InvalidJobDocumentStateError(
                "reingestion requires a previously committed document corpus.",
                error_code="INVALID_JOB_DOCUMENT_STATE",
            )
        allowed = (
            ProcessingStatus.COMPLETED,
            ProcessingStatus.PARTIAL,
            ProcessingStatus.DEGRADED,
        )
        if doc_status not in allowed:
            raise InvalidJobDocumentStateError(
                f"reingestion rejected for document status {doc_status.value!r}.",
                error_code="INVALID_JOB_DOCUMENT_STATE",
            )
        return resolved_type

    # IngestionJobType.PREVIEW_REPAIR
    if not has_committed_all:
        raise InvalidJobDocumentStateError(
            "preview_repair requires an existing committed document corpus.",
            error_code="INVALID_JOB_DOCUMENT_STATE",
        )
    if document.last_committed_status not in (
        ProcessingStatus.COMPLETED.value,
        ProcessingStatus.PARTIAL.value,
    ):
        raise InvalidJobDocumentStateError(
            "preview_repair requires last_committed_status to be 'completed' or 'partial'.",
            error_code="INVALID_JOB_DOCUMENT_STATE",
        )
    if doc_status != ProcessingStatus.DEGRADED:
        raise InvalidJobDocumentStateError(
            f"preview_repair requires document status 'degraded' (got {doc_status.value!r}).",
            error_code="INVALID_JOB_DOCUMENT_STATE",
        )
    return resolved_type
