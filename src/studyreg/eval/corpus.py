"""Versioned corpus source registry, deterministic validator, and DB UUID mapping helpers.

Validation is strictly offline: it never downloads documents or makes network requests.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CorpusLanguage = Literal["de", "en", "de-en"]
CorpusRegulationType = Literal[
    "examination_regulation",
    "general_examination_regulation",
    "module_handbook",
    "amendment",
    "transition_regulation",
    "admission_regulation",
    "supplementary",
]
CorpusDocumentFormat = Literal["pdf", "html", "docx", "txt"]
CorpusVerificationStatus = Literal[
    "pending_verification",
    "verified",
    "unverified",
    "superseded",
    "withdrawn",
]

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,127}$")


def _validate_safe_relative_path(raw_path: str) -> str:
    value = raw_path.strip()
    if not value:
        raise ValueError("local_relative_path must not be blank.")
    if "\x00" in value:
        raise ValueError("local_relative_path must not contain null bytes.")
    if value.startswith(("/", "\\")):
        raise ValueError(f"Absolute path rejected: {value!r}")
    if PureWindowsPath(value).is_absolute() or PurePosixPath(value).is_absolute():
        raise ValueError(f"Absolute path rejected: {value!r}")
    if re.match(r"^[A-Za-z]:", value):
        raise ValueError(f"Drive-letter path rejected: {value!r}")
    normalized = value.replace("\\", "/")
    parts = PurePosixPath(normalized).parts
    if any(part == ".." for part in parts):
        raise ValueError(f"Directory traversal rejected: {value!r}")
    if normalized in {".", "./"}:
        raise ValueError(f"Invalid relative file path: {value!r}")
    return normalized


def _validate_http_url(raw_url: str) -> str:
    value = raw_url.strip()
    if not value or any(ch.isspace() for ch in value):
        raise ValueError(f"Invalid URL format: {value!r}")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"URL must use http or https with a valid host: {value!r}")
    return value


class CorpusSourceRecord(BaseModel):
    """Metadata and provenance record for one official university regulation source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(min_length=2, max_length=128)
    official_title: str = Field(min_length=1, max_length=500)
    issuing_institution: str = Field(min_length=1, max_length=256)
    issuing_authority: str = Field(min_length=1, max_length=256)
    regulation_type: CorpusRegulationType
    language: CorpusLanguage
    document_format: CorpusDocumentFormat = "pdf"

    institution_code: str = Field(min_length=1, max_length=64)
    program_code: str | None = Field(default=None, max_length=64)
    program_name: str | None = Field(default=None, max_length=256)
    degree_level: str | None = Field(default=None, max_length=64)

    regulation_version: str = Field(min_length=1, max_length=64)
    cohort_applicability: str | None = Field(default=None, max_length=256)
    effective_from: date | None = None
    effective_to: date | None = None

    official_publication_url: str = Field(min_length=8, max_length=1000)
    access_date: date | None = None
    verification_status: CorpusVerificationStatus = "pending_verification"

    local_relative_path: str | None = Field(default=None, max_length=500)
    sha256_checksum: str | None = Field(default=None, max_length=64)
    licence_and_access_rights: str = Field(min_length=1, max_length=500)

    amends_source_ids: list[str] = Field(default_factory=list)
    supersedes_source_ids: list[str] = Field(default_factory=list)
    reviewer_notes: str | None = Field(default=None, max_length=2000)

    @field_validator("source_id")
    @classmethod
    def _check_source_id(cls, value: str) -> str:
        stripped = value.strip()
        if not _SOURCE_ID_RE.match(stripped):
            raise ValueError(
                "source_id must match ^[A-Za-z0-9][A-Za-z0-9._-]{1,127}$ without whitespace."
            )
        return stripped

    @field_validator("official_publication_url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        return _validate_http_url(value)

    @field_validator("local_relative_path")
    @classmethod
    def _check_relative_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_safe_relative_path(value)

    @field_validator("sha256_checksum")
    @classmethod
    def _check_sha256(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip().lower()
        if not _SHA256_RE.match(stripped):
            raise ValueError("sha256_checksum must be a 64-character hexadecimal string.")
        return stripped

    @model_validator(mode="after")
    def _check_dates_and_refs(self) -> CorpusSourceRecord:
        if (
            self.effective_from is not None
            and self.effective_to is not None
            and self.effective_to < self.effective_from
        ):
            raise ValueError(
                f"effective_to ({self.effective_to}) precedes effective_from "
                f"({self.effective_from}) for source_id={self.source_id!r}."
            )
        if len(set(self.amends_source_ids)) != len(self.amends_source_ids):
            raise ValueError(f"Duplicate amends_source_ids in source_id={self.source_id!r}.")
        if len(set(self.supersedes_source_ids)) != len(self.supersedes_source_ids):
            raise ValueError(f"Duplicate supersedes_source_ids in source_id={self.source_id!r}.")
        if self.source_id in self.amends_source_ids:
            raise ValueError(f"source_id={self.source_id!r} cannot amend itself.")
        if self.source_id in self.supersedes_source_ids:
            raise ValueError(f"source_id={self.source_id!r} cannot supersede itself.")
        return self


class CorpusSourceRegistry(BaseModel):
    """Versioned registry of official regulation sources used by StudyReg AI."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = Field(default="1.0.0", min_length=1)
    registry_name: str = Field(min_length=1, max_length=128)
    registry_version: str = Field(min_length=1, max_length=64)
    is_template: bool = False
    description: str | None = Field(default=None, max_length=1000)
    sources: list[CorpusSourceRecord] = Field(default_factory=list)


class CorpusSourceMapping(BaseModel):
    """Explicit mapping from a stable corpus source_id to ingested PostgreSQL UUIDs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(min_length=2, max_length=128)
    institution_id: uuid.UUID
    study_program_id: uuid.UUID | None = None
    regulation_id: uuid.UUID
    regulation_version_id: uuid.UUID
    source_document_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class CorpusValidationIssue:
    """Single validation error or warning for a corpus registry."""

    severity: Literal["error", "warning"]
    code: str
    source_id: str | None
    message: str


@dataclass(frozen=True, slots=True)
class CorpusValidationReport:
    """Deterministic offline validation outcome for a CorpusSourceRegistry."""

    is_valid: bool
    fingerprint: str
    source_count: int
    errors: tuple[CorpusValidationIssue, ...]
    warnings: tuple[CorpusValidationIssue, ...]


def compute_registry_fingerprint(registry: CorpusSourceRegistry) -> str:
    """Compute a deterministic SHA-256 hex fingerprint over canonical registry JSON."""
    payload = registry.model_dump(mode="json")
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_corpus_registry(
    registry: CorpusSourceRegistry,
    *,
    corpus_root: Path | None = None,
) -> CorpusValidationReport:
    """Run deterministic offline governance checks (never performs network access)."""
    errors: list[CorpusValidationIssue] = []
    warnings: list[CorpusValidationIssue] = []

    by_id: dict[str, CorpusSourceRecord] = {}
    for src in registry.sources:
        if src.source_id in by_id:
            errors.append(
                CorpusValidationIssue(
                    severity="error",
                    code="DUPLICATE_SOURCE_ID",
                    source_id=src.source_id,
                    message=f"Duplicate source_id={src.source_id!r}.",
                )
            )
        else:
            by_id[src.source_id] = src

    for src in registry.sources:
        # Reference integrity checks
        for ref_id in src.amends_source_ids:
            if ref_id not in by_id:
                errors.append(
                    CorpusValidationIssue(
                        severity="error",
                        code="MISSING_AMENDMENT_TARGET",
                        source_id=src.source_id,
                        message=f"amends_source_ids references unknown source_id={ref_id!r}.",
                    )
                )
        for ref_id in src.supersedes_source_ids:
            if ref_id not in by_id:
                errors.append(
                    CorpusValidationIssue(
                        severity="error",
                        code="MISSING_SUPERSESSION_TARGET",
                        source_id=src.source_id,
                        message=f"supersedes_source_ids references unknown source_id={ref_id!r}.",
                    )
                )

        # Optional metadata warnings
        if src.access_date is None:
            warnings.append(
                CorpusValidationIssue(
                    severity="warning",
                    code="MISSING_ACCESS_DATE",
                    source_id=src.source_id,
                    message="access_date is not recorded.",
                )
            )
        if src.effective_from is None:
            warnings.append(
                CorpusValidationIssue(
                    severity="warning",
                    code="MISSING_EFFECTIVE_FROM",
                    source_id=src.source_id,
                    message="effective_from is not recorded.",
                )
            )
        if src.cohort_applicability is None:
            warnings.append(
                CorpusValidationIssue(
                    severity="warning",
                    code="MISSING_COHORT_APPLICABILITY",
                    source_id=src.source_id,
                    message="cohort_applicability is not recorded.",
                )
            )
        if (
            src.regulation_type in {"examination_regulation", "module_handbook"}
            and src.program_code is None
        ):
            warnings.append(
                CorpusValidationIssue(
                    severity="warning",
                    code="MISSING_PROGRAM_CODE",
                    source_id=src.source_id,
                    message="program_code is recommended for programme-specific regulations.",
                )
            )
        if src.sha256_checksum is None:
            warnings.append(
                CorpusValidationIssue(
                    severity="warning",
                    code="MISSING_SHA256",
                    source_id=src.source_id,
                    message="sha256_checksum is not recorded (local file not yet hashed).",
                )
            )
        if src.local_relative_path is None:
            warnings.append(
                CorpusValidationIssue(
                    severity="warning",
                    code="MISSING_LOCAL_FILE",
                    source_id=src.source_id,
                    message="local_relative_path is not set (document not stored locally).",
                )
            )
        elif corpus_root is not None:
            resolved_root = corpus_root.resolve()
            candidate = (resolved_root / src.local_relative_path).resolve()
            if not candidate.is_relative_to(resolved_root):
                errors.append(
                    CorpusValidationIssue(
                        severity="error",
                        code="PATH_ESCAPES_CORPUS_ROOT",
                        source_id=src.source_id,
                        message=(
                            f"local_relative_path={src.local_relative_path!r} escapes corpus_root."
                        ),
                    )
                )
            elif not candidate.exists():
                warnings.append(
                    CorpusValidationIssue(
                        severity="warning",
                        code="LOCAL_FILE_NOT_FOUND",
                        source_id=src.source_id,
                        message=f"Declared local file does not exist: {src.local_relative_path!r}.",
                    )
                )
            elif src.sha256_checksum is not None:
                actual = _sha256_file(candidate)
                if actual != src.sha256_checksum:
                    errors.append(
                        CorpusValidationIssue(
                            severity="error",
                            code="SHA256_MISMATCH",
                            source_id=src.source_id,
                            message=(
                                f"SHA-256 mismatch for {src.local_relative_path!r}: "
                                f"expected {src.sha256_checksum}, got {actual}."
                            ),
                        )
                    )

    return CorpusValidationReport(
        is_valid=len(errors) == 0,
        fingerprint=compute_registry_fingerprint(registry),
        source_count=len(registry.sources),
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


def load_corpus_registry(
    registry_path: Path,
    *,
    corpus_root: Path | None = None,
) -> tuple[CorpusSourceRegistry, CorpusValidationReport]:
    """Load, validate, and fingerprint a CorpusSourceRegistry JSON file offline."""
    if not registry_path.exists():
        raise FileNotFoundError(f"Corpus registry file not found: {registry_path}")
    raw = json.loads(registry_path.read_text(encoding="utf-8"))
    registry = CorpusSourceRegistry.model_validate(raw)
    effective_root = corpus_root if corpus_root is not None else registry_path.parent
    report = validate_corpus_registry(registry, corpus_root=effective_root)
    return registry, report


def export_source_registry_json_schema(output_path: Path) -> None:
    """Write the canonical JSON Schema for CorpusSourceRegistry."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    schema = CorpusSourceRegistry.model_json_schema()
    output_path.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8")
