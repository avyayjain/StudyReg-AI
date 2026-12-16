"""Live PostgreSQL + FastAPI integration tests for POST /api/v1/admin/documents/upload."""

from __future__ import annotations

import hashlib
import uuid
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, pool, text
from sqlalchemy.exc import OperationalError

from studyreg.api import create_app
from studyreg.api.dependencies import get_document_storage
from studyreg.config import Settings
from studyreg.db import create_db_engine, create_session_factory
from studyreg.models import (
    ApplicabilityScope,
    AuditActorType,
    AuditOutcome,
    GlobalRole,
    IngestionEventType,
    IngestionJobStatus,
    Institution,
    ProcessingStatus,
    Regulation,
    RegulationVersion,
    UploadIntentStatus,
    User,
)
from studyreg.repositories import (
    IngestionEventRepository,
    IngestionJobRepository,
    SecurityAuditLogRepository,
    SourceDocumentRepository,
    UploadIntentRepository,
)
from studyreg.security import issue_dev_token
from studyreg.storage import LocalDocumentStorage

pytestmark = pytest.mark.integration

EPHEMERAL_ADMIN_TOKEN = "integration-test-admin-token-only"
DEV_AUTH_SECRET = "integration-stage2c-dev-jwt-secret-key-01"
DEV_AUTH_AUDIENCE = "studyreg-api-dev"
DEV_AUTH_ISSUER = "https://dev-auth.studyreg.local"


def _cleanup_records(
    migrator_session_factory: Any,
    *,
    user_ids: list[uuid.UUID],
    reg_ids: list[uuid.UUID],
    ver_ids: list[uuid.UUID],
    doc_ids: list[uuid.UUID],
    intent_ids: list[uuid.UUID],
) -> None:
    with migrator_session_factory() as session:
        if user_ids:
            session.execute(
                text(
                    "DELETE FROM studyreg.security_audit_logs WHERE actor_user_id = ANY(:user_ids)"
                ),
                {"user_ids": user_ids},
            )
            session.execute(
                text(
                    "DELETE FROM studyreg.user_program_memberships WHERE user_id = ANY(:user_ids)"
                ),
                {"user_ids": user_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.users WHERE id = ANY(:user_ids)"),
                {"user_ids": user_ids},
            )
        if doc_ids:
            job_ids = list(
                session.execute(
                    text(
                        "SELECT id FROM studyreg.ingestion_jobs "
                        "WHERE source_document_id = ANY(:doc_ids)"
                    ),
                    {"doc_ids": doc_ids},
                )
                .scalars()
                .all()
            )
            if job_ids:
                session.execute(
                    text(
                        "DELETE FROM studyreg.ingestion_events "
                        "WHERE ingestion_job_id = ANY(:job_ids)"
                    ),
                    {"job_ids": job_ids},
                )
                session.execute(
                    text("DELETE FROM studyreg.ingestion_jobs WHERE id = ANY(:job_ids)"),
                    {"job_ids": job_ids},
                )
            session.execute(
                text("DELETE FROM studyreg.source_documents WHERE id = ANY(:doc_ids)"),
                {"doc_ids": doc_ids},
            )
        if intent_ids:
            session.execute(
                text("DELETE FROM studyreg.upload_intents WHERE id = ANY(:intent_ids)"),
                {"intent_ids": intent_ids},
            )
        if ver_ids:
            session.execute(
                text("DELETE FROM studyreg.regulation_versions WHERE id = ANY(:ver_ids)"),
                {"ver_ids": ver_ids},
            )
        if reg_ids:
            inst_ids = list(
                session.execute(
                    text(
                        "SELECT DISTINCT institution_id FROM studyreg.regulations "
                        "WHERE id = ANY(:reg_ids)"
                    ),
                    {"reg_ids": reg_ids},
                )
                .scalars()
                .all()
            )
            session.execute(
                text("DELETE FROM studyreg.regulations WHERE id = ANY(:reg_ids)"),
                {"reg_ids": reg_ids},
            )
            if inst_ids:
                session.execute(
                    text("DELETE FROM studyreg.institutions WHERE id = ANY(:inst_ids)"),
                    {"inst_ids": inst_ids},
                )
        session.commit()


def _seed_version_and_admin(
    session_factory: Any,
    *,
    user_ids: list[uuid.UUID],
    reg_ids: list[uuid.UUID],
    ver_ids: list[uuid.UUID],
) -> tuple[RegulationVersion, User]:
    with session_factory() as session:
        inst = Institution(
            id=uuid.uuid4(),
            name=f"TU Example {uuid.uuid4().hex[:8]}",
        )
        reg = Regulation(
            id=uuid.uuid4(),
            institution_id=inst.id,
            title=f"Stage2CB Endpoint Test {uuid.uuid4().hex[:8]}",
            applicability_scope=ApplicabilityScope.INSTITUTION_WIDE.value,
        )
        ver = RegulationVersion(
            id=uuid.uuid4(),
            regulation_id=reg.id,
            version_label=f"v-{uuid.uuid4().hex[:8]}",
            valid_from=date(2026, 4, 1),
            is_current=True,
        )
        admin_user = User(
            id=uuid.uuid4(),
            issuer=DEV_AUTH_ISSUER,
            external_subject=f"admin-upload-{uuid.uuid4().hex[:12]}",
            global_role=GlobalRole.PLATFORM_ADMIN.value,
            is_active=True,
        )
        session.add_all([inst, reg, ver, admin_user])
        session.commit()
        user_ids.append(admin_user.id)
        reg_ids.append(reg.id)
        ver_ids.append(ver.id)
        return ver, admin_user


def _build_live_test_settings(
    tmp_path: Path,
    *,
    admin_token: str | None,
    auth_provider: str = "dev",
    dev_secret: str | None = DEV_AUTH_SECRET,
) -> Settings:
    base = Settings()
    assert base.DATABASE_USER == "studyreg_app"
    return base.model_copy(
        update={
            "DATA_DIR": tmp_path / "data",
            "DOCUMENT_STORAGE_DIR": tmp_path / "data" / "documents",
            "TEMP_STORAGE_DIR": tmp_path / "data" / "temp",
            "ADMIN_API_TOKEN": SecretStr(admin_token) if admin_token is not None else None,
            "AUTH_PROVIDER": auth_provider,
            "DEV_AUTH_SECRET": SecretStr(dev_secret) if dev_secret is not None else None,
            "DEV_AUTH_ISSUER": DEV_AUTH_ISSUER,
            "DEV_AUTH_AUDIENCE": DEV_AUTH_AUDIENCE,
            "OIDC_ISSUER_URL": None,
            "OIDC_AUDIENCE": None,
        }
    )


def _check_postgres_reachable(settings: Settings) -> None:
    engine = create_db_engine(settings)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError as exc:
        pytest.fail(f"PostgreSQL must be reachable for integration tests: {type(exc).__name__}")
    finally:
        engine.dispose()


def test_upload_endpoint_end_to_end_with_postgres_and_health_routes(tmp_path: Path) -> None:
    """Verify exact route, OIDC auth cutover, health probes, 202 DB/audit/storage persistence."""
    settings = _build_live_test_settings(tmp_path, admin_token=EPHEMERAL_ADMIN_TOKEN)
    _check_postgres_reachable(settings)

    user_ids: list[uuid.UUID] = []
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []
    intent_ids: list[uuid.UUID] = []

    runtime_engine = create_db_engine(settings)
    runtime_factory = create_session_factory(runtime_engine)
    migrator_engine = create_engine(
        settings.get_sqlalchemy_url(for_migration=True),
        poolclass=pool.NullPool,
        connect_args={"options": "-csearch_path=public"},
    )
    migrator_factory = create_session_factory(migrator_engine)

    try:
        version, admin_user = _seed_version_and_admin(
            runtime_factory,
            user_ids=user_ids,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
        )
        admin_jwt = issue_dev_token(
            signing_secret=DEV_AUTH_SECRET,
            subject=admin_user.external_subject,
            issuer=DEV_AUTH_ISSUER,
            audience=DEV_AUTH_AUDIENCE,
        )
        pdf_bytes = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
        expected_sha256 = hashlib.sha256(pdf_bytes).hexdigest()

        app = create_app(settings)
        with TestClient(app) as client:
            # 1. Health endpoints remain operational
            assert client.get("/health/live").status_code == 200
            assert client.get("/health/ready").status_code == 200

            # 2. Unauthenticated upload & legacy ADMIN_API_TOKEN both fail with 401
            unauth = client.post(
                "/api/v1/admin/documents/upload",
                files={"file": ("po.pdf", pdf_bytes, "application/pdf")},
                data={
                    "regulation_version_id": str(version.id),
                    "language": "de",
                    "document_type": "original",
                },
            )
            assert unauth.status_code == 401
            assert unauth.headers.get("www-authenticate") == "Bearer"

            legacy_token = client.post(
                "/api/v1/admin/documents/upload",
                headers={"Authorization": f"Bearer {EPHEMERAL_ADMIN_TOKEN}"},
                files={"file": ("po.pdf", pdf_bytes, "application/pdf")},
                data={
                    "regulation_version_id": str(version.id),
                    "language": "de",
                    "document_type": "original",
                },
            )
            assert legacy_token.status_code == 401

            # 3. Valid OIDC/Dev-JWT authenticated admin upload persists DB state + audit + file
            ok_resp = client.post(
                "/api/v1/admin/documents/upload",
                headers={
                    "Authorization": f"Bearer {admin_jwt}",
                    "X-Request-Id": "stage2c-live-upload-1",
                },
                files={"file": ("../../spo_2026.pdf", pdf_bytes, "application/pdf")},
                data={
                    "regulation_version_id": str(version.id),
                    "language": "de",
                    "document_type": "original",
                },
            )
            assert ok_resp.status_code == 202
            body = ok_resp.json()
            assert set(body.keys()) == {
                "document_id",
                "ingestion_job_id",
                "sha256_checksum",
                "processing_status",
            }
            doc_id = uuid.UUID(body["document_id"])
            job_id = uuid.UUID(body["ingestion_job_id"])
            doc_ids.append(doc_id)
            intent_ids.append(doc_id)

            assert body["sha256_checksum"] == expected_sha256
            assert body["processing_status"] == ProcessingStatus.PENDING.value
            assert "storage_key" not in body

            # 4. Duplicate upload returns 409 DUPLICATE_DOCUMENT
            dup_resp = client.post(
                "/api/v1/admin/documents/upload",
                headers={"Authorization": f"Bearer {admin_jwt}"},
                files={"file": ("spo_2026_dup.pdf", pdf_bytes, "application/pdf")},
                data={
                    "regulation_version_id": str(version.id),
                    "language": "de",
                    "document_type": "original",
                },
            )
            assert dup_resp.status_code == 409
            assert dup_resp.json()["error_code"] == "DUPLICATE_DOCUMENT"

            # 5. Non-PDF disguised with application/pdf returns 415
            bad_pdf = client.post(
                "/api/v1/admin/documents/upload",
                headers={"Authorization": f"Bearer {admin_jwt}"},
                files={"file": ("fake.pdf", b"<html>not a pdf</html>", "application/pdf")},
                data={
                    "regulation_version_id": str(version.id),
                    "language": "en",
                    "document_type": "translation",
                },
            )
            assert bad_pdf.status_code == 415
            assert bad_pdf.json()["error_code"] == "UNSUPPORTED_MEDIA_TYPE"

            # 6. Unknown regulation_version_id returns 404
            unknown_ver = client.post(
                "/api/v1/admin/documents/upload",
                headers={"Authorization": f"Bearer {admin_jwt}"},
                files={"file": ("other.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")},
                data={
                    "regulation_version_id": str(uuid.uuid4()),
                    "language": "en",
                    "document_type": "appendix",
                },
            )
            assert unknown_ver.status_code == 404
            assert unknown_ver.json()["error_code"] == "REGULATION_VERSION_NOT_FOUND"

            # 7. Size limit override via FastAPI dependency returns 413 cleanly
            small_storage = LocalDocumentStorage(
                data_dir=settings.DATA_DIR,
                document_storage_dir=settings.DOCUMENT_STORAGE_DIR,
                temp_storage_dir=settings.TEMP_STORAGE_DIR,
                max_upload_bytes=12,
            )
            small_storage.ensure_storage_roots()
            app.dependency_overrides[get_document_storage] = lambda: small_storage
            too_big = client.post(
                "/api/v1/admin/documents/upload",
                headers={"Authorization": f"Bearer {admin_jwt}"},
                files={"file": ("big.pdf", pdf_bytes, "application/pdf")},
                data={
                    "regulation_version_id": str(version.id),
                    "language": "de",
                    "document_type": "original",
                },
            )
            assert too_big.status_code == 413
            assert too_big.json()["error_code"] == "UPLOAD_SIZE_LIMIT_EXCEEDED"

        # 8. Unconfigured OIDC IdentityProvider fails closed with 503
        unconfigured_app = create_app(
            _build_live_test_settings(
                tmp_path,
                admin_token=None,
                auth_provider="oidc",
                dev_secret=None,
            )
        )
        with TestClient(unconfigured_app) as unconfigured_client:
            closed_resp = unconfigured_client.post(
                "/api/v1/admin/documents/upload",
                headers={"Authorization": f"Bearer {admin_jwt}"},
                files={"file": ("po.pdf", pdf_bytes, "application/pdf")},
                data={
                    "regulation_version_id": str(version.id),
                    "language": "de",
                    "document_type": "original",
                },
            )
            assert closed_resp.status_code == 503

        # 9. Verify persisted PostgreSQL rows, audit trail & permanent filesystem artifact
        with runtime_factory() as session:
            doc = SourceDocumentRepository().get_by_id(session, doc_id)
            intent = UploadIntentRepository().get_by_id(session, doc_id)
            job = IngestionJobRepository().get_by_id(session, job_id)
            events = IngestionEventRepository().list_for_job(session, job_id)
            audit_logs = SecurityAuditLogRepository().list_logs(
                session,
                action="document.uploaded",
                actor_user_id=admin_user.id,
            )

            assert doc is not None
            assert doc.regulation_version_id == version.id
            assert doc.original_filename == "spo_2026.pdf"
            assert doc.sha256_checksum == expected_sha256
            assert doc.processing_status == ProcessingStatus.PENDING.value
            assert intent is not None
            assert intent.status == UploadIntentStatus.REGISTERED.value
            assert job is not None
            assert job.status == IngestionJobStatus.PENDING.value
            assert [ev.event_type for ev in events] == [IngestionEventType.FILE_VALIDATION.value]
            assert any(
                entry.actor_type == AuditActorType.HUMAN_USER.value
                and entry.resource_id == doc_id
                and entry.outcome == AuditOutcome.SUCCEEDED.value
                and entry.request_id == "stage2c-live-upload-1"
                for entry in audit_logs
            )

            permanent_file = settings.DOCUMENT_STORAGE_DIR / doc.storage_key
            assert permanent_file.is_file()
            assert permanent_file.read_bytes() == pdf_bytes
    finally:
        with runtime_factory() as session:
            extra_intents = list(
                session.execute(
                    text(
                        "SELECT id FROM studyreg.upload_intents "
                        "WHERE regulation_version_id = ANY(:ver_ids)"
                    ),
                    {"ver_ids": ver_ids},
                )
                .scalars()
                .all()
            )
            for item in extra_intents:
                if item not in intent_ids:
                    intent_ids.append(item)
            session.commit()
        _cleanup_records(
            migrator_factory,
            user_ids=user_ids,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            intent_ids=intent_ids,
        )
        runtime_engine.dispose()
        migrator_engine.dispose()
