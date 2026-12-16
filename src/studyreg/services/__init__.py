"""Application services package for upload lifecycle, leases, and programs."""

from __future__ import annotations

from studyreg.services.document_registration import DocumentRegistrationService, TransactionAResult
from studyreg.services.exceptions import (
    AmbiguousRegistrationError,
    ApplicabilityConflictError,
    ApplicabilityNotFoundError,
    DuplicateApplicabilityError,
    DuplicateProgramCodeError,
    DuplicateRegistrationError,
    EntityNotFoundError,
    InstitutionInactiveError,
    InstitutionNotFoundError,
    InstitutionScopeMismatchError,
    InvalidApplicabilityCardinalityError,
    InvalidStateTransitionError,
    LeaseOwnershipError,
    ProgramInactiveError,
    ProgramNotFoundError,
    ProgramValidationError,
    PublishedRegulationCardinalityError,
    RegistrationIntegrityError,
    RegulationNotFoundError,
    ServiceError,
    UploadOrchestrationError,
)
from studyreg.services.identity_resolution import IdentityResolutionService
from studyreg.services.ingestion_audit import IngestionEventAuditService
from studyreg.services.lease_service import IngestionJobLeaseService
from studyreg.services.program_admin import (
    ApplicabilityLinkSummary,
    CorpusFingerprintSyncResult,
    ProgramAdminService,
    ProgramApplicabilityScopeResult,
    ProgramApplicableLinkItem,
    PublicationValidationResult,
    RegulationSummary,
    StudyProgramSummary,
)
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
    "ApplicabilityConflictError",
    "ApplicabilityLinkSummary",
    "ApplicabilityNotFoundError",
    "CorpusFingerprintSyncResult",
    "DEFAULT_UPLOAD_LEASE_DURATION",
    "DocumentRegistrationService",
    "DuplicateApplicabilityError",
    "DuplicateProgramCodeError",
    "DuplicateRegistrationError",
    "EntityNotFoundError",
    "IdentityResolutionService",
    "IngestionEventAuditService",
    "IngestionJobLeaseService",
    "InstitutionInactiveError",
    "InstitutionNotFoundError",
    "InstitutionScopeMismatchError",
    "InvalidApplicabilityCardinalityError",
    "InvalidStateTransitionError",
    "LeaseOwnershipError",
    "ProgramAdminService",
    "ProgramApplicabilityScopeResult",
    "ProgramApplicableLinkItem",
    "ProgramInactiveError",
    "ProgramNotFoundError",
    "ProgramValidationError",
    "PublicationValidationResult",
    "PublishedRegulationCardinalityError",
    "RegistrationIntegrityError",
    "RegulationNotFoundError",
    "RegulationSummary",
    "RetryAllocationService",
    "ServiceError",
    "StudyProgramSummary",
    "TransactionAResult",
    "UploadIntentLifecycleService",
    "UploadOrchestrationError",
    "UploadOrchestrationService",
    "UploadRegistrationResult",
    "normalize_original_filename",
    "validate_upload_intent_transition",
]
