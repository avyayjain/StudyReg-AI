"""Centralized application configuration powered by Pydantic Settings."""

from __future__ import annotations

import ipaddress
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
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


def _validate_dns_or_ipv4_host(host_token: str) -> None:
    """Validate an unbracketed host as a strict IPv4 address or ASCII DNS hostname.

    Internationalized domain names (non-ASCII / IDN) are explicitly rejected in
    Phase 0 rather than implicitly punycode-normalized.
    """
    if not host_token or not host_token.isascii():
        raise ValueError(
            "EU_API_BASE_URL hostname must be non-empty ASCII (IDN hosts are unsupported)."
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
        raise ValueError("EU_API_BASE_URL hostname format is invalid.")

    labels = host_token.split(".")
    for label in labels:
        if not DNS_LABEL_PATTERN.fullmatch(label):
            raise ValueError("EU_API_BASE_URL contains an invalid DNS hostname label.")

    if labels[-1].isdigit():
        raise ValueError("EU_API_BASE_URL contains a malformed IPv4 address or numeric TLD.")


def _validate_eu_api_base_url(raw_url: str) -> None:
    """Validate EU_API_BASE_URL strictly without exposing supplied values in error text."""
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw_url):
        raise ValueError("EU_API_BASE_URL must not contain whitespace or control characters.")
    if "?" in raw_url or "#" in raw_url:
        raise ValueError("EU_API_BASE_URL must not contain query parameters or fragments.")

    try:
        parts = urlsplit(raw_url)
    except ValueError as exc:
        raise ValueError("EU_API_BASE_URL must be a valid https:// URL.") from exc

    netloc = parts.netloc
    if (
        parts.scheme.lower() != "https"
        or not netloc
        or "@" in netloc
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ValueError(
            "EU_API_BASE_URL must be a clean https:// endpoint without "
            "embedded credentials, query parameters, or fragments."
        )

    if netloc.startswith("["):
        closing = netloc.find("]")
        if closing == -1:
            raise ValueError("EU_API_BASE_URL contains a malformed bracketed IPv6 host.")
        ipv6_host = netloc[1:closing]
        remainder = netloc[closing + 1 :]
        if not ipv6_host or not ipv6_host.isascii() or "%" in ipv6_host:
            raise ValueError("EU_API_BASE_URL contains an invalid IPv6 host.")
        try:
            ipaddress.IPv6Address(ipv6_host)
        except ipaddress.AddressValueError as exc:
            raise ValueError("EU_API_BASE_URL contains a malformed IPv6 address.") from exc

        if remainder:
            if not remainder.startswith(":"):
                raise ValueError("EU_API_BASE_URL contains an invalid host/port.")
            port_str = remainder[1:]
            if not port_str or not port_str.isascii() or not port_str.isdigit():
                raise ValueError("EU_API_BASE_URL port must be a valid integer.")
    else:
        if "[" in netloc or "]" in netloc:
            raise ValueError("EU_API_BASE_URL contains misplaced IPv6 brackets.")
        if netloc.count(":") > 1:
            raise ValueError("EU_API_BASE_URL IPv6 addresses must be enclosed in brackets.")
        if ":" in netloc:
            host_token, port_str = netloc.split(":", 1)
            if not port_str or not port_str.isascii() or not port_str.isdigit():
                raise ValueError("EU_API_BASE_URL port must be a valid integer.")
        else:
            host_token = netloc
        _validate_dns_or_ipv4_host(host_token)

    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("EU_API_BASE_URL port must be an integer between 1 and 65535.") from exc

    if port is not None and not (1 <= port <= 65535):
        raise ValueError("EU_API_BASE_URL port must be between 1 and 65535.")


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

    LLM_PROVIDER: Literal["mock", "eu_api", "local"] = "local"
    LLM_MODEL: str = Field(default="local-cpu-placeholder", min_length=1)
    LLM_MODEL_REVISION: str | None = None
    LLM_TIMEOUT_SECONDS: float = Field(
        default=30.0,
        gt=0.0,
        le=MAX_PROVIDER_TIMEOUT_SECONDS,
    )
    EU_API_BASE_URL: str | None = Field(default=None, repr=False)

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

    @field_validator("APP_ENV", "EMBEDDING_PROVIDER", "LLM_PROVIDER", mode="before")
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
        mode="before",
    )
    @classmethod
    def _reject_boolean_worker_ints(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError(
                "Worker configuration count/duration must be an integer, not a boolean."
            )
        return value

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
            self.EMBEDDING_PROVIDER == "mock" or self.LLM_PROVIDER == "mock"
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
