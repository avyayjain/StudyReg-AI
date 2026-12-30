"""Stdlib scrypt password hashing, policy validation, and session token helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets

LOCAL_AUTH_ISSUER = "studyreg://local"
SESSION_COOKIE_NAME = "studyreg_session"
CSRF_COOKIE_NAME = "studyreg_csrf"
CSRF_HEADER_NAME = "x-csrf-token"

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_email(raw: str) -> str:
    """Lowercase and validate an email address format."""
    cleaned = raw.strip().lower()
    if len(cleaned) > 320 or not _EMAIL_RE.match(cleaned):
        raise ValueError("Please enter a valid email address.")
    return cleaned


def validate_password_policy(password: str) -> None:
    """Enforce baseline password strength without restricting legitimate passphrases."""
    if len(password) < 10:
        raise ValueError("Password must be at least 10 characters long.")
    if len(password) > 128:
        raise ValueError("Password must not exceed 128 characters.")
    if not any(ch.isalpha() for ch in password) or not any(ch.isdigit() for ch in password):
        raise ValueError("Password must contain at least one letter and one digit.")


def hash_password(password: str) -> str:
    """Hash `password` using stdlib `hashlib.scrypt` with a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    hash_b64 = base64.b64encode(derived).decode("ascii")
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_b64}${hash_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify `password` against a stored `scrypt` hash using constant-time comparison."""
    try:
        scheme, n_s, r_s, p_s, salt_b64, expected_b64 = stored_hash.split("$", 5)
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected = base64.b64decode(expected_b64.encode("ascii"))
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=len(expected),
        )
        return hmac.compare_digest(derived, expected)
    except (ValueError, TypeError):
        return False


def generate_session_token() -> str:
    """Generate a cryptographically random opaque session cookie token."""
    return secrets.token_urlsafe(32)


def hash_session_token(raw_token: str) -> str:
    """Hash raw session token with SHA-256 before database lookup or storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_csrf_token() -> str:
    """Generate a cryptographically random CSRF token bound to an auth session."""
    return secrets.token_hex(24)


def verify_csrf_token(supplied: str | None, expected: str) -> bool:
    """Constant-time comparison for CSRF header vs session-stored token."""
    if not supplied or not expected:
        return False
    return hmac.compare_digest(supplied.strip(), expected)
