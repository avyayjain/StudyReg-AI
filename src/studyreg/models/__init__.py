"""Central ORM model registry for StudyReg AI.

Importing this package registers all SQLAlchemy ORM models onto `Base.metadata`
so Alembic's `env.py` discovers every table and constraint automatically.
"""

from __future__ import annotations

from studyreg.db.base import Base
from studyreg.models.chunk import Chunk
from studyreg.models.chunk_element import ChunkElement
from studyreg.models.chunk_embedding import (
    DEFAULT_EMBEDDING_DIMENSIONS,
    DEFAULT_EMBEDDING_MODEL,
    HNSW_BENCHMARK_CANDIDATE,
    ChunkEmbedding,
)
from studyreg.models.document_page import DocumentPage
from studyreg.models.enums import (
    SUPPORTED_LANGUAGES,
    ApplicabilityScope,
    AuditActorType,
    AuditOutcome,
    ChunkElementType,
    DocumentLanguage,
    DocumentType,
    ExtractionMethod,
    FeedbackCategory,
    FeedbackRating,
    GlobalRole,
    IngestionEventStatus,
    IngestionEventType,
    IngestionJobStatus,
    IngestionJobType,
    MembershipStatus,
    ProcessingStatus,
    ProgramMembershipRole,
    QueryLanguage,
    RegulationVisibility,
    RetrievalMode,
    UploadIntentStatus,
)
from studyreg.models.feedback import Feedback
from studyreg.models.ingestion_event import IngestionEvent
from studyreg.models.ingestion_job import IngestionJob
from studyreg.models.institution import Institution
from studyreg.models.local_auth import AuthSession, LocalCredential
from studyreg.models.paragraph import Paragraph
from studyreg.models.program_regulation_applicability import ProgramRegulationApplicability
from studyreg.models.query_log import QueryLog
from studyreg.models.regulation import Regulation
from studyreg.models.regulation_cross_reference import RegulationCrossReference
from studyreg.models.regulation_version import RegulationVersion
from studyreg.models.section import Section
from studyreg.models.security_audit_log import SecurityAuditLog
from studyreg.models.source_document import SourceDocument
from studyreg.models.study_program import StudyProgram
from studyreg.models.table import Table
from studyreg.models.upload_intent import (
    LEASED_UPLOAD_INTENT_STATUSES,
    UNLEASED_UPLOAD_INTENT_STATUSES,
    UploadIntent,
)
from studyreg.models.user import User
from studyreg.models.user_program_membership import UserProgramMembership

__all__ = [
    "ApplicabilityScope",
    "AuditActorType",
    "AuditOutcome",
    "AuthSession",
    "Base",
    "Chunk",
    "ChunkElement",
    "ChunkElementType",
    "ChunkEmbedding",
    "DEFAULT_EMBEDDING_DIMENSIONS",
    "DEFAULT_EMBEDDING_MODEL",
    "DocumentLanguage",
    "DocumentPage",
    "DocumentType",
    "ExtractionMethod",
    "Feedback",
    "FeedbackCategory",
    "FeedbackRating",
    "GlobalRole",
    "HNSW_BENCHMARK_CANDIDATE",
    "IngestionEvent",
    "IngestionEventStatus",
    "IngestionEventType",
    "IngestionJob",
    "IngestionJobStatus",
    "IngestionJobType",
    "Institution",
    "LEASED_UPLOAD_INTENT_STATUSES",
    "LocalCredential",
    "MembershipStatus",
    "Paragraph",
    "ProcessingStatus",
    "ProgramMembershipRole",
    "ProgramRegulationApplicability",
    "QueryLanguage",
    "QueryLog",
    "Regulation",
    "RegulationCrossReference",
    "RegulationVersion",
    "RegulationVisibility",
    "RetrievalMode",
    "SUPPORTED_LANGUAGES",
    "Section",
    "SecurityAuditLog",
    "SourceDocument",
    "StudyProgram",
    "Table",
    "UNLEASED_UPLOAD_INTENT_STATUSES",
    "UploadIntent",
    "UploadIntentStatus",
    "User",
    "UserProgramMembership",
]
