"""Unit tests for POST /api/v1/admin/documents/upload and orchestration dependency wiring."""

from __future__ import annotations

import importlib
import io
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient

from studyreg.api import main as api_main
from studyreg.api.dependencies import (
    get_current_human_principal,
    get_document_storage,
    get_upload_orchestration_service,
)
from studyreg.api.routes.documents import UPLOAD_CHUNK_SIZE, upload_document
from studyreg.config import Settings
from studyreg.db import dispose_engine, get_engine
from studyreg.models import GlobalRole
from studyreg.security import CoordinatorAuthorizationError, HumanPrincipal
from studyreg.services import (
    AmbiguousRegistrationError,
    DuplicateRegistrationError,
    EntityNotFoundError,
    RegistrationIntegrityError,
    UploadOrchestrationError,
    UploadOrchestrationService,
    UploadRegistrationResult,
)
from studyreg.storage import (
    ChecksumMismatchError,
    InvalidUploadError,
    PromotionStatus,
    StorageIOError,
    UploadSizeLimitError,
)

pytestmark = pytest.mark.unit

TEST_ADMIN_TOKEN = "unit-route-admin-secret-token"
DEV_TEST_SECRET = "dev-upload-route-unit-test-secret-01"
VALID_SHA256 = "a" * 64


def _admin_principal() -> HumanPrincipal:
    return HumanPrincipal(
        user_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        issuer="https://dev.studyreg.local",
        external_subject="unit-admin-1",
        global_role=GlobalRole.PLATFORM_ADMIN,
        is_active=True,
        memberships=(),
        token_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


def _make_settings(tmp_path: Path, **overrides: object) -> Settings:
    data: dict[str, object] = {
        "_env_file": None,
        "APP_NAME": "StudyReg AI Test",
        "APP_ENV": "test",
        "DEBUG": True,
        "SECRET_KEY": "api-unit-test-secret-key",
        "DATABASE_USER": "studyreg_app",
        "DATABASE_PASS": "RuntimeSecretForApi#99",
        "DATABASE_HOST": "localhost",
        "DATABASE_PORT": 5432,
        "DATABASE_DB": "studyreg_ai",
        "DATABASE_SCHEMA": "studyreg",
        "MIGRATION_USER": "studyreg_migrator",
        "MIGRATION_PASS": "MigrationSecretForApi#88",
        "ADMIN_API_TOKEN": TEST_ADMIN_TOKEN,
        "AUTH_PROVIDER": "dev",
        "DEV_AUTH_SECRET": DEV_TEST_SECRET,
        "DATA_DIR": tmp_path / "data",
        "DOCUMENT_STORAGE_DIR": tmp_path / "data" / "documents",
        "TEMP_STORAGE_DIR": tmp_path / "data" / "temp",
    }
    data.update(overrides)
    return Settings(**data)


def _auth_headers(token: str = TEST_ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _build_test_app(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    service: Any,
    *,
    override_principal: HumanPrincipal | None = None,
    with_principal_override: bool = True,
    **settings_overrides: object,
) -> FastAPI:
    class _DummyEngine:
        def dispose(self) -> None:
            return None

    monkeypatch.setattr(api_main, "create_db_engine", lambda _cfg: _DummyEngine())
    monkeypatch.setattr(api_main, "create_session_factory", lambda _eng: lambda: None)

    app = api_main.create_app(_make_settings(tmp_path, **settings_overrides))
    app.dependency_overrides[get_upload_orchestration_service] = lambda: service
    if with_principal_override:
        principal = override_principal or _admin_principal()
        app.dependency_overrides[get_current_human_principal] = lambda: principal
    return app


class _SpyFile(io.BytesIO):
    """BytesIO tracking chunk read sizes and verifying bounded incremental reads."""

    def __init__(self, initial_bytes: bytes) -> None:
        super().__init__(initial_bytes)
        self.read_sizes: list[int] = []
        self.closed_explicitly = False

    def read(self, size: int | None = -1) -> bytes:  # type: ignore[override]
        self.read_sizes.append(-1 if size is None else size)
        return super().read(size)

    def close(self) -> None:
        self.closed_explicitly = True
        super().close()


def test_importing_document_routes_creates_no_engine_or_storage_dirs(tmp_path: Path) -> None:
    """Importing route/dependency/schema modules performs no DB or filesystem side effects."""
    dispose_engine()
    assert get_engine.cache_info().currsize == 0

    import studyreg.api.dependencies.admin
    import studyreg.api.dependencies.documents
    import studyreg.api.routes.documents
    import studyreg.schemas.documents

    importlib.reload(studyreg.schemas.documents)
    importlib.reload(studyreg.api.dependencies.admin)
    importlib.reload(studyreg.api.dependencies.documents)
    importlib.reload(studyreg.api.routes.documents)

    assert get_engine.cache_info().currsize == 0
    assert not (tmp_path / "data").exists()


def test_dependency_wiring_caches_storage_and_uses_app_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Dependencies initialize storage roots lazily once and reuse app.state.session_factory."""
    fake_session_factory = object()

    class _DummyEngine:
        def dispose(self) -> None:
            return None

    monkeypatch.setattr(api_main, "create_db_engine", lambda _cfg: _DummyEngine())
    monkeypatch.setattr(api_main, "create_session_factory", lambda _eng: fake_session_factory)

    app = api_main.create_app(_make_settings(tmp_path))
    assert not (tmp_path / "data").exists()

    with TestClient(app):
        fake_req = type("FakeReq", (), {"app": app})()
        storage_1 = get_document_storage(fake_req, app.state.settings)
        storage_2 = get_document_storage(fake_req, app.state.settings)
        assert storage_1 is storage_2
        assert (tmp_path / "data").is_dir()
        assert (tmp_path / "data" / "documents").is_dir()
        assert (tmp_path / "data" / "temp").is_dir()

        orch = get_upload_orchestration_service(fake_req, storage_1)
        assert isinstance(orch, UploadOrchestrationService)
        assert orch._session_factory is fake_session_factory  # noqa: SLF001


def test_valid_upload_returns_202_delegates_and_hides_internal_fields(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Valid upload returns 202 DocumentUploadResponse without exposing internal storage fields."""
    version_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    upload_id = uuid.uuid4()
    captured: dict[str, Any] = {}

    class _StubService:
        def upload_and_register(self, **kwargs: Any) -> UploadRegistrationResult:
            chunks = kwargs.pop("chunks")
            captured["is_iterable"] = isinstance(chunks, Iterable)
            captured["is_not_bytes"] = not isinstance(chunks, (bytes, bytearray, str))
            captured["payload"] = b"".join(chunks)
            captured["kwargs"] = kwargs
            return UploadRegistrationResult(
                upload_id=upload_id,
                source_document_id=doc_id,
                ingestion_job_id=job_id,
                regulation_version_id=version_id,
                storage_key=f"documents/{version_id}/{doc_id}.pdf",
                sha256_checksum=VALID_SHA256,
                size_bytes=len(captured["payload"]),
                promotion_status=PromotionStatus.PROMOTED,
            )

    principal = _admin_principal()
    app = _build_test_app(monkeypatch, tmp_path, _StubService(), override_principal=principal)
    pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"

    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/admin/documents/upload",
            headers=_auth_headers(),
            files={
                "file": ("../evil/path/studienordnung.pdf", pdf_bytes, "application/octet-stream")
            },
            data={
                "regulation_version_id": str(version_id),
                "language": "de",
                "document_type": "original",
            },
        )

    assert resp.status_code == 202
    assert resp.json() == {
        "document_id": str(doc_id),
        "ingestion_job_id": str(job_id),
        "sha256_checksum": VALID_SHA256,
        "processing_status": "pending",
    }
    assert captured["is_iterable"] is True
    assert captured["is_not_bytes"] is True
    assert captured["payload"] == pdf_bytes
    assert captured["kwargs"] == {
        "regulation_version_id": version_id,
        "language": "de",
        "document_type": "original",
        "original_filename": "../evil/path/studienordnung.pdf",
        "actor": principal,
        "request_id": None,
    }
    for forbidden in ("storage_key", str(upload_id), "worker", "lease", str(tmp_path)):
        assert forbidden not in resp.text


def test_upload_endpoint_rejects_bootstrap_admin_token_with_401(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Shared bootstrap ADMIN_API_TOKEN must never authenticate POST /admin/documents/upload."""

    class _NeverCalledService:
        def upload_and_register(self, **kwargs: Any) -> UploadRegistrationResult:
            raise AssertionError("Upload service must not run for ADMIN_API_TOKEN")

    app = _build_test_app(
        monkeypatch,
        tmp_path,
        _NeverCalledService(),
        with_principal_override=False,
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/admin/documents/upload",
            headers=_auth_headers(TEST_ADMIN_TOKEN),
            files={"file": ("doc.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")},
            data={
                "regulation_version_id": str(uuid.uuid4()),
                "language": "de",
                "document_type": "original",
            },
        )
    assert resp.status_code == 401
    assert resp.headers.get("www-authenticate") == "Bearer"


def test_upload_reads_incrementally_and_closes_file_on_success_and_error() -> None:
    """Route streams fixed 64 KiB chunks lazily and always closes UploadFile in finally."""
    version_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    large_pdf = b"%PDF-1.4\n" + (b"X" * (UPLOAD_CHUNK_SIZE * 2 + 123))
    principal = _admin_principal()
    fake_request = type("FakeRequest", (), {"headers": {"x-request-id": "req-unit-1"}})()

    spy_success_file = _SpyFile(large_pdf)
    success_upload = UploadFile(file=spy_success_file, filename="large.pdf")

    class _SuccessService:
        def upload_and_register(self, **kwargs: Any) -> UploadRegistrationResult:
            assert kwargs["actor"] == principal
            assert kwargs["request_id"] == "req-unit-1"
            chunks = kwargs["chunks"]
            # Must still be lazy before consumer pulls chunks.
            assert spy_success_file.read_sizes == []
            consumed = b"".join(chunks)
            assert consumed == large_pdf
            return UploadRegistrationResult(
                upload_id=doc_id,
                source_document_id=doc_id,
                ingestion_job_id=job_id,
                regulation_version_id=version_id,
                storage_key=f"documents/{version_id}/{doc_id}.pdf",
                sha256_checksum=VALID_SHA256,
                size_bytes=len(consumed),
                promotion_status=PromotionStatus.PROMOTED,
            )

    response = upload_document(
        request=fake_request,  # type: ignore[arg-type]
        file=success_upload,
        regulation_version_id=version_id,
        language="en",
        document_type="translation",
        orchestration_service=_SuccessService(),  # type: ignore[arg-type]
        principal=principal,
    )
    assert response.document_id == doc_id  # type: ignore[union-attr]
    assert spy_success_file.closed_explicitly is True
    assert spy_success_file.read_sizes
    assert all(size == UPLOAD_CHUNK_SIZE for size in spy_success_file.read_sizes)
    assert -1 not in spy_success_file.read_sizes

    # Known ServiceError path closes file
    spy_known_err_file = _SpyFile(b"not-a-pdf")
    known_err_upload = UploadFile(file=spy_known_err_file, filename="bad.pdf")

    class _InvalidService:
        def upload_and_register(self, **kwargs: Any) -> UploadRegistrationResult:
            list(kwargs["chunks"])
            raise InvalidUploadError("Missing %PDF- header at C:\\secret\\path")

    err_response = upload_document(
        request=fake_request,  # type: ignore[arg-type]
        file=known_err_upload,
        regulation_version_id=version_id,
        language="de",
        document_type="appendix",
        orchestration_service=_InvalidService(),  # type: ignore[arg-type]
        principal=principal,
    )
    assert err_response.status_code == 415  # type: ignore[union-attr]
    assert spy_known_err_file.closed_explicitly is True

    # Unexpected Exception path also closes file
    spy_crash_file = _SpyFile(b"%PDF-1.4")
    crash_upload = UploadFile(file=spy_crash_file, filename="crash.pdf")

    class _CrashingService:
        def upload_and_register(self, **kwargs: Any) -> UploadRegistrationResult:
            raise RuntimeError("boom postgresql://user:secret@db/app")

    with pytest.raises(RuntimeError):
        upload_document(
            request=fake_request,  # type: ignore[arg-type]
            file=crash_upload,
            regulation_version_id=version_id,
            language="de",
            document_type="supplementary",
            orchestration_service=_CrashingService(),  # type: ignore[arg-type]
            principal=principal,
        )
    assert spy_crash_file.closed_explicitly is True


@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_error_code"),
    [
        (
            EntityNotFoundError("RegulationVersion 123 not found at /var/data/x"),
            404,
            "REGULATION_VERSION_NOT_FOUND",
        ),
        (
            DuplicateRegistrationError("Duplicate row on uq_source_documents_version_checksum"),
            409,
            "DUPLICATE_DOCUMENT",
        ),
        (
            UploadSizeLimitError("Stream exceeded 52428800 bytes"),
            413,
            "UPLOAD_SIZE_LIMIT_EXCEEDED",
        ),
        (
            InvalidUploadError("Payload missing %PDF- header"),
            415,
            "UNSUPPORTED_MEDIA_TYPE",
        ),
        (
            RegistrationIntegrityError(
                "original_filename invalid",
                error_code="INVALID_ORIGINAL_FILENAME",
            ),
            422,
            "INVALID_UPLOAD_METADATA",
        ),
        (
            AmbiguousRegistrationError(
                "psycopg error SELECT * FROM studyreg.upload_intents C:\\temp\\upload.pdf"
            ),
            503,
            "AMBIGUOUS_COMMIT_OUTCOME",
        ),
        (
            UploadOrchestrationError("DB connect failure to postgresql://app:pw@localhost"),
            503,
            "UPLOAD_SERVICE_UNAVAILABLE",
        ),
        (
            StorageIOError("OSError on C:\\Users\\secret\\data\\doc.pdf"),
            503,
            "UPLOAD_SERVICE_UNAVAILABLE",
        ),
        (
            ChecksumMismatchError("sha256 mismatch for documents/v/d.pdf"),
            500,
            "DOCUMENT_UPLOAD_FAILED",
        ),
        (
            CoordinatorAuthorizationError(
                "Denied for program C:\\secret",
                error_code="COORDINATOR_ROLE_REQUIRED",
            ),
            403,
            "COORDINATOR_ROLE_REQUIRED",
        ),
    ],
)
def test_service_and_storage_errors_map_safely_without_leaking_internals(
    exc: Exception,
    expected_status: int,
    expected_error_code: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Known errors map to stable HTTP status codes & fixed messages with zero internal leakage."""

    class _FailingService:
        def upload_and_register(self, **kwargs: Any) -> UploadRegistrationResult:
            list(kwargs["chunks"])
            raise exc

    app = _build_test_app(monkeypatch, tmp_path, _FailingService())
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/admin/documents/upload",
            headers=_auth_headers(),
            files={"file": ("doc.pdf", b"%PDF-1.4 test", "application/pdf")},
            data={
                "regulation_version_id": str(uuid.uuid4()),
                "language": "de",
                "document_type": "original",
            },
        )

    assert resp.status_code == expected_status
    body = resp.json()
    assert set(body.keys()) == {"detail", "error_code"}
    assert body["error_code"] == expected_error_code
    for leaked in (
        "SELECT",
        "postgresql://",
        "C:\\",
        "/var/",
        "uq_source_documents",
        "storage_key",
        "documents/",
        "worker_id",
        "lease_expires",
        "lease_owner",
    ):
        assert leaked not in resp.text


def test_invalid_multipart_metadata_returns_422(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Invalid UUID, language, document_type, or missing file fail fast with 422."""

    class _NeverCalledService:
        def upload_and_register(self, **kwargs: Any) -> UploadRegistrationResult:
            raise AssertionError("Service should not be called for invalid multipart metadata")

    app = _build_test_app(monkeypatch, tmp_path, _NeverCalledService())
    with TestClient(app) as client:
        bad_uuid = client.post(
            "/api/v1/admin/documents/upload",
            headers=_auth_headers(),
            files={"file": ("doc.pdf", b"%PDF-1.4", "application/pdf")},
            data={
                "regulation_version_id": "not-a-uuid",
                "language": "de",
                "document_type": "original",
            },
        )
        bad_lang = client.post(
            "/api/v1/admin/documents/upload",
            headers=_auth_headers(),
            files={"file": ("doc.pdf", b"%PDF-1.4", "application/pdf")},
            data={
                "regulation_version_id": str(uuid.uuid4()),
                "language": "fr",
                "document_type": "original",
            },
        )
        bad_doc_type = client.post(
            "/api/v1/admin/documents/upload",
            headers=_auth_headers(),
            files={"file": ("doc.pdf", b"%PDF-1.4", "application/pdf")},
            data={
                "regulation_version_id": str(uuid.uuid4()),
                "language": "en",
                "document_type": "unknown",
            },
        )
        missing_file = client.post(
            "/api/v1/admin/documents/upload",
            headers=_auth_headers(),
            data={
                "regulation_version_id": str(uuid.uuid4()),
                "language": "en",
                "document_type": "original",
            },
        )

    for resp in (bad_uuid, bad_lang, bad_doc_type, missing_file):
        assert resp.status_code == 422
        assert resp.json() == {"detail": "Request validation failed."}


def test_unexpected_exception_returns_safe_generic_500(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Unexpected exceptions pass through to global handler without exposing details."""

    class _BoomService:
        def upload_and_register(self, **kwargs: Any) -> UploadRegistrationResult:
            raise RuntimeError("Fatal secret_pw=12345 at C:\\internal\\path")

    app = _build_test_app(monkeypatch, tmp_path, _BoomService())
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post(
            "/api/v1/admin/documents/upload",
            headers=_auth_headers(),
            files={"file": ("doc.pdf", b"%PDF-1.4", "application/pdf")},
            data={
                "regulation_version_id": str(uuid.uuid4()),
                "language": "de",
                "document_type": "original",
            },
        )

    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal server error."}
    assert "12345" not in resp.text
    assert "Traceback" not in resp.text
    assert "C:\\" not in resp.text
