"""Canonical corpus fingerprint validation and deterministic derivation rules."""

from __future__ import annotations

import hashlib
import re

from studyreg.domain.exceptions import InvalidCorpusFingerprintError

EMPTY_CORPUS_FINGERPRINT: str = hashlib.sha256(b"").hexdigest()
_SHA256_LOWER_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def validate_corpus_fingerprint(value: object, *, label: str = "corpus_fingerprint") -> str:
    """Validate a lowercase 64-character SHA-256 hex digest."""
    if not isinstance(value, str) or not _SHA256_LOWER_HEX_PATTERN.fullmatch(value):
        raise InvalidCorpusFingerprintError(label=label)
    return value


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
