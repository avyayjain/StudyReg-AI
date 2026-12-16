"""Database repository layer for StudyReg AI upload, ingestion, and program persistence."""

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
from studyreg.repositories.institution import InstitutionRepository
from studyreg.repositories.program_applicability import ProgramApplicabilityRepository
from studyreg.repositories.regulation import RegulationRepository
from studyreg.repositories.regulation_version import RegulationVersionRepository
from studyreg.repositories.source_document import SourceDocumentRepository
from studyreg.repositories.study_program import StudyProgramRepository
from studyreg.repositories.upload_intent import UploadIntentRepository

__all__ = [
    "ConstraintViolationError",
    "DuplicateRecordError",
    "ForeignKeyViolationError",
    "IngestionEventRepository",
    "IngestionJobRepository",
    "InstitutionRepository",
    "ProgramApplicabilityRepository",
    "RecordNotFoundError",
    "RegulationRepository",
    "RegulationVersionRepository",
    "RepositoryError",
    "SourceDocumentRepository",
    "StudyProgramRepository",
    "UploadIntentRepository",
]
