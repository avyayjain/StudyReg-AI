"""IdentityProvider and WorkerIdentityProvider protocols and implementations."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

import httpx
import jwt
from jwt import InvalidTokenError, PyJWK, PyJWTError

from studyreg.config import Settings
from studyreg.config.settings import _validate_endpoint_url
from studyreg.security.exceptions import AuthenticationError, AuthenticationUnavailableError
from studyreg.security.principals import VerifiedExternalIdentity, WorkerServicePrincipal

logger = logging.getLogger("studyreg.security.auth")

MAX_BEARER_TOKEN_BYTES = 16384
MAX_CLOCK_SKEW_SECONDS = 60
MIN_DEV_SECRET_LENGTH = 16
ALLOWED_OIDC_SIGNING_ALGORITHMS: tuple[str, ...] = (
    "RS256",
    "RS384",
    "RS512",
    "ES256",
    "ES384",
    "PS256",
    "PS384",
)
_ALLOWED_ALGS_SET = frozenset(ALLOWED_OIDC_SIGNING_ALGORITHMS)


@runtime_checkable
class IdentityProvider(Protocol):
    """Port for verifying human bearer credentials without coupling to a specific IdP."""

    def verify_bearer_token(
        self,
        token: str,
        *,
        now: datetime | None = None,
    ) -> VerifiedExternalIdentity:
        """Verify a bearer token and return normalized external identity claims."""


@runtime_checkable
class WorkerIdentityProvider(Protocol):
    """Port for authenticating internal worker service machine credentials."""

    def verify_worker_token(
        self,
        token: str,
        *,
        now: datetime | None = None,
    ) -> WorkerServicePrincipal:
        """Verify machine-to-machine credentials and return a WorkerServicePrincipal."""


def _validate_raw_token_shape(token: object) -> str:
    if not isinstance(token, str):
        raise AuthenticationError("Invalid bearer token.")
    stripped = token.strip()
    if not stripped or stripped != token:
        raise AuthenticationError("Invalid bearer token.")
    if len(stripped.encode("utf-8")) > MAX_BEARER_TOKEN_BYTES:
        raise AuthenticationError("Bearer token exceeds maximum allowed size.")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in stripped):
        raise AuthenticationError("Invalid bearer token.")
    if stripped.count(".") != 2:
        raise AuthenticationError("Malformed JWT token.")
    return stripped


def _parse_scopes_from_claims(payload: dict[str, Any]) -> frozenset[str]:
    scopes: set[str] = set()
    raw_scope = payload.get("scope")
    if isinstance(raw_scope, str):
        for part in raw_scope.split():
            cleaned = part.strip()
            if cleaned:
                scopes.add(cleaned)
    raw_scp = payload.get("scp")
    if isinstance(raw_scp, str):
        for part in raw_scp.split():
            cleaned = part.strip()
            if cleaned:
                scopes.add(cleaned)
    elif isinstance(raw_scp, list):
        for item in raw_scp:
            if isinstance(item, str) and item.strip():
                scopes.add(item.strip())
    return frozenset(scopes)


def _extract_verified_identity(payload: dict[str, Any]) -> VerifiedExternalIdentity:
    issuer = payload.get("iss")
    subject = payload.get("sub")
    exp_raw = payload.get("exp")

    if not isinstance(issuer, str) or not issuer.strip():
        raise AuthenticationError("Token missing valid issuer claim.")
    if not isinstance(subject, str) or not subject.strip() or len(subject.strip()) > 512:
        raise AuthenticationError("Token missing valid subject claim.")
    if isinstance(exp_raw, bool) or not isinstance(exp_raw, (int, float)):
        raise AuthenticationError("Token missing valid expiration claim.")

    iat_raw = payload.get("iat")
    nbf_raw = payload.get("nbf")
    azp_raw = payload.get("azp")
    client_raw = payload.get("client_id")

    issued_at = (
        datetime.fromtimestamp(float(iat_raw), tz=UTC)
        if isinstance(iat_raw, (int, float)) and not isinstance(iat_raw, bool)
        else None
    )
    not_before = (
        datetime.fromtimestamp(float(nbf_raw), tz=UTC)
        if isinstance(nbf_raw, (int, float)) and not isinstance(nbf_raw, bool)
        else None
    )
    azp = azp_raw.strip() if isinstance(azp_raw, str) and azp_raw.strip() else None
    client_id = client_raw.strip() if isinstance(client_raw, str) and client_raw.strip() else None

    return VerifiedExternalIdentity(
        issuer=issuer,
        external_subject=subject.strip(),
        expires_at=datetime.fromtimestamp(float(exp_raw), tz=UTC),
        issued_at=issued_at,
        not_before=not_before,
        authorized_party=azp,
        client_id=client_id,
        scopes=_parse_scopes_from_claims(payload),
    )


def _validate_injected_clock_claims(
    payload: dict[str, Any],
    *,
    now: datetime,
    clock_skew_seconds: int,
) -> None:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Injected `now` clock must be timezone-aware.")
    now_ts = now.astimezone(UTC).timestamp()

    exp_raw = payload.get("exp")
    if isinstance(exp_raw, bool) or not isinstance(exp_raw, (int, float)):
        raise AuthenticationError("Token missing valid expiration claim.")
    if float(exp_raw) + clock_skew_seconds <= now_ts:
        raise AuthenticationError("Token has expired.", error_code="EXPIRED_TOKEN")

    if "nbf" in payload and payload["nbf"] is not None:
        nbf_raw = payload["nbf"]
        if isinstance(nbf_raw, bool) or not isinstance(nbf_raw, (int, float)):
            raise AuthenticationError("Token contains invalid nbf claim.")
        if float(nbf_raw) - clock_skew_seconds > now_ts:
            raise AuthenticationError("Token is not yet valid.")


class OIDCJWKSIdentityProvider:
    """Production OIDC JWT verifier backed by cached remote JWKS and asymmetric allowlist."""

    def __init__(
        self,
        *,
        issuer_url: str,
        audience: str,
        jwks_url: str | None = None,
        jwks_cache_ttl_seconds: int = 300,
        http_timeout_seconds: float = 5.0,
        clock_skew_seconds: int = 30,
        require_https: bool = True,
        http_client_factory: Callable[[float], httpx.Client] | None = None,
        monotonic_clock: Callable[[], float] | None = None,
    ) -> None:
        if not issuer_url or not issuer_url.strip():
            raise AuthenticationUnavailableError("OIDC issuer is not configured.")
        if not audience or not audience.strip():
            raise AuthenticationUnavailableError("OIDC audience is not configured.")
        if not (0 <= clock_skew_seconds <= MAX_CLOCK_SKEW_SECONDS):
            raise AuthenticationUnavailableError(
                f"OIDC clock skew must be between 0 and {MAX_CLOCK_SKEW_SECONDS} seconds."
            )
        try:
            _validate_endpoint_url(
                issuer_url.strip(),
                field_name="OIDC_ISSUER_URL",
                require_https=require_https,
            )
            if jwks_url is not None:
                _validate_endpoint_url(
                    jwks_url.strip(),
                    field_name="OIDC_JWKS_URL",
                    require_https=require_https,
                )
        except ValueError:
            raise AuthenticationUnavailableError(
                "OIDC endpoint configuration is invalid."
            ) from None

        self._issuer_url = issuer_url.strip()
        self._audience = audience.strip()
        self._explicit_jwks_url = jwks_url.strip() if jwks_url else None
        self._discovered_jwks_url: str | None = self._explicit_jwks_url
        self._cache_ttl_seconds = max(1, int(jwks_cache_ttl_seconds))
        self._http_timeout_seconds = float(http_timeout_seconds)
        self._clock_skew_seconds = int(clock_skew_seconds)
        self._require_https = require_https
        self._http_client_factory = http_client_factory or (
            lambda timeout: httpx.Client(timeout=timeout, follow_redirects=False)
        )
        self._monotonic = monotonic_clock or time.monotonic

        self._lock = threading.Lock()
        self._cached_keys: dict[str, PyJWK] = {}
        self._cache_expires_at: float = float("-inf")

    def _fetch_json(self, url: str) -> dict[str, Any]:
        try:
            with self._http_client_factory(self._http_timeout_seconds) as client:
                response = client.get(url)
                response.raise_for_status()
                data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("OIDC metadata/JWKS request failed: %s", type(exc).__name__)
            raise AuthenticationUnavailableError(
                "Authentication provider is unavailable."
            ) from None
        if not isinstance(data, dict):
            raise AuthenticationUnavailableError(
                "Authentication provider returned invalid metadata."
            )
        return data

    def _resolve_jwks_url(self) -> str:
        if self._discovered_jwks_url is not None:
            return self._discovered_jwks_url

        discovery_url = f"{self._issuer_url.rstrip('/')}/.well-known/openid-configuration"
        metadata = self._fetch_json(discovery_url)
        discovered_issuer = metadata.get("issuer")
        jwks_uri = metadata.get("jwks_uri")
        if (
            not isinstance(discovered_issuer, str)
            or discovered_issuer != self._issuer_url
            or not isinstance(jwks_uri, str)
            or not jwks_uri.strip()
        ):
            raise AuthenticationUnavailableError("OIDC discovery metadata is invalid.")

        cleaned_jwks = jwks_uri.strip()
        try:
            _validate_endpoint_url(
                cleaned_jwks,
                field_name="OIDC_JWKS_URL",
                require_https=self._require_https,
            )
        except ValueError:
            raise AuthenticationUnavailableError("OIDC discovery JWKS URI is invalid.") from None

        self._discovered_jwks_url = cleaned_jwks
        return cleaned_jwks

    def _refresh_jwks_locked(self) -> dict[str, PyJWK]:
        jwks_url = self._resolve_jwks_url()
        payload = self._fetch_json(jwks_url)
        raw_keys = payload.get("keys")
        if not isinstance(raw_keys, list) or not raw_keys:
            raise AuthenticationUnavailableError("OIDC JWKS response contains no keys.")

        parsed_keys: dict[str, PyJWK] = {}
        for item in raw_keys:
            if not isinstance(item, dict):
                continue
            kid = item.get("kid")
            if not isinstance(kid, str) or not kid.strip():
                continue
            try:
                jwk_obj = PyJWK.from_dict(item)
            except PyJWTError:
                continue
            parsed_keys[kid.strip()] = jwk_obj

        if not parsed_keys:
            raise AuthenticationUnavailableError("OIDC JWKS response contains no usable keys.")

        self._cached_keys = parsed_keys
        self._cache_expires_at = self._monotonic() + self._cache_ttl_seconds
        return self._cached_keys

    def _get_signing_key(self, kid: str) -> PyJWK:
        with self._lock:
            now_mono = self._monotonic()
            cache_valid = bool(self._cached_keys) and now_mono < self._cache_expires_at
            if cache_valid and kid in self._cached_keys:
                return self._cached_keys[kid]

            refreshed = self._refresh_jwks_locked()
            signing_key = refreshed.get(kid)
            if signing_key is None:
                raise AuthenticationError("Token signing key is unrecognized.")
            return signing_key

    def verify_bearer_token(
        self,
        token: str,
        *,
        now: datetime | None = None,
    ) -> VerifiedExternalIdentity:
        """Verify an OIDC JWT using cached remote JWKS and asymmetric allowlist."""
        cleaned = _validate_raw_token_shape(token)
        try:
            header = jwt.get_unverified_header(cleaned)
        except PyJWTError as exc:
            raise AuthenticationError("Malformed JWT header.") from exc

        if not isinstance(header, dict):
            raise AuthenticationError("Malformed JWT header.")
        if "jku" in header or "x5u" in header:
            raise AuthenticationError("Token key-source headers are forbidden.")

        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in _ALLOWED_ALGS_SET:
            raise AuthenticationError("Unsupported JWT signing algorithm.")

        kid = header.get("kid")
        if not isinstance(kid, str) or not kid.strip():
            raise AuthenticationError("JWT header is missing required key ID.")

        signing_key = self._get_signing_key(kid.strip())
        verify_wall_clock = now is None

        try:
            payload = jwt.decode(
                cleaned,
                signing_key.key,
                algorithms=list(ALLOWED_OIDC_SIGNING_ALGORITHMS),
                audience=self._audience,
                issuer=self._issuer_url,
                leeway=timedelta(seconds=self._clock_skew_seconds),
                options={
                    "require": ["exp", "sub", "iss", "aud"],
                    "verify_signature": True,
                    "verify_exp": verify_wall_clock,
                    "verify_nbf": verify_wall_clock,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthenticationError("Token has expired.", error_code="EXPIRED_TOKEN") from exc
        except InvalidTokenError as exc:
            raise AuthenticationError("Invalid authentication token.") from exc

        if now is not None:
            _validate_injected_clock_claims(
                payload,
                now=now,
                clock_skew_seconds=self._clock_skew_seconds,
            )

        return _extract_verified_identity(payload)


class DevTokenIdentityProvider:
    """Development-only signed HS256 token verifier strictly blocked in production."""

    def __init__(
        self,
        *,
        app_env: str,
        signing_secret: str,
        issuer: str,
        audience: str,
        clock_skew_seconds: int = 30,
    ) -> None:
        if app_env.strip().lower() == "production":
            raise AuthenticationUnavailableError(
                "Development identity provider is forbidden in production."
            )
        if (
            not isinstance(signing_secret, str)
            or len(signing_secret.strip()) < MIN_DEV_SECRET_LENGTH
        ):
            raise AuthenticationUnavailableError(
                "DEV_AUTH_SECRET must be at least 16 characters when AUTH_PROVIDER='dev'."
            )
        if not (0 <= clock_skew_seconds <= MAX_CLOCK_SKEW_SECONDS):
            raise AuthenticationUnavailableError(
                f"Clock skew must be between 0 and {MAX_CLOCK_SKEW_SECONDS} seconds."
            )
        self._secret = signing_secret.strip()
        self._issuer = issuer.strip()
        self._audience = audience.strip()
        self._clock_skew_seconds = int(clock_skew_seconds)

    def verify_bearer_token(
        self,
        token: str,
        *,
        now: datetime | None = None,
    ) -> VerifiedExternalIdentity:
        """Verify a development-signed HS256 JWT token."""
        cleaned = _validate_raw_token_shape(token)
        try:
            header = jwt.get_unverified_header(cleaned)
        except PyJWTError as exc:
            raise AuthenticationError("Malformed JWT header.") from exc

        if not isinstance(header, dict) or header.get("alg") != "HS256":
            raise AuthenticationError("Invalid development token signing algorithm.")

        verify_wall_clock = now is None
        try:
            payload = jwt.decode(
                cleaned,
                self._secret,
                algorithms=["HS256"],
                audience=self._audience,
                issuer=self._issuer,
                leeway=timedelta(seconds=self._clock_skew_seconds),
                options={
                    "require": ["exp", "sub", "iss", "aud"],
                    "verify_signature": True,
                    "verify_exp": verify_wall_clock,
                    "verify_nbf": verify_wall_clock,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthenticationError("Token has expired.", error_code="EXPIRED_TOKEN") from exc
        except InvalidTokenError as exc:
            raise AuthenticationError("Invalid authentication token.") from exc

        if now is not None:
            _validate_injected_clock_claims(
                payload,
                now=now,
                clock_skew_seconds=self._clock_skew_seconds,
            )

        return _extract_verified_identity(payload)


class OIDCWorkerIdentityProvider:
    """Authenticates worker service client-credentials OIDC JWTs (never dev tokens)."""

    def __init__(
        self,
        *,
        oidc_provider: OIDCJWKSIdentityProvider,
        allowed_client_ids: Sequence[str],
        allowed_scopes: Sequence[str],
    ) -> None:
        clients = frozenset(c.strip() for c in allowed_client_ids if c and c.strip())
        scopes = frozenset(s.strip() for s in allowed_scopes if s and s.strip())
        if not clients or not scopes:
            raise AuthenticationUnavailableError(
                "Worker client allowlist and scopes must be configured."
            )
        self._oidc = oidc_provider
        self._allowed_client_ids = clients
        self._allowed_scopes = scopes

    def verify_worker_token(
        self,
        token: str,
        *,
        now: datetime | None = None,
    ) -> WorkerServicePrincipal:
        """Verify worker OIDC JWT, enforce allowed client_id/azp & narrow scopes."""
        identity = self._oidc.verify_bearer_token(token, now=now)
        client_id = identity.client_id or identity.authorized_party
        if not client_id or client_id not in self._allowed_client_ids:
            raise AuthenticationError(
                "Worker client identity is not authorized.",
                error_code="WORKER_CLIENT_UNAUTHORIZED",
            )
        granted_scopes = frozenset(identity.scopes & self._allowed_scopes)
        if not granted_scopes:
            raise AuthenticationError(
                "Worker token lacks permitted service scopes.",
                error_code="WORKER_SCOPE_MISSING",
            )
        return WorkerServicePrincipal(
            issuer=identity.issuer,
            service_subject=identity.external_subject,
            client_id=client_id,
            scopes=granted_scopes,
            token_expires_at=identity.expires_at,
        )


def issue_dev_token(
    *,
    signing_secret: str,
    subject: str,
    issuer: str = "https://dev-auth.studyreg.local",
    audience: str = "studyreg-api-dev",
    expires_at: datetime | None = None,
    not_before: datetime | None = None,
    extra_claims: dict[str, Any] | None = None,
    algorithm: str = "HS256",
) -> str:
    """Create signed development tokens safely for local development and tests."""
    now = datetime.now(UTC)
    exp = expires_at or (now + timedelta(minutes=15))
    payload: dict[str, Any] = {
        "iss": issuer,
        "aud": audience,
        "sub": subject,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    if not_before is not None:
        payload["nbf"] = int(not_before.timestamp())
    if extra_claims:
        for k, v in extra_claims.items():
            if k not in payload:
                payload[k] = v
    return jwt.encode(payload, signing_secret, algorithm=algorithm)


def create_human_identity_provider(
    settings: Settings,
    *,
    http_client_factory: Callable[[float], httpx.Client] | None = None,
    monotonic_clock: Callable[[], float] | None = None,
) -> IdentityProvider:
    """Instantiate the configured human IdentityProvider from validated Settings."""
    is_prod = settings.APP_ENV == "production"
    if settings.AUTH_PROVIDER == "dev":
        if is_prod:
            raise AuthenticationUnavailableError(
                "Development authentication provider is forbidden in production."
            )
        secret = (
            settings.DEV_AUTH_SECRET.get_secret_value()
            if settings.DEV_AUTH_SECRET is not None
            else ""
        )
        return DevTokenIdentityProvider(
            app_env=settings.APP_ENV,
            signing_secret=secret,
            issuer=settings.DEV_AUTH_ISSUER,
            audience=settings.DEV_AUTH_AUDIENCE,
            clock_skew_seconds=settings.OIDC_CLOCK_SKEW_SECONDS,
        )

    if not settings.OIDC_ISSUER_URL or not settings.OIDC_AUDIENCE:
        raise AuthenticationUnavailableError("OIDC authentication settings are incomplete.")

    return OIDCJWKSIdentityProvider(
        issuer_url=settings.OIDC_ISSUER_URL,
        audience=settings.OIDC_AUDIENCE,
        jwks_url=settings.OIDC_JWKS_URL,
        jwks_cache_ttl_seconds=settings.OIDC_JWKS_CACHE_TTL_SECONDS,
        http_timeout_seconds=settings.OIDC_HTTP_TIMEOUT_SECONDS,
        clock_skew_seconds=settings.OIDC_CLOCK_SKEW_SECONDS,
        require_https=is_prod,
        http_client_factory=http_client_factory,
        monotonic_clock=monotonic_clock,
    )


def create_worker_identity_provider(
    settings: Settings,
    *,
    http_client_factory: Callable[[float], httpx.Client] | None = None,
    monotonic_clock: Callable[[], float] | None = None,
) -> WorkerIdentityProvider:
    """Instantiate the worker OIDC verifier (strictly rejects dev tokens)."""
    is_prod = settings.APP_ENV == "production"
    if not settings.OIDC_ISSUER_URL or not settings.WORKER_OIDC_AUDIENCE:
        raise AuthenticationUnavailableError("Worker OIDC authentication is not configured.")

    worker_oidc = OIDCJWKSIdentityProvider(
        issuer_url=settings.OIDC_ISSUER_URL,
        audience=settings.WORKER_OIDC_AUDIENCE,
        jwks_url=settings.OIDC_JWKS_URL,
        jwks_cache_ttl_seconds=settings.OIDC_JWKS_CACHE_TTL_SECONDS,
        http_timeout_seconds=settings.OIDC_HTTP_TIMEOUT_SECONDS,
        clock_skew_seconds=settings.OIDC_CLOCK_SKEW_SECONDS,
        require_https=is_prod,
        http_client_factory=http_client_factory,
        monotonic_clock=monotonic_clock,
    )
    return OIDCWorkerIdentityProvider(
        oidc_provider=worker_oidc,
        allowed_client_ids=settings.WORKER_ALLOWED_CLIENT_IDS,
        allowed_scopes=settings.WORKER_ALLOWED_SCOPES,
    )
