"""Unit tests for deterministic PII scrubbing and existing sanitizer regressions."""

from __future__ import annotations

import re

import pytest

from studyreg.models.validators import sanitize_error_message
from studyreg.providers import ProviderError
from studyreg.security import (
    REDACTED_EMAIL,
    REDACTED_IBAN,
    REDACTED_PHONE,
    REDACTED_STUDENT_ID,
    CustomPIIPattern,
    is_valid_iban,
    scrub_pii,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "raw,expected",
    [
        (
            "Bitte antworten Sie an studierende+test@example.uni-beispiel.de.",
            f"Bitte antworten Sie an {REDACTED_EMAIL}.",
        ),
        (
            "Contact: max.mustermann@example.org, cc: advisor@example.edu!",
            f"Contact: {REDACTED_EMAIL}, cc: {REDACTED_EMAIL}!",
        ),
    ],
)
def test_scrubs_email_addresses_and_preserves_punctuation(raw: str, expected: str) -> None:
    """Email addresses are replaced deterministically while keeping surrounding punctuation."""
    assert scrub_pii(raw) == expected
    assert scrub_pii(raw) == scrub_pii(raw)


@pytest.mark.parametrize(
    "phone",
    [
        "+49 30 12345678",
        "+49 (0) 30 1234-5678",
        "+49-176-12345678",
        "0049 30 12345678",
        "030/12345678",
        "(030) 1234-5678",
        "0176 12345678",
        "0151-12345678",
        "+1 (555) 234-5678",
        "+44 20 7946 0958",
    ],
)
def test_scrubs_german_and_international_phone_numbers(phone: str) -> None:
    """German national and international phone formats are masked cleanly."""
    msg = f"Rufen Sie mich unter {phone} zurück."
    assert scrub_pii(msg) == f"Rufen Sie mich unter {REDACTED_PHONE} zurück."


def test_valid_and_invalid_ibans() -> None:
    """Valid ISO 13616 IBANs are scrubbed while invalid checksums/codes stay untouched."""
    valid_de = "DE89 3704 0044 0532 0130 00"
    valid_at = "AT61 1904 3002 3457 3201"
    valid_ch = "CH93 0076 2011 6238 5295 7"
    invalid_checksum = "DE00 3704 0044 0532 0130 00"
    invalid_short = "DE8912345"
    academic_code = "PO202212345678901"

    assert is_valid_iban(valid_de) is True
    assert is_valid_iban(valid_at) is True
    assert is_valid_iban(valid_ch) is True
    assert is_valid_iban(invalid_checksum) is False
    assert is_valid_iban(invalid_short) is False
    assert is_valid_iban(academic_code) is False

    text = f"IBAN: {valid_de} (AT: {valid_at}), fake: {invalid_checksum}, code: {academic_code}."
    scrubbed = scrub_pii(text)
    assert scrubbed == (
        f"IBAN: {REDACTED_IBAN} (AT: {REDACTED_IBAN}), "
        f"fake: {invalid_checksum}, code: {academic_code}."
    )


def test_iban_rejects_unsupported_country_even_with_valid_checksum() -> None:
    """Unsupported country codes are rejected even when ASCII structure and MOD-97 pass."""
    unsupported = "ZZ12 3456 7890 1234 5678"
    assert is_valid_iban(unsupported) is False
    assert scrub_pii(f"Reference: {unsupported}.") == f"Reference: {unsupported}."

    # Synthetic candidate: ZZ (unsupported), valid ASCII syntax, length 20, MOD-97 == 1.
    checksum_valid_unsupported = "ZZ59 1234 5678 9012 3456"
    compact = checksum_valid_unsupported.replace(" ", "")
    rearranged = compact[4:] + compact[:4]
    mod97_value = int("".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in rearranged))
    assert mod97_value % 97 == 1
    assert is_valid_iban(checksum_valid_unsupported) is False
    assert scrub_pii(f"Code {checksum_valid_unsupported}") == f"Code {checksum_valid_unsupported}"


@pytest.mark.parametrize(
    "unicode_candidate",
    [
        "D\u041589 3704 0044 0532 0130 00",  # Cyrillic E lookalike in country code
        "DE89 3704 0044 0532 0130 \uff10\uff10",  # Fullwidth digits
        "DE\u0668\u0669370400440532013000",  # Arabic-Indic digits
        "DE89 3704 0044 0532 0130 \u00c40",  # Non-ASCII Latin letter
    ],
)
def test_iban_rejects_unicode_lookalikes_and_non_ascii_without_error(
    unicode_candidate: str,
) -> None:
    """Unicode lookalikes and non-ASCII characters return False without raising."""
    assert is_valid_iban(unicode_candidate) is False
    scrubbed = scrub_pii(f"Ref: {unicode_candidate}")
    assert scrubbed is not None
    assert REDACTED_IBAN not in scrubbed


def test_iban_rejects_unicode_character_that_uppercases_to_ascii() -> None:
    """Unicode characters that uppercase to ASCII (e.g. dotless i) are rejected pre-upper."""
    candidate = "ıE29 AIBK 9311 5212 3456 78"

    assert is_valid_iban(candidate) is False
    scrubbed = scrub_pii(candidate)
    assert scrubbed is not None
    assert REDACTED_IBAN not in scrubbed


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Meine Matrikelnummer ist 1234567.", f"Meine Matrikelnummer ist {REDACTED_STUDENT_ID}."),
        ("Matrikel-Nr.: 0123456", f"Matrikel-Nr.: {REDACTED_STUDENT_ID}"),
        ("Matr.-Nr. A123456", f"Matr.-Nr. {REDACTED_STUDENT_ID}"),
        ("Student ID: 98765432", f"Student ID: {REDACTED_STUDENT_ID}"),
        ("Matriculation Number 556677", f"Matriculation Number {REDACTED_STUDENT_ID}"),
    ],
)
def test_scrubs_student_and_matriculation_ids(raw: str, expected: str) -> None:
    """Confidently labeled German and English student IDs are masked."""
    assert scrub_pii(raw) == expected


@pytest.mark.parametrize(
    "regulation_text",
    [
        "Gemäß § 14 Abs. 2 Satz 3 i.V.m. § 8 Abs. 1 der FPO Informatik (PO 2022).",
        "Für das Modul INF-302 werden 6 ECTS-Leistungspunkte und 4 SWS vergeben.",
        "Die Regelstudienzeit beträgt 6 Semester (180 ECTS) ab dem Wintersemester 2024/2025.",
        "Ein ärztliches Attest ist bis zum 15.03.2025 oder 2025-03-15 einzureichen.",
        "Stand: 03/2025, Note 1,3, Wiederholungsversuch Nr. 2 in Raum 03.14.",
    ],
)
def test_preserves_ordinary_regulation_text_without_false_positives(regulation_text: str) -> None:
    """Ordinary German/English academic dates, paragraphs, ECTS, and codes remain intact."""
    assert scrub_pii(regulation_text) == regulation_text


def test_multiple_pii_unicode_and_multiline_content() -> None:
    """Multiple PII types across Unicode multiline student messages are all scrubbed."""
    original = (
        "Sehr geehrtes Prüfungsamt,\n"
        "ich heiße Studierender (Matrikelnr.: 7654321) im Studiengang Wirtschaftsinformatik.\n"
        "Meine Rückfrage zu § 18 Abs. 1 (Prüfungsunfähigkeit) senden Sie bitte an "
        "person.eins@example.de oder telefonisch an +49 89 98765432.\n"
        "Rückerstattung bitte an DE89 3704 0044 0532 0130 00."
    )
    copy_before = str(original)
    scrubbed = scrub_pii(original)

    assert original == copy_before  # Input untouched
    assert scrubbed == (
        "Sehr geehrtes Prüfungsamt,\n"
        f"ich heiße Studierender (Matrikelnr.: {REDACTED_STUDENT_ID}) "
        "im Studiengang Wirtschaftsinformatik.\n"
        "Meine Rückfrage zu § 18 Abs. 1 (Prüfungsunfähigkeit) senden Sie bitte an "
        f"{REDACTED_EMAIL} oder telefonisch an {REDACTED_PHONE}.\n"
        f"Rückerstattung bitte an {REDACTED_IBAN}."
    )


def test_none_empty_whitespace_and_invalid_input_handling() -> None:
    """Handles None, empty, whitespace safely; rejects non-strings without leaking value."""
    assert scrub_pii(None) is None
    assert scrub_pii("") == ""
    assert scrub_pii("   \n\t  ") == "   \n\t  "

    sentinel = "999999-secret-payload"
    with pytest.raises(TypeError) as exc_info:
        scrub_pii({"text": sentinel})  # type: ignore[arg-type]
    assert sentinel not in str(exc_info.value)


def test_custom_patterns_supported_and_validated() -> None:
    """Explicitly configured custom patterns apply alongside built-in PII scrubbers."""
    patterns = [
        CustomPIIPattern(
            name="campus_card",
            pattern=r"\bCAMPUS-\d{6}\b",
            placeholder="[REDACTED_CAMPUS_CARD]",
        ),
        CustomPIIPattern(
            name="tax_id",
            pattern=re.compile(r"\bSteuer-ID:\s*\d{11}\b", re.IGNORECASE),
            placeholder="Steuer-ID: [REDACTED_TAX_ID]",
        ),
    ]
    text = "Card CAMPUS-445566, Steuer-ID: 12345678901, email: a@example.de"
    assert scrub_pii(text, custom_patterns=patterns) == (
        f"Card [REDACTED_CAMPUS_CARD], Steuer-ID: [REDACTED_TAX_ID], email: {REDACTED_EMAIL}"
    )

    with pytest.raises(ValueError, match="non-empty regex"):
        scrub_pii("test", custom_patterns=[CustomPIIPattern("bad", "", "[X]")])


def test_existing_error_and_provider_sanitizers_regression() -> None:
    """Existing URL credential, query parameter, path, and header sanitizers keep working."""
    raw_msg = (
        "Request https://eu.example.com/embed?api_key=secret123&model=e5 "
        "via postgresql+psycopg://studyreg_app:FakePass#99@localhost:5432/studyreg_ai "
        r"failed reading C:\Users\demo\doc.pdf and /var/data/temp.pdf"
    )
    cleaned = sanitize_error_message(raw_msg)
    assert cleaned is not None
    assert "secret123" not in cleaned
    assert "FakePass#99" not in cleaned
    assert "C:\\Users" not in cleaned
    assert "/var/data" not in cleaned
    assert "model=e5" in cleaned

    err = ProviderError(
        "Failed https://api.example.com/v1?token=tok123; Authorization: Bearer tok123",
        provider="eu_api",
    )
    assert "tok123" not in str(err)
    assert "<redacted-credential>" in str(err)
