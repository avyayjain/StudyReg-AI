"""Central ORM model registry for StudyReg AI.

Importing this package registers all 12 SQLAlchemy models onto `Base.metadata`
so Alembic's `env.py` discovers every table and constraint automatically.
"""

from __future__ import annotations

from studyreg.db.base import Base
from studyreg.models.chunk import Chunk
from studyreg.models.chunk_element import ChunkElement
from studyreg.models.chunk_embedding import (
    DEFAULT_EMBEDDING_DIMENSIONS,
    DEFAULT_EMBEDDING_MODEL,
    ChunkEmbedding,
)
from studyreg.models.document_page import DocumentPage
from studyreg.models.enums import (
    SUPPORTED_LANGUAGES,
    ChunkElementType,
    DocumentLanguage,
    DocumentType,
    ExtractionMethod,
    IngestionEventStatus,
    IngestionEventType,
    IngestionJobStatus,
    ProcessingStatus,
)
from studyreg.models.ingestion_event import IngestionEvent
from studyreg.models.ingestion_job import IngestionJob
from studyreg.models.paragraph import Paragraph
from studyreg.models.regulation import Regulation
from studyreg.models.regulation_version import RegulationVersion
from studyreg.models.section import Section
from studyreg.models.source_document import SourceDocument
from studyreg.models.table import Table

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
    "IngestionEvent",
    "IngestionEventStatus",
    "IngestionEventType",
    "IngestionJob",
    "IngestionJobStatus",
    "Paragraph",
    "ProcessingStatus",
    "Regulation",
    "RegulationVersion",
    "SUPPORTED_LANGUAGES",
    "Section",
    "SourceDocument",
    "Table",
]
