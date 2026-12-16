"""Pure-Python domain rules for StudyReg AI multi-program applicability and fingerprints."""

from __future__ import annotations

from studyreg.domain.applicability import (
    ApplicabilityEvaluation,
    ApplicabilityScope,
    RegulationVisibility,
    assert_can_attach_program_link,
    parse_applicability_scope,
    parse_regulation_visibility,
    validate_regulation_applicability,
)
from studyreg.domain.exceptions import (
    ApplicabilityCardinalityError,
    DomainError,
    DomainValidationError,
    InstitutionMismatchError,
    InvalidApplicabilityScopeError,
    InvalidCorpusFingerprintError,
    InvalidRegulationVisibilityError,
)
from studyreg.domain.fingerprints import (
    EMPTY_CORPUS_FINGERPRINT,
    compute_effective_corpus_fingerprint,
    validate_corpus_fingerprint,
)

__all__ = [
    "ApplicabilityEvaluation",
    "ApplicabilityCardinalityError",
    "ApplicabilityScope",
    "DomainError",
    "DomainValidationError",
    "EMPTY_CORPUS_FINGERPRINT",
    "InstitutionMismatchError",
    "InvalidApplicabilityScopeError",
    "InvalidCorpusFingerprintError",
    "InvalidRegulationVisibilityError",
    "RegulationVisibility",
    "assert_can_attach_program_link",
    "compute_effective_corpus_fingerprint",
    "parse_applicability_scope",
    "parse_regulation_visibility",
    "validate_corpus_fingerprint",
    "validate_regulation_applicability",
]
