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
    ChunkElementType,
    DocumentLanguage,
    DocumentType,
    ExtractionMethod,
    FeedbackCategory,
    FeedbackRating,
    IngestionEventStatus,
    IngestionEventType,
    IngestionJobStatus,
    IngestionJobType,
    ProcessingStatus,
    QueryLanguage,
    RetrievalMode,
    UploadIntentStatus,
)
from studyreg.models.feedback import Feedback
from studyreg.models.ingestion_event import IngestionEvent
from studyreg.models.ingestion_job import IngestionJob
from studyreg.models.paragraph import Paragraph
from studyreg.models.query_log import QueryLog
from studyreg.models.regulation import Regulation
from studyreg.models.regulation_version import RegulationVersion
from studyreg.models.section import Section
from studyreg.models.source_document import SourceDocument
from studyreg.models.table import Table
from studyreg.models.upload_intent import (
    LEASED_UPLOAD_INTENT_STATUSES,
    UNLEASED_UPLOAD_INTENT_STATUSES,
    UploadIntent,
)

__all__ = [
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
    "HNSW_BENCHMARK_CANDIDATE",
    "IngestionEvent",
    "IngestionEventStatus",
    "IngestionEventType",
    "IngestionJob",
    "IngestionJobStatus",
    "IngestionJobType",
    "LEASED_UPLOAD_INTENT_STATUSES",
    "Paragraph",
    "ProcessingStatus",
    "QueryLanguage",
    "QueryLog",
    "Regulation",
    "RegulationVersion",
    "RetrievalMode",
    "SUPPORTED_LANGUAGES",
    "Section",
    "SourceDocument",
    "Table",
    "UNLEASED_UPLOAD_INTENT_STATUSES",
    "UploadIntent",
    "UploadIntentStatus",
]
