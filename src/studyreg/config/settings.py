"""Centralized application configuration powered by Pydantic Settings."""

from __future__ import annotations

import ipaddress
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import URL

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"

VALID_LOG_LEVELS = frozenset({"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"})
SCHEMA_EMBEDDING_DIMENSIONS = 384
MAX_EMBEDDING_DIMENSIONS = 4096
MAX_PROVIDER_TIMEOUT_SECONDS = 300.0
IDENTIFIER_PATTERN = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
DNS_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
MAX_DNS_HOSTNAME_LENGTH = 253
PLACEHOLDER_SUBSTRINGS = (
    "change_me",
    "changeme",
    "enter_app_password",
    "enter_migrator_password",
    "replace_with",
    "generate_a_secure_secret",
    "placeholder",
    "replace_me",
)
DISALLOWED_PRODUCTION_SECRETS = frozenset(
    {"password", "secret", "admin", "root", "postgres", "changeme"}
)


def _validate_dns_or_ipv4_host(host_token: str, *, field_name: str) -> None:
    """Validate an unbracketed host as a strict IPv4 address or ASCII DNS hostname.

    Internationalized domain names (non-ASCII / IDN) are explicitly rejected rather than
    implicitly punycode-normalized.
    """
    if not host_token or not host_token.isascii():
        raise ValueError(
            f"{field_name} hostname must be non-empty ASCII (IDN hosts are unsupported)."
        )

    try:
        ipaddress.IPv4Address(host_token)
        return
    except ipaddress.AddressValueError:
        pass

    if (
        len(host_token) > MAX_DNS_HOSTNAME_LENGTH
        or host_token.startswith(".")
        or host_token.endswith(".")
        or ".." in host_token
    ):
        raise ValueError(f"{field_name} hostname format is invalid.")

    labels = host_token.split(".")
    for label in labels:
        if not DNS_LABEL_PATTERN.fullmatch(label):
            raise ValueError(f"{field_name} contains an invalid DNS hostname label.")

    if labels[-1].isdigit():
        raise ValueError(f"{field_name} contains a malformed IPv4 address or numeric TLD.")


def _validate_endpoint_url(
    raw_url: str,
    *,
    field_name: str,
    require_https: bool = True,
) -> None:
    """Validate an endpoint URL strictly without exposing supplied values in error text."""
    allowed_schemes = ("https",) if require_https else ("https", "http")
    expected_label = "https://" if require_https else "https:// or http://"

    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw_url):
        raise ValueError(f"{field_name} must not contain whitespace or control characters.")
    if "?" in raw_url or "#" in raw_url:
        raise ValueError(f"{field_name} must not contain query parameters or fragments.")

    try:
        parts = urlsplit(raw_url)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a valid {expected_label} URL.") from exc

    netloc = parts.netloc
    if (
        parts.scheme.lower() not in allowed_schemes
        or not netloc
        or "@" in netloc
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ValueError(
            f"{field_name} must be a clean {expected_label} endpoint without "
            "embedded credentials, query parameters, or fragments."
        )

    if netloc.startswith("["):
        closing = netloc.find("]")
        if closing == -1:
            raise ValueError(f"{field_name} contains a malformed bracketed IPv6 host.")
        ipv6_host = netloc[1:closing]
        remainder = netloc[closing + 1 :]
        if not ipv6_host or not ipv6_host.isascii() or "%" in ipv6_host:
            raise ValueError(f"{field_name} contains an invalid IPv6 host.")
        try:
            ipaddress.IPv6Address(ipv6_host)
        except ipaddress.AddressValueError as exc:
            raise ValueError(f"{field_name} contains a malformed IPv6 address.") from exc

        if remainder:
            if not remainder.startswith(":"):
                raise ValueError(f"{field_name} contains an invalid host/port.")
            port_str = remainder[1:]
            if not port_str or not port_str.isascii() or not port_str.isdigit():
                raise ValueError(f"{field_name} port must be a valid integer.")
    else:
        if "[" in netloc or "]" in netloc:
            raise ValueError(f"{field_name} contains misplaced IPv6 brackets.")
        if netloc.count(":") > 1:
            raise ValueError(f"{field_name} IPv6 addresses must be enclosed in brackets.")
        if ":" in netloc:
            host_token, port_str = netloc.split(":", 1)
            if not port_str or not port_str.isascii() or not port_str.isdigit():
                raise ValueError(f"{field_name} port must be a valid integer.")
        else:
            host_token = netloc
        _validate_dns_or_ipv4_host(host_token, field_name=field_name)

    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"{field_name} port must be an integer between 1 and 65535.") from exc

    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"{field_name} port must be between 1 and 65535.")


def _validate_eu_api_base_url(raw_url: str) -> None:
    """Validate EU_API_BASE_URL strictly without exposing supplied values in error text."""
    _validate_endpoint_url(raw_url, field_name="EU_API_BASE_URL", require_https=True)


def _contains_placeholder(value: str) -> bool:
    lowered = value.strip().lower()
    return (
        not lowered
        or any(token in lowered for token in PLACEHOLDER_SUBSTRINGS)
        or lowered in DISALLOWED_PRODUCTION_SECRETS
    )


class Settings(BaseSettings):
    """Validated runtime configuration loaded from `.env` and environment variables."""

    model_config = SettingsConfigDict(
        env_file=DEFAULT_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        str_strip_whitespace=True,
        hide_input_in_errors=True,
    )

    # --- Application ----------------------------------------------------------
    APP_NAME: str = Field(default="StudyReg AI", min_length=1)
    APP_ENV: Literal["development", "test", "production"] = "development"
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"
    SECRET_KEY: SecretStr
    ADMIN_API_TOKEN: SecretStr | None = None

    # --- Database (Runtime Application Role) ----------------------------------
    DATABASE_USER: str = Field(default="studyreg_app", min_length=1)
    DATABASE_PASS: SecretStr
    DATABASE_HOST: str = Field(default="localhost", min_length=1)
    DATABASE_PORT: int = Field(default=5432, gt=0, le=65535)
    DATABASE_DB: str = Field(default="studyreg_ai", min_length=1)
    DATABASE_SCHEMA: str = Field(default="studyreg", min_length=1)
    DB_POOL_SIZE: int = Field(default=5, gt=0, le=10)
    DB_MAX_OVERFLOW: int = Field(default=5, ge=0, le=10)
    DB_POOL_TIMEOUT: int = Field(default=30, gt=0)
    DB_POOL_RECYCLE: int = Field(default=1800, gt=0)

    # --- Migration (Dedicated Alembic Role) -----------------------------------
    MIGRATION_USER: str = Field(default="studyreg_migrator", min_length=1)
    MIGRATION_PASS: SecretStr

    # --- AI Providers ---------------------------------------------------------
    EMBEDDING_PROVIDER: Literal["mock", "eu_api", "local"] = "local"
    EMBEDDING_MODEL: str = Field(default="intfloat/multilingual-e5-small", min_length=1)
    EMBEDDING_MODEL_REVISION: str | None = None
    EMBEDDING_DIMENSIONS: int = Field(
        default=SCHEMA_EMBEDDING_DIMENSIONS,
        gt=0,
        le=MAX_EMBEDDING_DIMENSIONS,
    )
    EMBEDDING_TIMEOUT_SECONDS: float = Field(
        default=30.0,
        gt=0.0,
        le=MAX_PROVIDER_TIMEOUT_SECONDS,
    )
    EMBEDDING_BATCH_SIZE: int = Field(default=32, ge=1, le=32)
    EMBEDDING_DEVICE: Literal["cpu", "cuda", "auto"] = "cpu"

    LLM_PROVIDER: Literal["mock", "eu_api", "local"] = "local"
    LLM_MODEL: str = Field(default="local-cpu-placeholder", min_length=1)
    LLM_MODEL_REVISION: str | None = None
    LLM_TIMEOUT_SECONDS: float = Field(
        default=30.0,
        gt=0.0,
        le=MAX_PROVIDER_TIMEOUT_SECONDS,
    )
    EU_API_BASE_URL: str | None = Field(default=None, repr=False)

    PARSER_PROVIDER: Literal["mock", "pdfplumber_tesseract", "pdfplumber"] = "pdfplumber_tesseract"
    OCR_MODE: Literal["never", "auto", "always"] = "auto"
    TESSERACT_CMD: str | None = None

    # --- Storage Paths --------------------------------------------------------
    DATA_DIR: Path = Field(default=Path("./data"))
    DOCUMENT_STORAGE_DIR: Path = Field(default=Path("./data/documents"))
    TEMP_STORAGE_DIR: Path = Field(default=Path("./data/temp"))

    # --- Performance & Resource Limits ----------------------------------------
    MAX_WORKERS: int = Field(default=2, gt=0)
    CPU_THREAD_LIMIT: int = Field(default=4, gt=0)

    # --- Ingestion Worker & Lease Controls ------------------------------------
    WORKER_LEASE_SECONDS: int = Field(default=300, gt=0, le=86400)
    WORKER_HEARTBEAT_INTERVAL_SECONDS: int = Field(default=60, gt=0, le=86400)
    WORKER_POLL_INTERVAL_SECONDS: float = Field(default=2.0, gt=0.0, le=300.0)
    INGESTION_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=20)
    WORKER_CANDIDATE_SCAN_BATCHES: int = Field(default=10, ge=1, le=100)
    WORKER_CANDIDATE_BATCH_SIZE: int = Field(default=10, ge=1, le=100)
    WORKER_CONTENTION_CACHE_SIZE: int = Field(default=256, ge=1, le=10000)
    WORKER_MAX_CONTENTION_BACKOFF_SECONDS: float = Field(default=30.0, gt=0.0, le=3600.0)
    RECONCILIATION_GRACE_SECONDS: int = Field(default=3600, ge=1, le=604800)
    RECONCILIATION_BATCH_SIZE: int = Field(default=100, ge=1, le=1000)

    # --- Derived Content Chunking ---------------------------------------------
    CHUNK_TARGET_TOKENS: int = Field(default=650, ge=50, le=2000)
    CHUNK_OVERLAP_TOKENS: int = Field(default=80, ge=0, le=500)

    # --- Hybrid Retrieval & Cross-Encoder Reranking ---------------------------
    BM25_TOP_K: int = Field(default=30, ge=1, le=200)
    VECTOR_TOP_K: int = Field(default=30, ge=1, le=200)
    RRF_K: int = Field(default=60, ge=60, le=60)
    RERANKER_PROVIDER: Literal["local", "mock", "disabled"] = "local"
    RERANKER_MODEL: str = Field(default="BAAI/bge-reranker-v2-m3", min_length=1)
    RERANKER_DEVICE: Literal["cpu", "cuda", "auto"] = "cpu"
    RERANK_CANDIDATE_LIMIT: int = Field(default=25, ge=1, le=40)
    FINAL_CONTEXT_TOP_K: int = Field(default=6, ge=1, le=20)
    RERANKER_TIMEOUT_SECONDS: float = Field(
        default=2.0,
        gt=0.0,
        le=MAX_PROVIDER_TIMEOUT_SECONDS,
    )
    RERANKER_BATCH_SIZE: int = Field(default=8, ge=1, le=32)

    # --- Authentication & Worker Identity -------------------------------------
    AUTH_PROVIDER: Literal["oidc", "dev"] = "oidc"
    AUTH_ALLOW_ANONYMOUS_PUBLIC: bool = False
    OIDC_ISSUER_URL: str | None = Field(default=None, repr=False)
    OIDC_AUDIENCE: str | None = None
    OIDC_JWKS_URL: str | None = Field(default=None, repr=False)
    OIDC_JWKS_CACHE_TTL_SECONDS: int = Field(default=300, gt=0, le=86400)
    OIDC_HTTP_TIMEOUT_SECONDS: float = Field(default=5.0, gt=0.0, le=60.0)
    OIDC_CLOCK_SKEW_SECONDS: int = Field(default=30, ge=0, le=60)
    DEV_AUTH_SECRET: SecretStr | None = Field(default=None, repr=False)
    DEV_AUTH_ISSUER: str = Field(default="https://dev-auth.studyreg.local", min_length=1)
    DEV_AUTH_AUDIENCE: str = Field(default="studyreg-api-dev", min_length=1)
    WORKER_OIDC_AUDIENCE: str | None = None
    WORKER_ALLOWED_CLIENT_IDS: Annotated[list[str], NoDecode] = Field(default_factory=list)
    WORKER_ALLOWED_SCOPES: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["worker:ingest"]
    )

    @field_validator(
        "APP_ENV",
        "EMBEDDING_PROVIDER",
        "LLM_PROVIDER",
        "AUTH_PROVIDER",
        "RERANKER_PROVIDER",
        "RERANKER_DEVICE",
        mode="before",
    )
    @classmethod
    def _normalize_enum_strings(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator(
        "EMBEDDING_MODEL_REVISION",
        "LLM_MODEL_REVISION",
        "EU_API_BASE_URL",
        "ADMIN_API_TOKEN",
        "OIDC_ISSUER_URL",
        "OIDC_AUDIENCE",
        "OIDC_JWKS_URL",
        "DEV_AUTH_SECRET",
        "WORKER_OIDC_AUDIENCE",
        mode="before",
    )
    @classmethod
    def _empty_string_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        if isinstance(value, SecretStr) and not value.get_secret_value().strip():
            return None
        return value

    @field_validator(
        "EMBEDDING_TIMEOUT_SECONDS",
        "LLM_TIMEOUT_SECONDS",
        "WORKER_POLL_INTERVAL_SECONDS",
        "WORKER_MAX_CONTENTION_BACKOFF_SECONDS",
        "OIDC_HTTP_TIMEOUT_SECONDS",
        "RERANKER_TIMEOUT_SECONDS",
        mode="before",
    )
    @classmethod
    def _validate_finite_timeout_input(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("Duration setting must be a positive number, not a boolean.")
        if isinstance(value, (int, float)) and not math.isfinite(float(value)):
            raise ValueError("Duration setting must be a finite number.")
        return value

    @field_validator(
        "WORKER_LEASE_SECONDS",
        "WORKER_HEARTBEAT_INTERVAL_SECONDS",
        "INGESTION_MAX_ATTEMPTS",
        "WORKER_CANDIDATE_SCAN_BATCHES",
        "WORKER_CANDIDATE_BATCH_SIZE",
        "WORKER_CONTENTION_CACHE_SIZE",
        "RECONCILIATION_GRACE_SECONDS",
        "RECONCILIATION_BATCH_SIZE",
        "OIDC_JWKS_CACHE_TTL_SECONDS",
        "OIDC_CLOCK_SKEW_SECONDS",
        "BM25_TOP_K",
        "VECTOR_TOP_K",
        "RRF_K",
        "RERANK_CANDIDATE_LIMIT",
        "FINAL_CONTEXT_TOP_K",
        "RERANKER_BATCH_SIZE",
        mode="before",
    )
    @classmethod
    def _reject_boolean_worker_ints(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("Count/duration setting must be an integer, not a boolean.")
        return value

    @field_validator("WORKER_ALLOWED_CLIENT_IDS", "WORKER_ALLOWED_SCOPES", mode="before")
    @classmethod
    def _parse_string_list(cls, value: object) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                import json

                try:
                    parsed = json.loads(stripped)
                except ValueError as exc:
                    raise ValueError("Expected valid JSON array or comma-separated list.") from exc
                if not isinstance(parsed, list):
                    raise ValueError("Expected list of strings.")
                items = parsed
            else:
                items = [part.strip() for part in stripped.split(",")]
        elif isinstance(value, (list, tuple, set)):
            items = list(value)
        else:
            raise ValueError("Expected list of non-empty strings.")

        cleaned: list[str] = []
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, str):
                raise ValueError("List items must be strings.")
            token = item.strip()
            if token and token not in seen:
                seen.add(token)
                cleaned.append(token)
        return cleaned

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def _validate_log_level(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("LOG_LEVEL must be a string.")
        normalized = value.strip().upper()
        if normalized not in VALID_LOG_LEVELS:
            allowed = ", ".join(sorted(VALID_LOG_LEVELS))
            raise ValueError(f"LOG_LEVEL must be one of: {allowed}.")
        return normalized

    @field_validator("DATABASE_USER", "MIGRATION_USER")
    @classmethod
    def _reject_postgres_superuser(cls, value: str) -> str:
        if value.strip().lower() == "postgres":
            raise ValueError("PostgreSQL superuser 'postgres' must not be configured in settings.")
        return value

    @field_validator("DATABASE_SCHEMA")
    @classmethod
    def _validate_schema_identifier(cls, value: str) -> str:
        if not IDENTIFIER_PATTERN.match(value):
            raise ValueError("DATABASE_SCHEMA must be a valid PostgreSQL identifier.")
        return value

    @model_validator(mode="after")
    def _validate_secrets_and_production_rules(self) -> Settings:
        if not self.DATABASE_PASS.get_secret_value().strip():
            raise ValueError("DATABASE_PASS must not be empty.")
        if not self.MIGRATION_PASS.get_secret_value().strip():
            raise ValueError("MIGRATION_PASS must not be empty.")
        if not self.SECRET_KEY.get_secret_value().strip():
            raise ValueError("SECRET_KEY must not be empty.")

        if self.APP_ENV == "production":
            if self.DEBUG:
                raise ValueError("DEBUG must be false when APP_ENV is 'production'.")

            if _contains_placeholder(self.DATABASE_USER) or _contains_placeholder(
                self.MIGRATION_USER
            ):
                raise ValueError("Production database usernames must not use placeholder values.")

            if _contains_placeholder(self.DATABASE_PASS.get_secret_value()):
                raise ValueError(
                    "Production DATABASE_PASS must not contain placeholder or weak credentials."
                )

            if _contains_placeholder(self.MIGRATION_PASS.get_secret_value()):
                raise ValueError(
                    "Production MIGRATION_PASS must not contain placeholder or weak credentials."
                )

            raw_secret_key = self.SECRET_KEY.get_secret_value().strip()
            if _contains_placeholder(raw_secret_key) or len(raw_secret_key) < 16:
                raise ValueError(
                    "Production SECRET_KEY must be a strong non-placeholder secret (>= 16 chars)."
                )

        return self

    @model_validator(mode="after")
    def _validate_database_pool_budget(self) -> Settings:
        if self.DB_POOL_SIZE + self.DB_MAX_OVERFLOW > 10:
            raise ValueError(
                "DB_POOL_SIZE + DB_MAX_OVERFLOW must not exceed 10 connections per process."
            )
        return self

    @model_validator(mode="after")
    def _validate_provider_settings(self) -> Settings:
        if (
            self.EMBEDDING_PROVIDER != "mock"
            and self.EMBEDDING_DIMENSIONS != SCHEMA_EMBEDDING_DIMENSIONS
        ):
            raise ValueError(
                f"EMBEDDING_DIMENSIONS must equal {SCHEMA_EMBEDDING_DIMENSIONS} "
                f"(database schema Vector({SCHEMA_EMBEDDING_DIMENSIONS})) "
                f"when EMBEDDING_PROVIDER is '{self.EMBEDDING_PROVIDER}'."
            )

        if self.APP_ENV == "production" and (
            self.EMBEDDING_PROVIDER == "mock"
            or self.LLM_PROVIDER == "mock"
            or self.RERANKER_PROVIDER == "mock"
            or self.PARSER_PROVIDER == "mock"
        ):
            raise ValueError("Mock providers must not be configured when APP_ENV is 'production'.")

        if self.EU_API_BASE_URL is not None:
            _validate_eu_api_base_url(self.EU_API_BASE_URL)

        return self

    @model_validator(mode="after")
    def _validate_worker_settings(self) -> Settings:
        if self.WORKER_HEARTBEAT_INTERVAL_SECONDS >= self.WORKER_LEASE_SECONDS:
            raise ValueError(
                "WORKER_HEARTBEAT_INTERVAL_SECONDS must be less than WORKER_LEASE_SECONDS."
            )
        return self

    @model_validator(mode="after")
    def _validate_auth_settings(self) -> Settings:
        is_prod = self.APP_ENV == "production"
        if is_prod and self.AUTH_PROVIDER == "dev":
            raise ValueError("AUTH_PROVIDER='dev' is forbidden when APP_ENV is 'production'.")
        if (
            is_prod
            and self.AUTH_PROVIDER == "oidc"
            and (self.OIDC_ISSUER_URL is None or self.OIDC_AUDIENCE is None)
        ):
            raise ValueError(
                "OIDC_ISSUER_URL and OIDC_AUDIENCE are required when "
                "APP_ENV is 'production' and AUTH_PROVIDER is 'oidc'."
            )

        if self.OIDC_ISSUER_URL is not None:
            _validate_endpoint_url(
                self.OIDC_ISSUER_URL,
                field_name="OIDC_ISSUER_URL",
                require_https=is_prod,
            )
        if self.OIDC_JWKS_URL is not None:
            _validate_endpoint_url(
                self.OIDC_JWKS_URL,
                field_name="OIDC_JWKS_URL",
                require_https=is_prod,
            )
            if self.OIDC_ISSUER_URL is None:
                raise ValueError(
                    "OIDC_ISSUER_URL must be configured when OIDC_JWKS_URL is supplied."
                )

        if (self.OIDC_ISSUER_URL is not None) != (self.OIDC_AUDIENCE is not None):
            raise ValueError("OIDC_ISSUER_URL and OIDC_AUDIENCE must be configured together.")

        if (
            self.WORKER_OIDC_AUDIENCE is not None
            and self.OIDC_AUDIENCE is not None
            and self.WORKER_OIDC_AUDIENCE == self.OIDC_AUDIENCE
        ):
            raise ValueError("WORKER_OIDC_AUDIENCE must differ from OIDC_AUDIENCE.")

        if self.DEV_AUTH_SECRET is not None and _contains_placeholder(
            self.DEV_AUTH_SECRET.get_secret_value()
        ):
            raise ValueError("DEV_AUTH_SECRET must not contain placeholder or weak values.")

        return self

    def get_sqlalchemy_url(self, *, for_migration: bool = False) -> URL:
        """Safely build a SQLAlchemy URL object without raw string interpolation."""
        username = self.MIGRATION_USER if for_migration else self.DATABASE_USER
        password = (
            self.MIGRATION_PASS.get_secret_value()
            if for_migration
            else self.DATABASE_PASS.get_secret_value()
        )
        return URL.create(
            drivername="postgresql+psycopg",
            username=username,
            password=password,
            host=self.DATABASE_HOST,
            port=self.DATABASE_PORT,
            database=self.DATABASE_DB,
        )

    @property
    def database_url(self) -> SecretStr:
        """Protected SecretStr representation of the runtime application URL."""
        return SecretStr(self.get_sqlalchemy_url(for_migration=False).render_as_string(False))

    @property
    def migration_url(self) -> SecretStr:
        """Protected SecretStr representation of the Alembic migration URL."""
        return SecretStr(self.get_sqlalchemy_url(for_migration=True).render_as_string(False))

    def get_database_url(self) -> str:
        """Deliberate accessor returning the runtime application database URL."""
        return self.database_url.get_secret_value()

    def get_migration_url(self) -> str:
        """Deliberate accessor returning the Alembic migration database URL."""
        return self.migration_url.get_secret_value()

    def masked_database_url(self, *, for_migration: bool = False) -> str:
        """Return a safe diagnostic URL with username and password redacted."""
        return f"postgresql+psycopg://***:***@{self.DATABASE_HOST}:{self.DATABASE_PORT}/{self.DATABASE_DB}"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached application Settings singleton."""
    return Settings()
