"""Database repository layer for StudyReg AI upload and ingestion persistence."""

from __future__ import annotations

from studyreg.repositories.exceptions import (
    ConstraintViolationError,
    DuplicateRecordError,
    ForeignKeyViolationError,
    RecordNotFoundError,
    RepositoryError,
)
from studyreg.repositories.ingestion_event import IngestionEventRepository
from studyreg.repositories.ingestion_job import IngestionJobRepository
from studyreg.repositories.regulation_version import RegulationVersionRepository
from studyreg.repositories.source_document import SourceDocumentRepository
from studyreg.repositories.upload_intent import UploadIntentRepository

__all__ = [
    "ConstraintViolationError",
    "DuplicateRecordError",
    "ForeignKeyViolationError",
    "IngestionEventRepository",
    "IngestionJobRepository",
    "RecordNotFoundError",
    "RegulationVersionRepository",
    "RepositoryError",
    "SourceDocumentRepository",
    "UploadIntentRepository",
]
