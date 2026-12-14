"""PII-safe and secret-safe logging helpers and standard library Filter."""

from __future__ import annotations

import logging
import re
import traceback
from typing import Any

from studyreg.models.validators import sanitize_error_message
from studyreg.security.pii import scrub_pii

_BEARER_OR_HEADER_PATTERN = re.compile(
    r"(?i)(?:(?:authorization|x-api-key|api-key)\s*:\s*(?:bearer\s+)?[^\s,;]+|bearer\s+\S+)"
)
_KV_SECRET_PATTERN = re.compile(
    r"(?i)(?<![?&])\b(password|passwd|secret|secret_key|client_secret|"
    r"access_token|refresh_token|api_key|apikey|token)\b(\s*[=:]\s*)([^\s,;\"']+)"
)

_SENSITIVE_LOG_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "secret_key",
        "client_secret",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "api_key",
        "apikey",
        "authorization",
        "auth_header",
        "x_api_key",
        "database_url",
        "migration_url",
        "dsn",
        "connection_string",
        "credentials",
        "private_key",
        "email",
        "phone",
        "iban",
        "student_id",
        "matrikelnummer",
    }
)

_STANDARD_LOG_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "message",
        "module",
        "msecs",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


def sanitize_log_text(text: str | None, *, max_length: int = 4000) -> str | None:
    """Scrub URL credentials, headers, key=value secrets, paths, and PII from log text."""
    if text is None:
        return None
    if not isinstance(text, str):
        raise TypeError("sanitize_log_text expects a str or None.")
    if not text:
        return ""

    cleaned = sanitize_error_message(text, max_length=max_length)
    if cleaned is None:
        return None
    cleaned = _BEARER_OR_HEADER_PATTERN.sub("<redacted-credential>", cleaned)
    cleaned = _KV_SECRET_PATTERN.sub(r"\1\2***", cleaned)
    scrubbed = scrub_pii(cleaned)
    return scrubbed


def _sanitize_structured_value(value: Any, *, _depth: int = 0) -> Any:
    """Recursively scrub string-valued structured logging fields safely."""
    if _depth > 8:
        return "[TRUNCATED]"
    if isinstance(value, str):
        return sanitize_log_text(value)
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if key_str.lower() in _SENSITIVE_LOG_KEYS:
                result[key_str] = "***"
            else:
                result[key_str] = _sanitize_structured_value(v, _depth=_depth + 1)
        return result
    if isinstance(value, list):
        return [_sanitize_structured_value(item, _depth=_depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(_sanitize_structured_value(item, _depth=_depth + 1) for item in value)
    return value


class PIISafeLoggingFilter(logging.Filter):
    """Logging filter that scrubs supported PII and secrets without recursive logging.

    Note: Regex-based scrubbing reduces exposure risk in logs and telemetry,
    but does not guarantee complete anonymization of arbitrary free-form text.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        # Never call any logger inside filter() to avoid recursive logging loops,
        # and never expose raw input values if scrubbing raises unexpectedly.
        try:
            rendered = record.getMessage()
            scrubbed_msg = sanitize_log_text(rendered)
            record.msg = scrubbed_msg if scrubbed_msg is not None else ""
            record.args = ()
        except Exception:
            record.msg = "[LOG_MESSAGE_REDACTION_FAILED]"
            record.args = ()

        if isinstance(record.exc_text, str):
            try:
                sanitized_exc = sanitize_log_text(record.exc_text)
                record.exc_text = (
                    sanitized_exc if sanitized_exc is not None else "[EXCEPTION_REDACTION_FAILED]"
                )
            except Exception:
                record.exc_text = "[EXCEPTION_REDACTION_FAILED]"

        if record.exc_info:
            exc_info = record.exc_info
            exc_type = exc_info[0] if isinstance(exc_info, tuple) and len(exc_info) >= 1 else None
            exc_name = getattr(exc_type, "__name__", "Exception")
            try:
                if isinstance(exc_info, tuple) and len(exc_info) == 3 and exc_info[0] is not None:
                    formatted = "".join(traceback.format_exception(*exc_info)).rstrip()
                    sanitized_tb = sanitize_log_text(formatted)
                    record.exc_text = (
                        sanitized_tb
                        if sanitized_tb is not None
                        else f"{exc_name}: [EXCEPTION_REDACTION_FAILED]"
                    )
                else:
                    record.exc_text = "[EXCEPTION_REDACTION_FAILED]"
            except Exception:
                record.exc_text = f"{exc_name}: [EXCEPTION_REDACTION_FAILED]"
            finally:
                record.exc_info = None

        extra_keys = [k for k in record.__dict__ if k not in _STANDARD_LOG_RECORD_ATTRS]
        for key in extra_keys:
            try:
                if key.lower() in _SENSITIVE_LOG_KEYS:
                    record.__dict__[key] = "***"
                else:
                    record.__dict__[key] = _sanitize_structured_value(record.__dict__[key])
            except Exception:
                record.__dict__[key] = "[LOG_FIELD_REDACTION_FAILED]"

        if isinstance(record.stack_info, str):
            try:
                sanitized_stack = sanitize_log_text(record.stack_info)
                record.stack_info = (
                    sanitized_stack
                    if sanitized_stack is not None
                    else "[STACK_INFO_REDACTION_FAILED]"
                )
            except Exception:
                record.stack_info = "[STACK_INFO_REDACTION_FAILED]"
        elif record.stack_info is not None:
            record.stack_info = "[STACK_INFO_REDACTION_FAILED]"

        return True


def _add_filter_to_target(target: logging.Logger | logging.Handler) -> PIISafeLoggingFilter:
    for existing in target.filters:
        if isinstance(existing, PIISafeLoggingFilter):
            return existing

    log_filter = PIISafeLoggingFilter()
    target.addFilter(log_filter)
    return log_filter


def install_pii_safe_logging(
    target: logging.Logger | logging.Handler,
    *,
    include_descendants: bool = True,
    include_ancestor_handlers: bool = True,
) -> PIISafeLoggingFilter:
    """Attach PIISafeLoggingFilter idempotently to a Handler or Logger hierarchy.

    When `target` is a non-root Logger:
    - Protects `target` and its attached handlers.
    - When `include_descendants` is True, protects currently registered descendant
      loggers (`<target.name>.*`) and all handlers attached directly to them,
      even when a descendant sets `propagate = False`.
    - When `include_ancestor_handlers` is True, protects handlers on non-root
      ancestors along the active propagation chain without mutating root or
      unrelated third-party logger handlers.

    Loggers or handlers created and attached later outside this helper are not
    automatically protected unless registered explicitly.
    """
    primary_filter = _add_filter_to_target(target)
    if not isinstance(target, logging.Logger):
        return primary_filter

    for handler in target.handlers:
        _add_filter_to_target(handler)

    if include_descendants and target.name != "root":
        prefix = f"{target.name}."
        for obj in list(logging.Logger.manager.loggerDict.values()):
            if isinstance(obj, logging.Logger) and obj.name.startswith(prefix):
                _add_filter_to_target(obj)
                for handler in obj.handlers:
                    _add_filter_to_target(handler)

    if include_ancestor_handlers and target.name != "root":
        root_logger = logging.getLogger()
        current: logging.Logger | None = target
        while current is not None and current is not root_logger:
            for handler in current.handlers:
                _add_filter_to_target(handler)
            if not current.propagate:
                break
            current = current.parent

    return primary_filter


def get_pii_safe_logger(name: str) -> logging.Logger:
    """Return a named logger with PIISafeLoggingFilter installed idempotently."""
    target = logging.getLogger(name)
    install_pii_safe_logging(target)
    return target
