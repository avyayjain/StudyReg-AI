"""Unit tests for Task 8C PII-safe logging, exception scrubbing, and provider boundaries."""

from __future__ import annotations

import io
import logging
import traceback

import pytest

from studyreg.api import main as api_main
from studyreg.config import Settings
from studyreg.providers import (
    LLMGenerationRequest,
    LLMMessage,
    MockLLMClient,
    OutboundLLMRequest,
    ProviderConfigurationError,
    ProviderError,
    ProviderExecutionError,
    prepare_outbound_llm_request,
)
from studyreg.security import (
    REDACTED_EMAIL,
    REDACTED_IBAN,
    REDACTED_PHONE,
    REDACTED_STUDENT_ID,
    PIISafeLoggingFilter,
    get_pii_safe_logger,
    install_pii_safe_logging,
    sanitize_log_text,
)

pytestmark = pytest.mark.unit


def _make_captured_logger(name: str) -> tuple[logging.Logger, io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s:%(name)s:%(message)s"))
    logger = logging.getLogger(name)
    logger.handlers.clear()
    logger.filters.clear()
    logger.propagate = False
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    install_pii_safe_logging(logger)
    return logger, stream


def test_logging_filter_scrubs_pii_preserves_diagnostics_and_is_idempotent() -> None:
    """Logger filter redacts student PII while preserving non-sensitive diagnostics."""
    logger, stream = _make_captured_logger("studyreg.test.pii_log")
    first = install_pii_safe_logging(logger)
    second = install_pii_safe_logging(logger)
    assert first is second
    assert sum(isinstance(f, PIISafeLoggingFilter) for f in logger.filters) == 1

    logger.info(
        "Request req-42 status=200 duration_ms=12 for %s phone %s IBAN %s MatrNr %s (§ 14 PO 2022)",
        "student.test@example.de",
        "+49 30 12345678",
        "DE89 3704 0044 0532 0130 00",
        "Matrikelnummer 7654321",
    )

    output = stream.getvalue()
    assert "student.test@example.de" not in output
    assert "+49 30 12345678" not in output
    assert "DE89 3704 0044 0532 0130 00" not in output
    assert "7654321" not in output
    assert REDACTED_EMAIL in output
    assert REDACTED_PHONE in output
    assert REDACTED_IBAN in output
    assert REDACTED_STUDENT_ID in output
    assert "req-42" in output
    assert "status=200" in output
    assert "duration_ms=12" in output
    assert "§ 14 PO 2022" in output


def test_logging_filter_scrubs_structured_fields_credentials_paths_and_exceptions() -> None:
    """Structured extra fields, URL credentials, paths, and exc_info are sanitized."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    recorded_extras: list[logging.LogRecord] = []

    class _CaptureFilter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            recorded_extras.append(record)
            return True

    logger = get_pii_safe_logger("studyreg.test.structured_log")
    logger.handlers.clear()
    logger.propagate = False
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    logger.addFilter(_CaptureFilter())

    try:
        raise ValueError(
            "Upstream rejected student@example.org via "
            "postgresql+psycopg://studyreg_app:SecretPw#9@localhost:5432/studyreg_ai "
            r"Authorization: Bearer tok-secret-99 file=C:\Users\bob\reg.pdf"
        )
    except ValueError:
        logger.exception(
            "Query failed password=InlineSecret1 token=abc123",
            extra={
                "request_id": "req-99",
                "duration_ms": 42,
                "password": "DoNotLogPassword",
                "api_key": "sk-do-not-log",
                "details": {
                    "note": "Contact +49 89 98765432 or IBAN DE89 3704 0044 0532 0130 00",
                    "tags": ["§ 8 Abs. 1", "helper@example.edu"],
                },
            },
        )

    output = stream.getvalue()
    assert "student@example.org" not in output
    assert "SecretPw#9" not in output
    assert "tok-secret-99" not in output
    assert "InlineSecret1" not in output
    assert "abc123" not in output
    assert r"C:\Users\bob\reg.pdf" not in output
    assert REDACTED_EMAIL in output
    assert "<redacted-credential>" in output
    assert "<redacted-path>" in output
    assert "Query failed" in output

    assert len(recorded_extras) == 1
    rec = recorded_extras[0]
    assert rec.__dict__["request_id"] == "req-99"
    assert rec.__dict__["duration_ms"] == 42
    assert rec.__dict__["password"] == "***"
    assert rec.__dict__["api_key"] == "***"
    assert rec.__dict__["details"] == {
        "note": f"Contact {REDACTED_PHONE} or IBAN {REDACTED_IBAN}",
        "tags": ["§ 8 Abs. 1", REDACTED_EMAIL],
    }


def test_logging_filter_failure_never_leaks_original_or_recurses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If PII scrubbing raises inside filter(), original PII never leaks and no recursion occurs."""
    from studyreg.security import logging as sec_logging

    logger, stream = _make_captured_logger("studyreg.test.failing_filter")

    def _boom(_text: str | None, **_kwargs: object) -> str | None:
        raise RuntimeError("boom with student@example.de and Matrikelnummer 9998887")

    monkeypatch.setattr(sec_logging, "scrub_pii", _boom)

    logger.error(
        "Raw student question from secret.person@example.de (DE89 3704 0044 0532 0130 00)",
        extra={"student_note": "phone +49 30 9876543"},
    )

    output = stream.getvalue()
    assert "[LOG_MESSAGE_REDACTION_FAILED]" in output
    assert "secret.person@example.de" not in output
    assert "DE89 3704 0044 0532 0130 00" not in output
    assert "student@example.de" not in output
    assert "9998887" not in output
    assert sanitize_log_text("") == ""
    assert sanitize_log_text(None) is None


def test_descendant_logger_records_are_scrubbed_before_configured_handlers() -> None:
    """Descendant logger messages (e.g., studyreg.api.routes.health) are scrubbed at handlers."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s:%(name)s:%(message)s"))

    studyreg_logger = logging.getLogger("studyreg")
    child_logger = logging.getLogger("studyreg.api.routes.health")
    old_level = studyreg_logger.level
    studyreg_logger.addHandler(handler)
    studyreg_logger.setLevel(logging.INFO)
    child_logger.filters.clear()

    cfg = Settings(
        _env_file=None,
        APP_ENV="test",
        SECRET_KEY="descendant-log-filter-secret",
        DATABASE_USER="studyreg_app",
        DATABASE_PASS="TestAppPass#123",
        MIGRATION_USER="studyreg_migrator",
        MIGRATION_PASS="TestMigPass#123",
    )
    try:
        api_main.create_app(cfg)
        api_main.create_app(cfg)
        assert sum(isinstance(f, PIISafeLoggingFilter) for f in handler.filters) == 1

        child_logger.info(
            "Health probe note from child.user@example.de tel +49 30 12345678 "
            "Matrikelnummer 1234567 IBAN DE89 3704 0044 0532 0130 00"
        )
    finally:
        studyreg_logger.removeHandler(handler)
        studyreg_logger.setLevel(old_level)

    output = stream.getvalue()
    assert "child.user@example.de" not in output
    assert "+49 30 12345678" not in output
    assert "1234567" not in output
    assert "DE89 3704 0044 0532 0130 00" not in output
    assert REDACTED_EMAIL in output
    assert REDACTED_PHONE in output
    assert REDACTED_STUDENT_ID in output
    assert REDACTED_IBAN in output


def test_logging_filter_sanitizes_stack_info_and_handles_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """record.stack_info is sanitized via the log pipeline and never leaks on failure."""
    from studyreg.security import logging as sec_logging

    logger, stream = _make_captured_logger("studyreg.test.stack_info")
    logger.info("Diagnostic event", stack_info=True)
    assert "Stack (most recent call last):" in stream.getvalue()

    log_filter = PIISafeLoggingFilter()
    constructed = logging.LogRecord(
        name="studyreg.test.stack_info",
        level=logging.ERROR,
        pathname="module.py",
        lineno=10,
        msg="Diagnostic failure",
        args=(),
        exc_info=None,
        sinfo=(
            'Stack (most recent call last):\n  File "C:\\Users\\demo\\secret.py", line 12\n'
            "    student@example.de Authorization: Bearer tok-999 phone +49 30 12345678"
        ),
    )
    assert log_filter.filter(constructed) is True
    assert constructed.stack_info is not None
    assert "student@example.de" not in constructed.stack_info
    assert "tok-999" not in constructed.stack_info
    assert "+49 30 12345678" not in constructed.stack_info
    assert r"C:\Users\demo" not in constructed.stack_info
    assert REDACTED_EMAIL in constructed.stack_info
    assert "<redacted-credential>" in constructed.stack_info
    assert REDACTED_PHONE in constructed.stack_info
    assert "Stack (most recent call last):" in constructed.stack_info

    monkeypatch.setattr(
        sec_logging,
        "sanitize_log_text",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("sensitive-stack-leak")),
    )
    failing_record = logging.LogRecord(
        name="studyreg.test.stack_info",
        level=logging.ERROR,
        pathname="module.py",
        lineno=10,
        msg="Msg",
        args=(),
        exc_info=None,
        sinfo="RAW_SENSITIVE_STACK_secret.person@example.de",
    )
    assert log_filter.filter(failing_record) is True
    assert failing_record.stack_info == "[STACK_INFO_REDACTION_FAILED]"
    assert "RAW_SENSITIVE_STACK" not in failing_record.stack_info
    assert "secret.person@example.de" not in failing_record.stack_info


def test_prepare_outbound_llm_request_protects_user_pii_and_preserves_evidence() -> None:
    """Outbound boundary scrubs user messages only, leaving original request & evidence intact."""
    system_prompt = (
        "Beantworte Fragen ausschließlich anhand der bereitgestellten Prüfungsordnung. "
        "Offizieller Kontakt im Dokument: pruefungsamt@example.uni-beispiel.de."
    )
    official_chunk = (
        "§ 14 Abs. 2 FPO Informatik (PO 2022): Die Anmeldung erfolgt schriftlich beim "
        "Prüfungsausschuss (Tel. +49 30 55500011, Konto DE89 3704 0044 0532 0130 00)."
    )
    raw_user_question = (
        "Hallo, ich bin studierende@example.de, Matrikelnummer 1234567, Tel +49 176 12345678, "
        "IBAN DE89 3704 0044 0532 0130 00. Darf ich die Prüfung wiederholen?"
    )
    original_request = LLMGenerationRequest(
        system_prompt=system_prompt,
        messages=[
            LLMMessage(role="system", content="Developer instruction: cite § and page."),
            LLMMessage(role="user", content=raw_user_question),
            LLMMessage(role="assistant", content="Bitte geben Sie die betroffene PO an."),
            LLMMessage(role="user", content="PO 2022, bitte Antwort an fallback@example.org."),
        ],
        context_chunks=[official_chunk],
        temperature=0.1,
        max_tokens=256,
        timeout_seconds=15.0,
        stop_sequences=["END"],
    )

    outbound = prepare_outbound_llm_request(original_request, target_provider="eu_api")

    assert isinstance(outbound, OutboundLLMRequest)
    assert isinstance(outbound.request, LLMGenerationRequest)
    assert outbound.boundary_applied is True
    assert outbound.target_provider == "eu_api"
    assert outbound.scrubbed_user_message_count == 2

    # Original request and student messages remain completely untouched.
    assert original_request.messages[1].content == raw_user_question
    assert "studierende@example.de" in original_request.messages[1].content
    assert "fallback@example.org" in original_request.messages[3].content
    assert outbound.request is not original_request

    # System prompt, system/assistant turns, roles, order, evidence, and settings remain intact.
    assert outbound.request.system_prompt == system_prompt
    assert outbound.request.context_chunks == [official_chunk]
    assert [m.role for m in outbound.request.messages] == ["system", "user", "assistant", "user"]
    assert outbound.request.messages[0].content == "Developer instruction: cite § and page."
    assert outbound.request.messages[2].content == "Bitte geben Sie die betroffene PO an."
    assert outbound.request.temperature == 0.1
    assert outbound.request.max_tokens == 256
    assert outbound.request.timeout_seconds == 15.0
    assert outbound.request.stop_sequences == ["END"]

    # Outbound user turns have supported PII scrubbed.
    first_user_out = outbound.request.messages[1].content
    second_user_out = outbound.request.messages[3].content
    assert "studierende@example.de" not in first_user_out
    assert "1234567" not in first_user_out
    assert "+49 176 12345678" not in first_user_out
    assert "DE89 3704 0044 0532 0130 00" not in first_user_out
    assert REDACTED_EMAIL in first_user_out
    assert REDACTED_STUDENT_ID in first_user_out
    assert REDACTED_PHONE in first_user_out
    assert REDACTED_IBAN in first_user_out
    assert "Darf ich die Prüfung wiederholen?" in first_user_out
    assert second_user_out == f"PO 2022, bitte Antwort an {REDACTED_EMAIL}."

    # Local/mock provider behavior is unchanged and boundary rejects non-external targets.
    mock_client = MockLLMClient()
    mock_response = mock_client.generate(original_request)
    assert "fallback@example.org" in mock_response.text

    for non_external in ("mock", "local", "   "):
        with pytest.raises(ProviderConfigurationError):
            prepare_outbound_llm_request(original_request, target_provider=non_external)


@pytest.mark.parametrize("bad_target", [" MOCK ", "MOCK", "Local", "LOCAL", "", "   "])
def test_prepare_outbound_llm_request_rejects_normalized_internal_or_blank_providers(
    bad_target: str,
) -> None:
    """Case- and whitespace-normalized internal or blank targets are explicitly rejected."""
    req = LLMGenerationRequest(messages=[LLMMessage(role="user", content="Hallo PO 2022?")])
    with pytest.raises(ProviderConfigurationError):
        prepare_outbound_llm_request(req, target_provider=bad_target)


@pytest.mark.parametrize("raw_target", ["eu_api", " EU_API ", "Eu_Api"])
def test_prepare_outbound_llm_request_normalizes_external_provider_identifier(
    raw_target: str,
) -> None:
    """External target_provider values are trimmed and lowercased consistently."""
    req = LLMGenerationRequest(messages=[LLMMessage(role="user", content="Hallo PO 2022?")])
    outbound = prepare_outbound_llm_request(req, target_provider=raw_target)
    assert outbound.target_provider == "eu_api"


def test_prepare_outbound_llm_request_scrub_failure_does_not_leak_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Boundary scrub failures raise ProviderExecutionError without leaking raw question text."""
    from studyreg.providers import boundary as provider_boundary

    raw_question = "Secret student text: confidential.user@example.de Matrikelnummer 8877665"
    req = LLMGenerationRequest(messages=[LLMMessage(role="user", content=raw_question)])

    def _fail(_text: str | None, **_kwargs: object) -> str | None:
        raise RuntimeError(f"boom {raw_question}")

    monkeypatch.setattr(provider_boundary, "scrub_pii", _fail)

    with pytest.raises(ProviderExecutionError) as exc_info:
        prepare_outbound_llm_request(req, target_provider="eu_api")

    exc = exc_info.value
    rendered_tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    assert exc.error_code == "OUTBOUND_SCRUB_ERROR"
    assert exc.__cause__ is None
    assert exc.__suppress_context__ is True
    assert "Failed to scrub outbound user message before external provider handoff." in str(exc)
    assert "confidential.user@example.de" not in str(exc)
    assert "8877665" not in str(exc)
    assert "confidential.user@example.de" not in rendered_tb
    assert "8877665" not in rendered_tb
    assert raw_question not in rendered_tb


def test_provider_error_and_api_logger_scrub_pii_and_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ProviderError scrubs PII alongside secrets, and FastAPI app installs PII log filter."""
    from studyreg.providers import exceptions as provider_exceptions

    err = ProviderError(
        "Request for student@example.de failed at "
        "https://api.example.com/v1?api_key=sk-123 "
        r"Authorization: Bearer tok-999 C:\Users\demo\doc.pdf IBAN DE89 3704 0044 0532 0130 00",
        provider="eu_api",
    )
    msg = str(err)
    assert "student@example.de" not in msg
    assert "sk-123" not in msg
    assert "tok-999" not in msg
    assert r"C:\Users\demo" not in msg
    assert "DE89 3704 0044 0532 0130 00" not in msg
    assert REDACTED_EMAIL in msg
    assert REDACTED_IBAN in msg
    assert "<redacted-credential>" in msg
    assert "<redacted-path>" in msg

    monkeypatch.setattr(
        provider_exceptions,
        "scrub_pii",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("secret@example.de")),
    )
    fallback_err = ProviderError("Raw PII user@example.de", provider="eu_api")
    assert str(fallback_err) == "Provider error."

    cfg = Settings(
        _env_file=None,
        APP_ENV="test",
        SECRET_KEY="api-log-filter-test-secret",
        DATABASE_USER="studyreg_app",
        DATABASE_PASS="TestAppPass#123",
        MIGRATION_USER="studyreg_migrator",
        MIGRATION_PASS="TestMigPass#123",
    )
    api_main.create_app(cfg)
    assert any(isinstance(f, PIISafeLoggingFilter) for f in api_main.logger.filters)
