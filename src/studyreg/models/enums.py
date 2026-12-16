"""Controlled vocabularies for regulation document ORM models."""

from __future__ import annotations

from enum import StrEnum

from studyreg.domain.applicability import ApplicabilityScope, RegulationVisibility


class DocumentLanguage(StrEnum):
    """Initial supported regulation languages (extensible without DB enum locks)."""

    DE = "de"
    EN = "en"


SUPPORTED_LANGUAGES: frozenset[str] = frozenset(lang.value for lang in DocumentLanguage)


class DocumentType(StrEnum):
    """Classification of a source PDF within a regulation version."""

    ORIGINAL = "original"
    TRANSLATION = "translation"
    APPENDIX = "appendix"
    SUPPLEMENTARY = "supplementary"


class ProcessingStatus(StrEnum):
    """Ingestion lifecycle status for a source PDF."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    PARTIAL = "partial"
    DEGRADED = "degraded"
    FAILED = "failed"


class ExtractionMethod(StrEnum):
    """Extraction strategy recorded per document page."""

    NATIVE_TEXT = "native_text"
    OCR = "ocr"
    MIXED = "mixed"
    PENDING = "pending"


class ChunkElementType(StrEnum):
    """Source element category referenced by a retrieval chunk mapping."""

    PARAGRAPH = "paragraph"
    TABLE = "table"


class IngestionJobStatus(StrEnum):
    """Lifecycle states for an asynchronous document ingestion job."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class IngestionJobType(StrEnum):
    """Explicit durable execution purpose for a document ingestion job."""

    INITIAL_INGESTION = "initial_ingestion"
    REINGESTION = "reingestion"
    PREVIEW_REPAIR = "preview_repair"


class IngestionEventType(StrEnum):
    """Structured pipeline stages recorded by append-only ingestion events."""

    FILE_VALIDATION = "file_validation"
    PAGE_EXTRACTION = "page_extraction"
    OCR = "ocr"
    STRUCTURE_EXTRACTION = "structure_extraction"
    CHUNK_GENERATION = "chunk_generation"
    COMPLETED = "completed"
    FAILED = "failed"
    RECONCILIATION = "reconciliation"
    PREVIEW_REPAIR = "preview_repair"


class IngestionEventStatus(StrEnum):
    """Outcome state of an individual ingestion pipeline stage event."""

    STARTED = "started"
    SUCCEEDED = "succeeded"
    WARNING = "warning"
    FAILED = "failed"
    SKIPPED = "skipped"


class UploadIntentStatus(StrEnum):
    """Durable lifecycle state of a pre-registration PDF upload intent."""

    PROMOTING = "promoting"
    REGISTERED = "registered"
    CLEANUP_PENDING = "cleanup_pending"
    CLEANED = "cleaned"
    FAILED = "failed"


class QueryLanguage(StrEnum):
    """Language classification recorded for student queries and answers."""

    DE = "de"
    EN = "en"
    UNKNOWN = "unknown"


class RetrievalMode(StrEnum):
    """Retrieval execution strategy recorded on a query log."""

    HYBRID = "hybrid"
    SEMANTIC = "semantic"
    LEXICAL = "lexical"
    NONE = "none"


class FeedbackRating(StrEnum):
    """Binary helpfulness rating submitted by a user."""

    HELPFUL = "helpful"
    UNHELPFUL = "unhelpful"


class FeedbackCategory(StrEnum):
    """Structured category classifying user feedback on a query response."""

    ACCURATE = "accurate"
    WRONG_CITATION = "wrong_citation"
    HALLUCINATION = "hallucination"
    MISSING_INFO = "missing_info"
    OCR_OR_TABLE_ERROR = "ocr_or_table_error"
    OTHER = "other"


class GlobalRole(StrEnum):
    """Platform-wide role separated strictly from program memberships."""

    PLATFORM_ADMIN = "platform_admin"


class ProgramMembershipRole(StrEnum):
    """Role assigned to a user for a specific study program."""

    STUDENT = "student"
    FACULTY = "faculty"
    PROGRAM_COORDINATOR = "program_coordinator"


class MembershipStatus(StrEnum):
    """Lifecycle status of a user's current program membership record."""

    ACTIVE = "active"
    SUSPENDED = "suspended"
    REVOKED = "revoked"


class AuditActorType(StrEnum):
    """Actor category recorded on immutable security audit events."""

    HUMAN_USER = "human_user"
    WORKER_SERVICE = "worker_service"
    RECONCILER_JOB = "reconciler_job"
    BREAK_GLASS_TOKEN = "break_glass_token"


class AuditOutcome(StrEnum):
    """Authorization or operation outcome recorded on security audit events."""

    SUCCEEDED = "succeeded"
    DENIED = "denied"
    FAILED = "failed"


__all__ = [
    "ApplicabilityScope",
    "AuditActorType",
    "AuditOutcome",
    "ChunkElementType",
    "DocumentLanguage",
    "DocumentType",
    "ExtractionMethod",
    "FeedbackCategory",
    "FeedbackRating",
    "GlobalRole",
    "IngestionEventStatus",
    "IngestionEventType",
    "IngestionJobStatus",
    "IngestionJobType",
    "MembershipStatus",
    "ProcessingStatus",
    "ProgramMembershipRole",
    "QueryLanguage",
    "RegulationVisibility",
    "RetrievalMode",
    "SUPPORTED_LANGUAGES",
    "UploadIntentStatus",
]
