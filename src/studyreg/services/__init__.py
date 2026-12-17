"""Application services package for upload lifecycle, leases, and programs."""

from __future__ import annotations

from studyreg.services.document_extraction import (
    DocumentExtractionOutcome,
    DocumentExtractionService,
)
from studyreg.services.document_registration import DocumentRegistrationService, TransactionAResult
from studyreg.services.exceptions import (
    AmbiguousRegistrationError,
    ApplicabilityConflictError,
    ApplicabilityNotFoundError,
    AuditLoggingError,
    DuplicateApplicabilityError,
    DuplicateMembershipError,
    DuplicateProgramCodeError,
    DuplicateRegistrationError,
    EntityNotFoundError,
    InstitutionInactiveError,
    InstitutionNotFoundError,
    InstitutionScopeMismatchError,
    InvalidApplicabilityCardinalityError,
    InvalidMembershipTransitionError,
    InvalidStateTransitionError,
    LeaseOwnershipError,
    MembershipNotFoundError,
    MembershipValidationError,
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
from studyreg.services.membership_administration import (
    MembershipAdministrationService,
    MembershipRecordSummary,
)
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
from studyreg.services.security_audit import (
    ALLOWED_AUDIT_METADATA_KEYS,
    AuditActorContext,
    SecurityAuditService,
    build_safe_audit_metadata,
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
    "ALLOWED_AUDIT_METADATA_KEYS",
    "ALLOWED_UPLOAD_INTENT_TRANSITIONS",
    "AmbiguousRegistrationError",
    "ApplicabilityConflictError",
    "ApplicabilityLinkSummary",
    "ApplicabilityNotFoundError",
    "AuditActorContext",
    "AuditLoggingError",
    "CorpusFingerprintSyncResult",
    "DEFAULT_UPLOAD_LEASE_DURATION",
    "DocumentRegistrationService",
    "DocumentExtractionOutcome",
    "DocumentExtractionService",
    "DuplicateApplicabilityError",
    "DuplicateMembershipError",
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
    "InvalidMembershipTransitionError",
    "InvalidStateTransitionError",
    "LeaseOwnershipError",
    "MembershipAdministrationService",
    "MembershipNotFoundError",
    "MembershipRecordSummary",
    "MembershipValidationError",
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
    "SecurityAuditService",
    "ServiceError",
    "StudyProgramSummary",
    "TransactionAResult",
    "UploadIntentLifecycleService",
    "UploadOrchestrationError",
    "UploadOrchestrationService",
    "UploadRegistrationResult",
    "build_safe_audit_metadata",
    "normalize_original_filename",
    "validate_upload_intent_transition",
]
