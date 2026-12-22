"""Lease-fenced worker control loop, retry allocation, and reconciliation."""

from __future__ import annotations

from studyreg.worker.context import JobExecutionContext
from studyreg.worker.exceptions import (
    PERMANENT_INGESTION_ERROR_CODES,
    AmbiguousCommitOutcomeError,
    InvalidJobDocumentStateError,
    JobLockConflictError,
    MaxRetryAttemptsReachedError,
    ProcessorExecutionError,
    RetryNotEligibleError,
    WorkerError,
    is_retryable_error_code,
)
from studyreg.worker.executor import JobExecutionOutcome, JobOutcomeStatus, SingleJobExecutor
from studyreg.worker.heartbeat import LeaseHeartbeatController
from studyreg.worker.preconditions import validate_job_document_preconditions
from studyreg.worker.processor import (
    DerivedPageRecord,
    DocumentProcessor,
    IngestionDocumentProcessor,
    MockDocumentProcessor,
    NoOpPlaceholderProcessor,
    ProcessorExecutionResult,
    StagedPageSpec,
    create_ingestion_processor,
)
from studyreg.worker.reconciliation import ReconciliationReport, ReconciliationService
from studyreg.worker.retry import RetryAllocationService
from studyreg.worker.runner import (
    ContentionBackoffTracker,
    IngestionWorker,
    WorkerCycleResult,
    default_worker_id,
)

__all__ = [
    "AmbiguousCommitOutcomeError",
    "ContentionBackoffTracker",
    "DerivedPageRecord",
    "DocumentProcessor",
    "IngestionDocumentProcessor",
    "IngestionWorker",
    "InvalidJobDocumentStateError",
    "JobExecutionContext",
    "JobExecutionOutcome",
    "JobLockConflictError",
    "JobOutcomeStatus",
    "LeaseHeartbeatController",
    "MaxRetryAttemptsReachedError",
    "MockDocumentProcessor",
    "NoOpPlaceholderProcessor",
    "PERMANENT_INGESTION_ERROR_CODES",
    "ProcessorExecutionError",
    "ProcessorExecutionResult",
    "ReconciliationReport",
    "ReconciliationService",
    "RetryAllocationService",
    "RetryNotEligibleError",
    "SingleJobExecutor",
    "StagedPageSpec",
    "WorkerCycleResult",
    "WorkerError",
    "create_ingestion_processor",
    "default_worker_id",
    "is_retryable_error_code",
    "validate_job_document_preconditions",
]
