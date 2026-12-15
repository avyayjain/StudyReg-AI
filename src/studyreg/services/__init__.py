"""Application services package for upload lifecycle, leases, and registration."""

from __future__ import annotations

from studyreg.services.document_registration import DocumentRegistrationService, TransactionAResult
from studyreg.services.exceptions import (
    DuplicateRegistrationError,
    EntityNotFoundError,
    InvalidStateTransitionError,
    LeaseOwnershipError,
    RegistrationIntegrityError,
    ServiceError,
)
from studyreg.services.ingestion_audit import IngestionEventAuditService
from studyreg.services.lease_service import IngestionJobLeaseService
from studyreg.services.upload_intent_service import (
    ALLOWED_UPLOAD_INTENT_TRANSITIONS,
    UploadIntentLifecycleService,
    validate_upload_intent_transition,
)

__all__ = [
    "ALLOWED_UPLOAD_INTENT_TRANSITIONS",
    "DocumentRegistrationService",
    "DuplicateRegistrationError",
    "EntityNotFoundError",
    "IngestionEventAuditService",
    "IngestionJobLeaseService",
    "InvalidStateTransitionError",
    "LeaseOwnershipError",
    "RegistrationIntegrityError",
    "ServiceError",
    "TransactionAResult",
    "UploadIntentLifecycleService",
    "validate_upload_intent_transition",
]
