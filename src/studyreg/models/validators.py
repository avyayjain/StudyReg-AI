"""Validation helpers for storage keys, checksums, and controlled model fields."""

from __future__ import annotations

import re
from typing import Any

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
DRIVE_PREFIX_PATTERN = re.compile(r"^[A-Za-z]:")


def validate_storage_key(value: str) -> str:
    """Validate that a document storage key is a safe relative POSIX-style path.

    Rejects empty strings, leading/trailing whitespace, control characters,
    backslashes, drive prefixes, absolute paths, empty segments, and `.` / `..`
    traversal components without performing filesystem resolution.
    """
    if not isinstance(value, str):
        raise ValueError("storage_key must be a string.")
    if not value or value != value.strip():
        raise ValueError("storage_key must be non-empty without leading or trailing whitespace.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("storage_key must not contain control characters.")
    if "\\" in value:
        raise ValueError("storage_key must use forward slashes only (backslashes are forbidden).")
    if value.startswith("/"):
        raise ValueError("storage_key must be a relative path, not absolute.")
    if DRIVE_PREFIX_PATTERN.match(value):
        raise ValueError("storage_key must not include a Windows drive prefix.")
    if value.endswith("/"):
        raise ValueError("storage_key must point to a file, not end with '/'.")

    segments = value.split("/")
    for segment in segments:
        if not segment:
            raise ValueError("storage_key must not contain empty path segments ('//').")
        if segment in {".", ".."}:
            raise ValueError("storage_key must not contain '.' or '..' traversal segments.")

    return value


def validate_sha256_checksum(value: str) -> str:
    """Normalize and validate a 64-character hexadecimal SHA-256 checksum."""
    if not isinstance(value, str):
        raise ValueError("sha256_checksum must be a string.")
    normalized = value.strip().lower()
    if not SHA256_PATTERN.match(normalized):
        raise ValueError("sha256_checksum must be exactly 64 hexadecimal characters.")
    return normalized


def validate_table_structured_data(value: dict[str, Any]) -> dict[str, Any]:
    """Validate JSONB structured table payload without assuming a header row."""
    if not isinstance(value, dict):
        raise ValueError("structured_data must be a JSON object.")
    rows = value.get("rows")
    if not isinstance(rows, list):
        raise ValueError("structured_data must contain a 'rows' list.")
    headers = value.get("headers")
    if headers is not None and not isinstance(headers, list):
        raise ValueError("structured_data 'headers' must be a list or null.")
    merged_cells = value.get("merged_cells")
    if merged_cells is not None and not isinstance(merged_cells, list):
        raise ValueError("structured_data 'merged_cells' must be a list or null.")
    return value


_URL_CREDENTIAL_PATTERN = re.compile(r"://[^/\s:@]+:[^/\s@]+@")
_SENSITIVE_QUERY_PARAMS = {
    "api_key",
    "apikey",
    "access_token",
    "token",
    "client_secret",
    "secret",
    "password",
    "passwd",
}
_WINDOWS_PATH_PATTERN = re.compile(r"[A-Za-z]:\\[^\s\"']+")
_POSIX_PATH_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])/(?:home|Users|var|etc|tmp|app|opt|data)/[^\s\"']*"
)
_SENSITIVE_METADATA_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "secret_key",
        "token",
        "api_key",
        "database_url",
        "migration_url",
        "file_path",
        "full_path",
        "email",
        "student_id",
        "matrikelnummer",
    }
)


def sanitize_error_message(message: str | None, *, max_length: int = 500) -> str | None:
    """Scrub URL credentials, sensitive query parameters, and filesystem paths."""
    if message is None:
        return None

    if not isinstance(message, str):
        raise ValueError("Error or event message must be a string or None.")

    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    def redact_url(match: re.Match[str]) -> str:
        raw_url = match.group(0)
        try:
            parts = urlsplit(raw_url)
            query = [
                (key, "***" if key.lower() in _SENSITIVE_QUERY_PARAMS else value)
                for key, value in parse_qsl(parts.query, keep_blank_values=True)
            ]
            return urlunsplit(
                (
                    parts.scheme,
                    parts.netloc,
                    parts.path,
                    urlencode(query),
                    parts.fragment,
                )
            )
        except ValueError:
            return "<redacted-url>"

    url_pattern = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)

    cleaned = url_pattern.sub(redact_url, message.strip())
    cleaned = _URL_CREDENTIAL_PATTERN.sub("://***:***@", cleaned)
    cleaned = _WINDOWS_PATH_PATTERN.sub("<redacted-path>", cleaned)
    cleaned = _POSIX_PATH_PATTERN.sub("<redacted-path>", cleaned)

    if len(cleaned) > max_length:
        cleaned = f"{cleaned[: max_length - 3]}..."

    return cleaned


def sanitize_event_metadata(value: dict[str, Any] | None) -> dict[str, Any] | None:
    """Recursively redact sensitive keys and filesystem paths in event JSONB metadata."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("IngestionEvent metadata must be a JSON object or None.")

    def _clean(item: Any) -> Any:
        if isinstance(item, dict):
            result: dict[str, Any] = {}
            for key, val in item.items():
                key_str = str(key)
                if key_str.lower() in _SENSITIVE_METADATA_KEYS:
                    result[key_str] = "***"
                else:
                    result[key_str] = _clean(val)
            return result
        if isinstance(item, list):
            return [_clean(elem) for elem in item]
        if isinstance(item, str):
            return sanitize_error_message(item, max_length=1000)
        return item

    return _clean(value)


_DISALLOWED_TELEMETRY_KEYS: frozenset[str] = frozenset(
    {
        "prompt",
        "prompts",
        "system_prompt",
        "messages",
        "context",
        "context_chunks",
        "raw_question",
        "question",
        "document_text",
        "verbatim_excerpt",
        "full_text",
        "content",
    }
)


def build_storage_key_check_sql(column_name: str) -> str:
    """Return PostgreSQL CHECK constraint SQL enforcing safe relative storage keys."""
    return (
        f"char_length({column_name}) > 0 "
        f"AND {column_name} !~ '(^[[:space:]]|[[:space:]]$)' "
        f"AND {column_name} !~ '[[:cntrl:]]' "
        f"AND {column_name} !~ '\\\\' "
        f"AND {column_name} !~ '^[A-Za-z]:' "
        f"AND {column_name} !~ '(^/|/$|//)' "
        f"AND {column_name} !~ '(^|/)\\.\\.?(/|$)'"
    )


def sanitize_scrubbed_text(
    value: str | None,
    *,
    field_name: str,
    max_length: int,
    required: bool,
) -> str | None:
    """Strip, length-check, and deterministically scrub PII from user-supplied text."""
    from studyreg.security import scrub_pii

    if value is None:
        if required:
            raise ValueError(f"{field_name} must not be None.")
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string.")

    stripped = value.strip()
    if not stripped:
        if required:
            raise ValueError(f"{field_name} must not be empty.")
        return None
    if len(stripped) > max_length:
        raise ValueError(f"{field_name} exceeds maximum length of {max_length} characters.")

    scrubbed = scrub_pii(stripped)
    if scrubbed is None or not scrubbed.strip():
        if required:
            raise ValueError(f"{field_name} must not be empty.")
        return None

    normalized = scrubbed.strip()
    if len(normalized) > max_length:
        # Redaction placeholders can slightly lengthen near-limit strings; cap safely.
        normalized = normalized[:max_length].rstrip()
    return normalized


def sanitize_retrieval_metadata(metadata: dict[str, Any] | None) -> dict[str, Any] | None:
    """Validate and sanitize structured retrieval telemetry without prompts or document dumps."""
    if metadata is None:
        return None
    if not isinstance(metadata, dict):
        raise ValueError("retrieval_metadata must be a JSON object when provided.")

    def _check_keys(obj: Any) -> None:
        if isinstance(obj, dict):
            for key, item in obj.items():
                if str(key).lower() in _DISALLOWED_TELEMETRY_KEYS:
                    raise ValueError(
                        f"retrieval_metadata must not store disallowed raw key {key!r}."
                    )
                _check_keys(item)
        elif isinstance(obj, list):
            for item in obj:
                _check_keys(item)

    def _scrub_values(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {k: _scrub_values(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_scrub_values(item) for item in obj]
        if isinstance(obj, str):
            from studyreg.security import scrub_pii

            return scrub_pii(obj)
        return obj

    _check_keys(metadata)
    sanitized = sanitize_event_metadata(metadata)
    return _scrub_values(sanitized)


def validate_optional_worker_id(value: str | None) -> str | None:
    """Validate optional worker identifier (None or non-blank <= 128 chars)."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError("worker_id must be a non-empty string when provided.")
    normalized = value.strip()
    if len(normalized) > 128:
        raise ValueError("worker_id must not exceed 128 characters.")
    return normalized


def validate_non_negative_int(value: int | None, *, field_name: str, required: bool) -> int | None:
    """Validate non-boolean non-negative integers for counts and latency metrics."""
    if value is None:
        if required:
            raise ValueError(f"{field_name} must not be None.")
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer.")
    return value
