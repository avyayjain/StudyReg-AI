"""Application services package for upload lifecycle, leases, and registration."""

from __future__ import annotations

from studyreg.services.document_registration import DocumentRegistrationService, TransactionAResult
from studyreg.services.exceptions import (
    AmbiguousRegistrationError,
    DuplicateRegistrationError,
    EntityNotFoundError,
    InvalidStateTransitionError,
    LeaseOwnershipError,
    RegistrationIntegrityError,
    ServiceError,
    UploadOrchestrationError,
)
from studyreg.services.ingestion_audit import IngestionEventAuditService
from studyreg.services.lease_service import IngestionJobLeaseService
from studyreg.services.upload_intent_service import (
    ALLOWED_UPLOAD_INTENT_TRANSITIONS,
    UploadIntentLifecycleService,
    validate_upload_intent_transition,
)
from studyreg.services.upload_orchestration import (
    DEFAULT_UPLOAD_LEASE_DURATION,
    UploadOrchestrationService,
    UploadRegistrationResult,
    normalize_original_filename,
)
from studyreg.worker.retry import RetryAllocationService

__all__ = [
    "ALLOWED_UPLOAD_INTENT_TRANSITIONS",
    "AmbiguousRegistrationError",
    "DEFAULT_UPLOAD_LEASE_DURATION",
    "DocumentRegistrationService",
    "DuplicateRegistrationError",
    "EntityNotFoundError",
    "IngestionEventAuditService",
    "IngestionJobLeaseService",
    "InvalidStateTransitionError",
    "LeaseOwnershipError",
    "RegistrationIntegrityError",
    "RetryAllocationService",
    "ServiceError",
    "TransactionAResult",
    "UploadIntentLifecycleService",
    "UploadOrchestrationError",
    "UploadOrchestrationService",
    "UploadRegistrationResult",
    "normalize_original_filename",
    "validate_upload_intent_transition",
]
