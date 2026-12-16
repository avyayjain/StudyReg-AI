"""Canonical corpus fingerprint validation and deterministic derivation rules.

Every corpus-mutating writer (program/institution applicability edits, future regulation
version activation, and future document ingestion Transaction C completion) must compute
stored `study_programs.corpus_fingerprint` and `institutions.corpus_fingerprint` digests
exclusively through the canonical helpers in this module inside the same database
transaction as the underlying state change.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Any

from studyreg.domain.applicability import (
    ApplicabilityScope,
    RegulationVisibility,
    parse_applicability_scope,
    parse_regulation_visibility,
)
from studyreg.domain.exceptions import DomainValidationError, InvalidCorpusFingerprintError

CORPUS_FINGERPRINT_SCHEMA_VERSION = 1
EMPTY_CORPUS_FINGERPRINT: str = hashlib.sha256(b"").hexdigest()
CONTRIBUTING_PROCESSING_STATUSES: frozenset[str] = frozenset({"completed", "partial", "degraded"})
_SHA256_LOWER_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def validate_corpus_fingerprint(value: object, *, label: str = "corpus_fingerprint") -> str:
    """Validate a lowercase 64-character SHA-256 hex digest."""
    if not isinstance(value, str) or not _SHA256_LOWER_HEX_PATTERN.fullmatch(value):
        raise InvalidCorpusFingerprintError(label=label)
    return value


def _normalize_uuid_str(value: object, *, field: str) -> str:
    if not isinstance(value, uuid.UUID):
        raise DomainValidationError(
            f"{field} must be a UUID instance.",
            error_code="INVALID_CORPUS_ENTRY",
        )
    return str(value).lower()


def _normalize_enum_str(value: object) -> str:
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, str):
        return value
    raise DomainValidationError(
        "Corpus entry attribute must be a string or Enum.",
        error_code="INVALID_CORPUS_ENTRY",
    )


def _format_optional_date(value: date | None, *, field: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime) or not isinstance(value, date):
        raise DomainValidationError(
            f"{field} must be a date or None.",
            error_code="INVALID_CORPUS_ENTRY",
        )
    return value.isoformat()


@dataclass(frozen=True, slots=True)
class ContributingCorpusEntry:
    """Single current, committed, retrievable document entry for fingerprint hashing.

    Only records belonging to a current regulation version (`is_current=True`) whose
    source document has `processing_status IN ('completed', 'partial', 'degraded')` and
    a non-null `active_ingestion_job_id` may contribute to stored fingerprints. Transient
    worker lease fields, timestamps, temp paths, and preview generations are excluded.
    """

    regulation_id: uuid.UUID
    regulation_version_id: uuid.UUID
    source_document_id: uuid.UUID
    active_ingestion_job_id: uuid.UUID
    sha256_checksum: str
    language: str
    processing_status: Enum | str
    applicability_scope: ApplicabilityScope | str
    visibility: RegulationVisibility | str
    include_applicability_fields: bool = False
    is_primary: bool | None = None
    effective_from: date | None = None
    effective_to: date | None = None

    def to_canonical_dict(self) -> dict[str, Any]:
        """Convert entry into deterministic JSON-serializable dict for SHA-256 hashing."""
        status = _normalize_enum_str(self.processing_status).strip()
        if status not in CONTRIBUTING_PROCESSING_STATUSES:
            raise DomainValidationError(
                f"Unsupported contributing processing_status: {status!r}.",
                error_code="INVALID_CORPUS_ENTRY",
            )

        checksum = validate_corpus_fingerprint(
            self.sha256_checksum,
            label="sha256_checksum",
        )
        lang_raw = _normalize_enum_str(self.language).strip().lower()
        if not lang_raw:
            raise DomainValidationError(
                "language must be a non-empty string.",
                error_code="INVALID_CORPUS_ENTRY",
            )

        parsed_scope = (
            self.applicability_scope
            if isinstance(self.applicability_scope, ApplicabilityScope)
            else parse_applicability_scope(self.applicability_scope)
        )
        parsed_visibility = (
            self.visibility
            if isinstance(self.visibility, RegulationVisibility)
            else parse_regulation_visibility(self.visibility)
        )

        record: dict[str, Any] = {
            "regulation_id": _normalize_uuid_str(self.regulation_id, field="regulation_id"),
            "regulation_version_id": _normalize_uuid_str(
                self.regulation_version_id,
                field="regulation_version_id",
            ),
            "source_document_id": _normalize_uuid_str(
                self.source_document_id,
                field="source_document_id",
            ),
            "active_ingestion_job_id": _normalize_uuid_str(
                self.active_ingestion_job_id,
                field="active_ingestion_job_id",
            ),
            "sha256_checksum": checksum,
            "language": lang_raw,
            "processing_status": status,
            "applicability_scope": parsed_scope.value,
            "visibility": parsed_visibility.value,
        }

        if self.include_applicability_fields:
            if parsed_scope is ApplicabilityScope.INSTITUTION_WIDE:
                raise DomainValidationError(
                    "institution_wide entries must not carry program applicability fields.",
                    error_code="INVALID_CORPUS_ENTRY",
                )
            if not isinstance(self.is_primary, bool):
                raise DomainValidationError(
                    "is_primary must be a boolean for program applicability entries.",
                    error_code="INVALID_CORPUS_ENTRY",
                )
            record["is_primary"] = self.is_primary
            record["effective_from"] = _format_optional_date(
                self.effective_from,
                field="effective_from",
            )
            record["effective_to"] = _format_optional_date(
                self.effective_to,
                field="effective_to",
            )
        return record


def compute_stored_corpus_fingerprint(
    entries: Iterable[ContributingCorpusEntry],
) -> str:
    """Compute canonical SHA-256 hex digest for a set of contributing corpus entries.

    Returns `EMPTY_CORPUS_FINGERPRINT` (`SHA-256(b"")`) when the contributing set is empty.
    """
    canonical_records = [entry.to_canonical_dict() for entry in entries]
    if not canonical_records:
        return EMPTY_CORPUS_FINGERPRINT

    canonical_records.sort(
        key=lambda rec: (
            rec["regulation_id"],
            rec["regulation_version_id"],
            rec["source_document_id"],
        )
    )
    payload = json.dumps(
        {
            "schema_version": CORPUS_FINGERPRINT_SCHEMA_VERSION,
            "records": canonical_records,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def compute_stored_program_corpus_fingerprint(
    entries: Iterable[ContributingCorpusEntry],
) -> str:
    """Compute stored `study_programs.corpus_fingerprint` over program/shared links."""
    validated: list[ContributingCorpusEntry] = []
    for entry in entries:
        scope = parse_applicability_scope(_normalize_enum_str(entry.applicability_scope))
        if scope is ApplicabilityScope.INSTITUTION_WIDE:
            raise DomainValidationError(
                "institution_wide entries cannot contribute to a program fingerprint.",
                error_code="INVALID_CORPUS_ENTRY",
            )
        if not entry.include_applicability_fields:
            raise DomainValidationError(
                "Program corpus entries must include applicability link attributes.",
                error_code="INVALID_CORPUS_ENTRY",
            )
        validated.append(entry)
    return compute_stored_corpus_fingerprint(validated)


def compute_stored_institution_corpus_fingerprint(
    entries: Iterable[ContributingCorpusEntry],
) -> str:
    """Compute stored `institutions.corpus_fingerprint` over institution-wide regulations."""
    validated: list[ContributingCorpusEntry] = []
    for entry in entries:
        scope = parse_applicability_scope(_normalize_enum_str(entry.applicability_scope))
        if scope is not ApplicabilityScope.INSTITUTION_WIDE:
            raise DomainValidationError(
                "Only institution_wide entries contribute to an institution fingerprint.",
                error_code="INVALID_CORPUS_ENTRY",
            )
        if entry.include_applicability_fields:
            raise DomainValidationError(
                "Institution corpus entries must not carry program applicability link fields.",
                error_code="INVALID_CORPUS_ENTRY",
            )
        validated.append(entry)
    return compute_stored_corpus_fingerprint(validated)


def compute_effective_corpus_fingerprint(
    *,
    program_fingerprint: str,
    institution_fingerprint: str,
) -> str:
    """Compute canonical effective SHA-256 fingerprint for a program + institution pair."""
    validated_program = validate_corpus_fingerprint(
        program_fingerprint,
        label="program_fingerprint",
    )
    validated_institution = validate_corpus_fingerprint(
        institution_fingerprint,
        label="institution_fingerprint",
    )
    canonical = f"program:{validated_program}|institution:{validated_institution}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
