"""Deterministic, regex-based PII scrubbing utility for student text and logs.

Limitations:
- Regex- and checksum-based scrubbing reduces PII exposure risk in logs,
  telemetry, and LLM prompts, but does NOT guarantee complete anonymization
  (for example, free-form personal names or unstructured addresses).
- Never apply this utility to modify official stored regulation source PDFs.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

REDACTED_EMAIL = "[REDACTED_EMAIL]"
REDACTED_PHONE = "[REDACTED_PHONE]"
REDACTED_IBAN = "[REDACTED_IBAN]"
REDACTED_STUDENT_ID = "[REDACTED_STUDENT_ID]"

# Standard IBAN lengths by country code (ISO 13616) for common European jurisdictions.
_IBAN_COUNTRY_LENGTHS: dict[str, int] = {
    "AT": 20,
    "BE": 16,
    "CH": 21,
    "DE": 22,
    "DK": 18,
    "ES": 24,
    "FI": 18,
    "FR": 27,
    "GB": 22,
    "IE": 22,
    "IT": 27,
    "LU": 20,
    "NL": 18,
    "NO": 15,
    "PL": 28,
    "PT": 25,
    "SE": 24,
}

# Email pattern avoiding partial matches inside `scheme://user:pass@host` URL credentials,
# while preserving sentence-ending punctuation such as a trailing period.
_EMAIL_PATTERN = re.compile(
    r"(?<!://)(?<![A-Za-z0-9._%+\-:])"
    r"[A-Za-z0-9._%+\-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,}"
    r"(?![A-Za-z0-9\-]|\.[A-Za-z0-9])"
)

# Candidate IBANs: 2-letter country, 2 check digits, and 11..30 alphanumeric chars.
_IBAN_CANDIDATE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z]{2}\d{2}(?:[ \-]?[A-Za-z0-9]){11,30}(?![A-Za-z0-9])"
)

# Contextual German and English student / matriculation ID labels followed by an identifier token.
_STUDENT_ID_PATTERN = re.compile(
    r"(?i)(\b(?:"
    r"matrikel(?:nummer|\-?nr\.?)|"
    r"matr\.?\-?nr\.?|"
    r"immatrikulationsnummer|"
    r"studierenden\-?id|"
    r"student(?:[\s\-]+(?:id|number|no\.?))|"
    r"matriculation(?:[\s\-]+(?:number|no\.?|id))"
    r")\b[\s:#.\-]*?(?:ist\s+|is\s+|:\s*)?)"
    r"([A-Za-z]{0,2}\d{5,12}|[A-Za-z]\-\d{5,10})\b"
)

# German/international phones (+/00 or trunk 0). Dots are excluded so dates (15.03.2025) stay safe.
_PHONE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_§\[])"
    r"(?:"
    r"(?:\+|00)[1-9]\d{0,2}(?:[\s\-/]*(?:\(\d+\)|[0-9])){6,14}"
    r"|"
    r"\(0[1-9]\d{1,4}\)[\s\-/]*\d[\d\s\-/]{4,12}\d"
    r"|"
    r"0[1-9]\d{1,4}[\s\-/]+\d[\d\s\-/]{4,12}\d"
    r")"
    r"(?![A-Za-z0-9_\]])"
)

_YEAR_MONTH_PATTERN = re.compile(r"^0\d/\d{4}$")


@dataclass(frozen=True, slots=True)
class CustomPIIPattern:
    """User-configured deterministic PII pattern and replacement placeholder."""

    name: str
    pattern: re.Pattern[str] | str
    placeholder: str

    def compile(self) -> re.Pattern[str]:
        if isinstance(self.pattern, re.Pattern):
            return self.pattern
        if not isinstance(self.pattern, str) or not self.pattern:
            raise ValueError(f"Custom pattern {self.name!r} must be a non-empty regex.")
        return re.compile(self.pattern)


def is_valid_iban(candidate: str) -> bool:
    """Return True if `candidate` passes supported-country ISO 13616 and MOD-97 rules."""
    compact = re.sub(r"[\s\-]", "", candidate)

    if not re.fullmatch(r"[A-Za-z]{2}[0-9]{2}[A-Za-z0-9]+", compact):
        return False

    compact = compact.upper()

    expected_len = _IBAN_COUNTRY_LENGTHS.get(compact[:2])
    if expected_len is None or len(compact) != expected_len:
        return False

    rearranged = compact[4:] + compact[:4]
    numeric_str = "".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in rearranged)
    return int(numeric_str) % 97 == 1


def _replace_iban(match: re.Match[str]) -> str:
    candidate = match.group(0)
    if is_valid_iban(candidate):
        return REDACTED_IBAN

    # Prevent greedy candidate matching from swallowing trailing words after a valid IBAN.
    prefix = candidate
    suffix = ""
    while " " in prefix:
        head, tail = prefix.rsplit(" ", 1)
        suffix = f" {tail}{suffix}"
        prefix = head
        if is_valid_iban(prefix):
            return f"{REDACTED_IBAN}{suffix}"

    return candidate


def _replace_phone(match: re.Match[str]) -> str:
    raw = match.group(0).strip()
    if _YEAR_MONTH_PATTERN.match(raw):
        return match.group(0)
    digits = re.sub(r"\D", "", raw)
    if not (7 <= len(digits) <= 15):
        return match.group(0)
    return REDACTED_PHONE


def scrub_pii(
    text: str | None,
    *,
    custom_patterns: Sequence[CustomPIIPattern] | None = None,
) -> str | None:
    """Deterministically mask common student PII patterns in text.

    Does not mutate inputs, preserves surrounding non-sensitive text and
    punctuation, and never logs raw input on validation errors.
    """
    if text is None:
        return None
    if not isinstance(text, str):
        raise TypeError("scrub_pii expects a str or None.")
    if not text:
        return ""

    compiled_custom: list[tuple[re.Pattern[str], str]] = []
    if custom_patterns:
        for item in custom_patterns:
            if not item.placeholder:
                raise ValueError(f"Custom pattern {item.name!r} requires a non-empty placeholder.")
            compiled_custom.append((item.compile(), item.placeholder))

    result = text
    result = _EMAIL_PATTERN.sub(REDACTED_EMAIL, result)
    result = _IBAN_CANDIDATE_PATTERN.sub(_replace_iban, result)
    result = _STUDENT_ID_PATTERN.sub(rf"\1{REDACTED_STUDENT_ID}", result)

    for pattern, placeholder in compiled_custom:
        result = pattern.sub(placeholder, result)

    invalid_iban_spans = [m.span() for m in _IBAN_CANDIDATE_PATTERN.finditer(result)]

    def _replace_phone_guarded(match: re.Match[str]) -> str:
        start, end = match.span()
        for iban_start, iban_end in invalid_iban_spans:
            if start >= iban_start and end <= iban_end:
                return match.group(0)
        return _replace_phone(match)

    result = _PHONE_PATTERN.sub(_replace_phone_guarded, result)
    return result
