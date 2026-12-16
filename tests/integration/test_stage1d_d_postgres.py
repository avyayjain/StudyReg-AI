"""Live PostgreSQL & FastAPI integration tests for Phase 1D-D security, audit & RBAC cutover."""

from __future__ import annotations

import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, pool, text
from sqlalchemy.exc import OperationalError, ProgrammingError

from studyreg.api import create_app
from studyreg.config import Settings
from studyreg.db import create_db_engine, create_session_factory
from studyreg.models import (
    ApplicabilityScope,
    AuditActorType,
    AuditOutcome,
    GlobalRole,
    Institution,
    MembershipStatus,
    ProgramMembershipRole,
    ProgramRegulationApplicability,
    Regulation,
    RegulationVersion,
    SecurityAuditLog,
    StudyProgram,
    UploadIntentStatus,
    User,
)
from studyreg.repositories import (
    SecurityAuditLogRepository,
    UserProgramMembershipRepository,
)
from studyreg.security import (
    AuthenticationError,
    CoordinatorAuthorizationError,
    HumanPrincipal,
    InactiveUserError,
    InstitutionWideForbiddenError,
    ProgramMembershipGrant,
    issue_dev_token,
)
from studyreg.services import (
    AuditActorContext,
    AuditLoggingError,
    DuplicateMembershipError,
    MembershipAdministrationService,
    RegistrationIntegrityError,
    SecurityAuditService,
    UploadOrchestrationService,
)
from studyreg.storage import LocalDocumentStorage

pytestmark = pytest.mark.integration

DEV_JWT_SECRET = "integration-stage1dd-dev-jwt-secret-key-01"
DEV_JWT_ISSUER = "https://dev-auth.studyreg.local"
DEV_JWT_AUDIENCE = "studyreg-api-dev"
EPHEMERAL_BREAK_GLASS_TOKEN = "integration-stage1dd-breakglass-token"


def _build_settings(tmp_path: Path) -> Settings:
    base = Settings()
    assert base.DATABASE_USER == "studyreg_app"
    return base.model_copy(
        update={
            "DATA_DIR": tmp_path / "data",
            "DOCUMENT_STORAGE_DIR": tmp_path / "data" / "documents",
            "TEMP_STORAGE_DIR": tmp_path / "data" / "temp",
            "AUTH_PROVIDER": "dev",
            "DEV_AUTH_SECRET": SecretStr(DEV_JWT_SECRET),
            "DEV_AUTH_ISSUER": DEV_JWT_ISSUER,
            "DEV_AUTH_AUDIENCE": DEV_JWT_AUDIENCE,
            "OIDC_ISSUER_URL": None,
            "OIDC_AUDIENCE": None,
            "ADMIN_API_TOKEN": SecretStr(EPHEMERAL_BREAK_GLASS_TOKEN),
        }
    )


def _check_pg_ready(settings: Settings) -> None:
    engine = create_db_engine(settings)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError as exc:
        pytest.fail(f"PostgreSQL must be reachable for integration tests: {type(exc).__name__}")
    finally:
        engine.dispose()


def _cleanup(
    migrator_factory: Any,
    *,
    inst_ids: list[uuid.UUID],
    prog_ids: list[uuid.UUID],
    user_ids: list[uuid.UUID],
    reg_ids: list[uuid.UUID],
    ver_ids: list[uuid.UUID],
    doc_ids: list[uuid.UUID],
    audit_ids: list[uuid.UUID],
) -> None:
    with migrator_factory() as session:
        if audit_ids:
            session.execute(
                text("DELETE FROM studyreg.security_audit_logs WHERE id = ANY(:ids)"),
                {"ids": audit_ids},
            )
        if user_ids:
            session.execute(
                text("DELETE FROM studyreg.security_audit_logs WHERE actor_user_id = ANY(:ids)"),
                {"ids": user_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.user_program_memberships WHERE user_id = ANY(:ids)"),
                {"ids": user_ids},
            )
        if prog_ids:
            session.execute(
                text("DELETE FROM studyreg.security_audit_logs WHERE study_program_id = ANY(:ids)"),
                {"ids": prog_ids},
            )
            session.execute(
                text(
                    "DELETE FROM studyreg.user_program_memberships "
                    "WHERE study_program_id = ANY(:ids)"
                ),
                {"ids": prog_ids},
            )
        if inst_ids:
            session.execute(
                text("DELETE FROM studyreg.security_audit_logs WHERE institution_id = ANY(:ids)"),
                {"ids": inst_ids},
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
        if ver_ids:
            session.execute(
                text("DELETE FROM studyreg.upload_intents WHERE regulation_version_id = ANY(:ids)"),
                {"ids": ver_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.regulation_versions WHERE id = ANY(:ids)"),
                {"ids": ver_ids},
            )
        if reg_ids:
            session.execute(
                text(
                    "DELETE FROM studyreg.program_regulation_applicability "
                    "WHERE regulation_id = ANY(:ids)"
                ),
                {"ids": reg_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.regulations WHERE id = ANY(:ids)"),
                {"ids": reg_ids},
            )
        if prog_ids:
            session.execute(
                text("DELETE FROM studyreg.study_programs WHERE id = ANY(:ids)"),
                {"ids": prog_ids},
            )
        if user_ids:
            session.execute(
                text("DELETE FROM studyreg.users WHERE id = ANY(:ids)"),
                {"ids": user_ids},
            )
        if inst_ids:
            session.execute(
                text("DELETE FROM studyreg.institutions WHERE id = ANY(:ids)"),
                {"ids": inst_ids},
            )
        session.commit()


def test_runtime_role_cannot_update_delete_or_truncate_security_audit_logs(tmp_path: Path) -> None:
    """Verify PostgreSQL enforces SELECT+INSERT only on security_audit_logs for studyreg_app."""
    settings = _build_settings(tmp_path)
    _check_pg_ready(settings)

    runtime_engine = create_db_engine(settings)
    runtime_factory = create_session_factory(runtime_engine)
    migrator_engine = create_engine(
        settings.get_sqlalchemy_url(for_migration=True),
        poolclass=pool.NullPool,
        connect_args={"options": "-csearch_path=public"},
    )
    migrator_factory = create_session_factory(migrator_engine)

    audit_ids: list[uuid.UUID] = []
    svc = SecurityAuditService()

    try:
        # 1. Runtime role can INSERT and SELECT cleanly.
        with runtime_factory() as session:
            inserted = svc.record_event(
                session,
                actor=AuditActorContext.for_worker("worker-append-only-test"),
                action="worker.started",
                resource_type="ingestion_job",
                resource_id=uuid.uuid4(),
                outcome=AuditOutcome.SUCCEEDED,
            )
            session.commit()
            audit_ids.append(inserted.id)

            found = SecurityAuditLogRepository().list_logs(
                session,
                actor_type=AuditActorType.WORKER_SERVICE,
                action="worker.started",
                limit=20,
            )
            assert any(item.id == inserted.id for item in found)

        # 2. Runtime role CANNOT UPDATE, DELETE, or TRUNCATE audit rows.
        for stmt in (
            text(
                "UPDATE studyreg.security_audit_logs SET action = 'tampered' WHERE id = :audit_id"
            ),
            text("DELETE FROM studyreg.security_audit_logs WHERE id = :audit_id"),
        ):
            with runtime_factory() as session:
                with pytest.raises(ProgrammingError):
                    session.execute(stmt, {"audit_id": inserted.id})
                session.rollback()

        with runtime_factory() as session:
            with pytest.raises(ProgrammingError):
                session.execute(text("TRUNCATE TABLE studyreg.security_audit_logs"))
            session.rollback()
    finally:
        _cleanup(
            migrator_factory,
            inst_ids=[],
            prog_ids=[],
            user_ids=[],
            reg_ids=[],
            ver_ids=[],
            doc_ids=[],
            audit_ids=audit_ids,
        )
        runtime_engine.dispose()
        migrator_engine.dispose()


def test_membership_admin_atomic_rollback_and_concurrency_with_postgres(tmp_path: Path) -> None:
    """Audit failure rolls back membership write; concurrent grants yield one winner and 409."""
    settings = _build_settings(tmp_path)
    _check_pg_ready(settings)

    runtime_engine = create_db_engine(settings)
    runtime_factory = create_session_factory(runtime_engine)
    migrator_engine = create_engine(
        settings.get_sqlalchemy_url(for_migration=True),
        poolclass=pool.NullPool,
        connect_args={"options": "-csearch_path=public"},
    )
    migrator_factory = create_session_factory(migrator_engine)

    inst_ids: list[uuid.UUID] = []
    prog_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        with runtime_factory() as session:
            inst = Institution(id=uuid.uuid4(), name=f"Inst {uuid.uuid4().hex[:8]}")
            prog = StudyProgram(
                id=uuid.uuid4(),
                institution_id=inst.id,
                program_code=f"PRG-{uuid.uuid4().hex[:6]}",
                title="Program One",
                degree_type="master",
                default_language="en",
            )
            admin_user = User(
                id=uuid.uuid4(),
                issuer=DEV_JWT_ISSUER,
                external_subject=f"adm-{uuid.uuid4().hex[:10]}",
                global_role=GlobalRole.PLATFORM_ADMIN.value,
                is_active=True,
            )
            target_user = User(
                id=uuid.uuid4(),
                issuer=DEV_JWT_ISSUER,
                external_subject=f"usr-{uuid.uuid4().hex[:10]}",
                global_role=None,
                is_active=True,
            )
            session.add_all([inst, prog, admin_user, target_user])
            session.commit()
            inst_ids.append(inst.id)
            prog_ids.append(prog.id)
            user_ids.extend([admin_user.id, target_user.id])

        admin_principal = _to_admin_principal(admin_user.id, admin_user.external_subject)

        # 1. If audit logging fails, the membership insert MUST roll back atomically.
        class _BrokenAuditService(SecurityAuditService):
            def record_event(self, *args: Any, **kwargs: Any) -> SecurityAuditLog:
                raise AuditLoggingError("Simulated audit write failure")

        failing_svc = MembershipAdministrationService(audit_service=_BrokenAuditService())
        with runtime_factory() as session:
            with pytest.raises(AuditLoggingError):
                failing_svc.grant_membership(
                    session,
                    actor=admin_principal,
                    target_user_id=target_user.id,
                    study_program_id=prog.id,
                    role=ProgramMembershipRole.STUDENT,
                )
            session.rollback()

        with runtime_factory() as session:
            assert (
                UserProgramMembershipRepository().get_membership(
                    session,
                    user_id=target_user.id,
                    study_program_id=prog.id,
                )
                is None
            )

        # 2. Concurrent grant attempts yield strictly 1 success and 1 DuplicateMembershipError.
        real_svc = MembershipAdministrationService()

        def _worker_grant(_idx: int) -> str:
            with runtime_factory() as session:
                try:
                    real_svc.grant_membership(
                        session,
                        actor=admin_principal,
                        target_user_id=target_user.id,
                        study_program_id=prog.id,
                        role=ProgramMembershipRole.FACULTY,
                    )
                    session.commit()
                    return "created"
                except DuplicateMembershipError:
                    session.rollback()
                    return "duplicate"

        with ThreadPoolExecutor(max_workers=2) as pool_exec:
            outcomes = sorted(pool_exec.map(_worker_grant, [1, 2]))
        assert outcomes == ["created", "duplicate"]

        with runtime_factory() as session:
            audits = SecurityAuditLogRepository().list_logs(
                session,
                action="membership.granted",
                actor_user_id=admin_user.id,
                study_program_id=prog.id,
            )
            assert len(audits) == 1
    finally:
        _cleanup(
            migrator_factory,
            inst_ids=inst_ids,
            prog_ids=prog_ids,
            user_ids=user_ids,
            reg_ids=[],
            ver_ids=[],
            doc_ids=[],
            audit_ids=[],
        )
        runtime_engine.dispose()
        migrator_engine.dispose()


def _to_admin_principal(user_id: uuid.UUID, subject: str) -> Any:
    from studyreg.security import HumanPrincipal

    return HumanPrincipal(
        user_id=user_id,
        issuer=DEV_JWT_ISSUER,
        external_subject=subject,
        global_role=GlobalRole.PLATFORM_ADMIN,
        is_active=True,
        memberships=(),
        token_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


def test_end_to_end_protected_endpoints_membership_lifecycle_and_upload_cutover(
    tmp_path: Path,
) -> None:
    """Exercise /me, /programs, /admin/*, audit queries, and coordinator/admin upload scoping."""
    settings = _build_settings(tmp_path)
    _check_pg_ready(settings)

    runtime_engine = create_db_engine(settings)
    runtime_factory = create_session_factory(runtime_engine)
    migrator_engine = create_engine(
        settings.get_sqlalchemy_url(for_migration=True),
        poolclass=pool.NullPool,
        connect_args={"options": "-csearch_path=public"},
    )
    migrator_factory = create_session_factory(migrator_engine)

    inst_ids: list[uuid.UUID] = []
    prog_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []
    doc_ids: list[uuid.UUID] = []

    try:
        with runtime_factory() as session:
            inst = Institution(id=uuid.uuid4(), name=f"HTW Live {uuid.uuid4().hex[:8]}")
            admin_user = User(
                id=uuid.uuid4(),
                issuer=DEV_JWT_ISSUER,
                external_subject=f"admin-e2e-{uuid.uuid4().hex[:8]}",
                global_role=GlobalRole.PLATFORM_ADMIN.value,
                is_active=True,
            )
            coord_user = User(
                id=uuid.uuid4(),
                issuer=DEV_JWT_ISSUER,
                external_subject=f"coord-e2e-{uuid.uuid4().hex[:8]}",
                global_role=None,
                is_active=True,
            )
            student_user = User(
                id=uuid.uuid4(),
                issuer=DEV_JWT_ISSUER,
                external_subject=f"student-e2e-{uuid.uuid4().hex[:8]}",
                global_role=None,
                is_active=True,
            )
            faculty_user = User(
                id=uuid.uuid4(),
                issuer=DEV_JWT_ISSUER,
                external_subject=f"faculty-e2e-{uuid.uuid4().hex[:8]}",
                global_role=None,
                is_active=True,
            )
            session.add_all([inst, admin_user, coord_user, student_user, faculty_user])
            session.commit()
            inst_ids.append(inst.id)
            user_ids.extend([admin_user.id, coord_user.id, student_user.id, faculty_user.id])

        admin_jwt = issue_dev_token(
            signing_secret=DEV_JWT_SECRET,
            subject=admin_user.external_subject,
            issuer=DEV_JWT_ISSUER,
            audience=DEV_JWT_AUDIENCE,
        )
        coord_jwt = issue_dev_token(
            signing_secret=DEV_JWT_SECRET,
            subject=coord_user.external_subject,
            issuer=DEV_JWT_ISSUER,
            audience=DEV_JWT_AUDIENCE,
        )
        student_jwt = issue_dev_token(
            signing_secret=DEV_JWT_SECRET,
            subject=student_user.external_subject,
            issuer=DEV_JWT_ISSUER,
            audience=DEV_JWT_AUDIENCE,
        )
        faculty_jwt = issue_dev_token(
            signing_secret=DEV_JWT_SECRET,
            subject=faculty_user.external_subject,
            issuer=DEV_JWT_ISSUER,
            audience=DEV_JWT_AUDIENCE,
        )

        app = create_app(settings)
        with TestClient(app) as client:
            # 1. Create two programs via Platform Admin API.
            p_a_resp = client.post(
                "/api/v1/admin/programs",
                headers={"Authorization": f"Bearer {admin_jwt}", "X-Request-Id": "req-prog-a"},
                json={
                    "institution_id": str(inst.id),
                    "program_code": f"MPMD-{uuid.uuid4().hex[:5]}",
                    "title": "Master MPMD",
                    "degree_type": "master",
                    "default_language": "en",
                },
            )
            assert p_a_resp.status_code == 201
            prog_a_id = uuid.UUID(p_a_resp.json()["id"])
            prog_ids.append(prog_a_id)

            p_b_resp = client.post(
                "/api/v1/admin/programs",
                headers={"Authorization": f"Bearer {admin_jwt}", "X-Request-Id": "req-prog-b"},
                json={
                    "institution_id": str(inst.id),
                    "program_code": f"MBS-{uuid.uuid4().hex[:5]}",
                    "title": "Master MBS",
                    "degree_type": "master",
                    "default_language": "de",
                },
            )
            assert p_b_resp.status_code == 201
            prog_b_id = uuid.UUID(p_b_resp.json()["id"])
            prog_ids.append(prog_b_id)

            # Non-admin cannot create programs or view /admin/institutions
            assert (
                client.post(
                    "/api/v1/admin/programs",
                    headers={"Authorization": f"Bearer {coord_jwt}"},
                    json={
                        "institution_id": str(inst.id),
                        "program_code": "FORBIDDEN",
                        "title": "Forbidden",
                        "degree_type": "master",
                    },
                ).status_code
                == 403
            )
            assert (
                client.get(
                    "/api/v1/admin/institutions",
                    headers={"Authorization": f"Bearer {student_jwt}"},
                ).status_code
                == 403
            )

            # 2. Seed regulations & versions for all 3 scopes: program_specific, shared, inst_wide.
            with runtime_factory() as session:
                reg_a = Regulation(
                    id=uuid.uuid4(),
                    institution_id=inst.id,
                    title="SPO Program A",
                    applicability_scope=ApplicabilityScope.PROGRAM_SPECIFIC.value,
                )
                reg_b = Regulation(
                    id=uuid.uuid4(),
                    institution_id=inst.id,
                    title="SPO Program B",
                    applicability_scope=ApplicabilityScope.PROGRAM_SPECIFIC.value,
                )
                reg_shared = Regulation(
                    id=uuid.uuid4(),
                    institution_id=inst.id,
                    title="Shared A+B Reg",
                    applicability_scope=ApplicabilityScope.SHARED.value,
                )
                reg_inst = Regulation(
                    id=uuid.uuid4(),
                    institution_id=inst.id,
                    title="Institution Wide Rahmen",
                    applicability_scope=ApplicabilityScope.INSTITUTION_WIDE.value,
                )
                ver_a = RegulationVersion(
                    id=uuid.uuid4(),
                    regulation_id=reg_a.id,
                    version_label="2026-a",
                    valid_from=date(2026, 1, 1),
                    is_current=True,
                )
                ver_b = RegulationVersion(
                    id=uuid.uuid4(),
                    regulation_id=reg_b.id,
                    version_label="2026-b",
                    valid_from=date(2026, 1, 1),
                    is_current=True,
                )
                ver_shared = RegulationVersion(
                    id=uuid.uuid4(),
                    regulation_id=reg_shared.id,
                    version_label="2026-shared",
                    valid_from=date(2026, 1, 1),
                    is_current=True,
                )
                ver_inst = RegulationVersion(
                    id=uuid.uuid4(),
                    regulation_id=reg_inst.id,
                    version_label="2026-inst",
                    valid_from=date(2026, 1, 1),
                    is_current=True,
                )
                session.add_all(
                    [
                        reg_a,
                        reg_b,
                        reg_shared,
                        reg_inst,
                        ver_a,
                        ver_b,
                        ver_shared,
                        ver_inst,
                        ProgramRegulationApplicability(
                            regulation_id=reg_a.id,
                            study_program_id=prog_a_id,
                            institution_id=inst.id,
                            regulation_applicability_scope=ApplicabilityScope.PROGRAM_SPECIFIC.value,
                        ),
                        ProgramRegulationApplicability(
                            regulation_id=reg_b.id,
                            study_program_id=prog_b_id,
                            institution_id=inst.id,
                            regulation_applicability_scope=ApplicabilityScope.PROGRAM_SPECIFIC.value,
                        ),
                        ProgramRegulationApplicability(
                            regulation_id=reg_shared.id,
                            study_program_id=prog_a_id,
                            institution_id=inst.id,
                            regulation_applicability_scope=ApplicabilityScope.SHARED.value,
                        ),
                        ProgramRegulationApplicability(
                            regulation_id=reg_shared.id,
                            study_program_id=prog_b_id,
                            institution_id=inst.id,
                            regulation_applicability_scope=ApplicabilityScope.SHARED.value,
                        ),
                    ]
                )
                session.commit()
                reg_ids.extend([reg_a.id, reg_b.id, reg_shared.id, reg_inst.id])
                ver_ids.extend([ver_a.id, ver_b.id, ver_shared.id, ver_inst.id])

            # 3. Grant memberships + verify duplicate 409 + full PATCH lifecycle + /me + /programs.
            coord_mem = client.post(
                f"/api/v1/admin/users/{coord_user.id}/memberships",
                headers={"Authorization": f"Bearer {admin_jwt}", "X-Request-Id": "req-grant-coord"},
                json={"study_program_id": str(prog_a_id), "role": "program_coordinator"},
            )
            assert coord_mem.status_code == 201
            coord_mem_id = uuid.UUID(coord_mem.json()["id"])

            dup_mem = client.post(
                f"/api/v1/admin/users/{coord_user.id}/memberships",
                headers={"Authorization": f"Bearer {admin_jwt}"},
                json={"study_program_id": str(prog_a_id), "role": "student"},
            )
            assert dup_mem.status_code == 409

            student_mem = client.post(
                f"/api/v1/admin/users/{student_user.id}/memberships",
                headers={"Authorization": f"Bearer {admin_jwt}"},
                json={
                    "study_program_id": str(prog_a_id),
                    "role": "student",
                    "expires_at": (datetime.now(UTC) + timedelta(days=10)).isoformat(),
                },
            )
            assert student_mem.status_code == 201
            student_mem_id = uuid.UUID(student_mem.json()["id"])

            faculty_mem = client.post(
                f"/api/v1/admin/users/{faculty_user.id}/memberships",
                headers={"Authorization": f"Bearer {admin_jwt}"},
                json={"study_program_id": str(prog_a_id), "role": "faculty"},
            )
            assert faculty_mem.status_code == 201

            # Verify /me and /programs for student
            me_student = client.get(
                "/api/v1/me",
                headers={"Authorization": f"Bearer {student_jwt}"},
            )
            assert me_student.status_code == 200
            assert len(me_student.json()["memberships"]) == 1
            assert "external_subject" not in me_student.text

            progs_student = client.get(
                "/api/v1/programs",
                headers={"Authorization": f"Bearer {student_jwt}"},
            )
            assert [p["id"] for p in progs_student.json()["items"]] == [str(prog_a_id)]
            assert (
                client.get(
                    f"/api/v1/programs/{prog_a_id}",
                    headers={"Authorization": f"Bearer {student_jwt}"},
                ).status_code
                == 200
            )
            assert (
                client.get(
                    f"/api/v1/programs/{prog_b_id}",
                    headers={"Authorization": f"Bearer {student_jwt}"},
                ).status_code
                == 403
            )

            # Admin sees both active programs in /api/v1/programs
            progs_admin = client.get(
                f"/api/v1/programs?institution_id={inst.id}",
                headers={"Authorization": f"Bearer {admin_jwt}"},
            )
            assert {p["id"] for p in progs_admin.json()["items"]} == {
                str(prog_a_id),
                str(prog_b_id),
            }

            # Patch student membership: role -> expiry clear -> suspend -> revoke -> reactivate.
            assert (
                client.patch(
                    f"/api/v1/admin/users/{student_user.id}/memberships/{student_mem_id}",
                    headers={"Authorization": f"Bearer {admin_jwt}"},
                    json={"role": "faculty", "expires_at": None, "status": "suspended"},
                ).status_code
                == 200
            )
            assert (
                client.patch(
                    f"/api/v1/admin/users/{student_user.id}/memberships/{student_mem_id}",
                    headers={"Authorization": f"Bearer {admin_jwt}"},
                    json={"status": "revoked"},
                ).status_code
                == 200
            )
            assert (
                client.patch(
                    f"/api/v1/admin/users/{student_user.id}/memberships/{student_mem_id}",
                    headers={"Authorization": f"Bearer {admin_jwt}"},
                    json={"status": "active", "role": "student"},
                ).status_code
                == 200
            )
            assert (
                len(
                    client.get(
                        f"/api/v1/admin/users/{student_user.id}/memberships",
                        headers={"Authorization": f"Bearer {admin_jwt}"},
                    ).json()["items"]
                )
                == 1
            )

            # 4. Upload Auth Cutover & Scope Isolation Tests!
            pdf_a = b"%PDF-1.4\n%program-a\n%%EOF\n"
            pdf_shared = b"%PDF-1.4\n%shared-ab\n%%EOF\n"
            pdf_inst = b"%PDF-1.4\n%inst-wide\n%%EOF\n"

            # Legacy ADMIN_API_TOKEN MUST be rejected with 401
            assert (
                client.post(
                    "/api/v1/admin/documents/upload",
                    headers={"Authorization": f"Bearer {EPHEMERAL_BREAK_GLASS_TOKEN}"},
                    files={"file": ("legacy.pdf", pdf_a, "application/pdf")},
                    data={
                        "regulation_version_id": str(ver_a.id),
                        "language": "de",
                        "document_type": "original",
                    },
                ).status_code
                == 401
            )

            # Student & Faculty rejected with 403
            assert (
                client.post(
                    "/api/v1/admin/documents/upload",
                    headers={"Authorization": f"Bearer {student_jwt}"},
                    files={"file": ("s.pdf", pdf_a, "application/pdf")},
                    data={
                        "regulation_version_id": str(ver_a.id),
                        "language": "de",
                        "document_type": "original",
                    },
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/v1/admin/documents/upload",
                    headers={"Authorization": f"Bearer {faculty_jwt}"},
                    files={"file": ("f.pdf", pdf_a, "application/pdf")},
                    data={
                        "regulation_version_id": str(ver_a.id),
                        "language": "de",
                        "document_type": "original",
                    },
                ).status_code
                == 403
            )

            # Coordinator A succeeds on Program A (202), denied on B/Shared/inst_wide (403).
            up_a = client.post(
                "/api/v1/admin/documents/upload",
                headers={"Authorization": f"Bearer {coord_jwt}", "X-Request-Id": "req-up-a"},
                files={"file": ("spo_a.pdf", pdf_a, "application/pdf")},
                data={
                    "regulation_version_id": str(ver_a.id),
                    "language": "de",
                    "document_type": "original",
                },
            )
            assert up_a.status_code == 202
            doc_ids.append(uuid.UUID(up_a.json()["document_id"]))

            assert (
                client.post(
                    "/api/v1/admin/documents/upload",
                    headers={"Authorization": f"Bearer {coord_jwt}"},
                    files={"file": ("spo_b.pdf", pdf_a, "application/pdf")},
                    data={
                        "regulation_version_id": str(ver_b.id),
                        "language": "de",
                        "document_type": "original",
                    },
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/v1/admin/documents/upload",
                    headers={"Authorization": f"Bearer {coord_jwt}"},
                    files={"file": ("shared_denied.pdf", pdf_shared, "application/pdf")},
                    data={
                        "regulation_version_id": str(ver_shared.id),
                        "language": "de",
                        "document_type": "original",
                    },
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/v1/admin/documents/upload",
                    headers={"Authorization": f"Bearer {coord_jwt}"},
                    files={"file": ("inst_denied.pdf", pdf_inst, "application/pdf")},
                    data={
                        "regulation_version_id": str(ver_inst.id),
                        "language": "de",
                        "document_type": "original",
                    },
                ).status_code
                == 403
            )

            # Grant Coordinator A coordinator membership on Program B too -> Shared A+B succeeds!
            assert (
                client.post(
                    f"/api/v1/admin/users/{coord_user.id}/memberships",
                    headers={"Authorization": f"Bearer {admin_jwt}"},
                    json={"study_program_id": str(prog_b_id), "role": "program_coordinator"},
                ).status_code
                == 201
            )
            up_shared = client.post(
                "/api/v1/admin/documents/upload",
                headers={"Authorization": f"Bearer {coord_jwt}", "X-Request-Id": "req-up-shared"},
                files={"file": ("shared_ok.pdf", pdf_shared, "application/pdf")},
                data={
                    "regulation_version_id": str(ver_shared.id),
                    "language": "en",
                    "document_type": "original",
                },
            )
            assert up_shared.status_code == 202
            doc_ids.append(uuid.UUID(up_shared.json()["document_id"]))

            # Invalid PDF upload by coordinator writes failed audit & cleans up
            bad_upload = client.post(
                "/api/v1/admin/documents/upload",
                headers={"Authorization": f"Bearer {coord_jwt}"},
                files={"file": ("bad.pdf", b"not-a-pdf", "application/pdf")},
                data={
                    "regulation_version_id": str(ver_a.id),
                    "language": "de",
                    "document_type": "appendix",
                },
            )
            assert bad_upload.status_code == 415

            # Platform Admin succeeds on institution_wide
            up_inst = client.post(
                "/api/v1/admin/documents/upload",
                headers={"Authorization": f"Bearer {admin_jwt}", "X-Request-Id": "req-up-inst"},
                files={"file": ("rahmen.pdf", pdf_inst, "application/pdf")},
                data={
                    "regulation_version_id": str(ver_inst.id),
                    "language": "de",
                    "document_type": "original",
                },
            )
            assert up_inst.status_code == 202
            doc_ids.append(uuid.UUID(up_inst.json()["document_id"]))

            # 5. Query /api/v1/admin/audit-logs and verify full trail without secrets/PII!
            audit_resp = client.get(
                f"/api/v1/admin/audit-logs?institution_id={inst.id}&limit=100",
                headers={"Authorization": f"Bearer {admin_jwt}"},
            )
            assert audit_resp.status_code == 200
            audit_body = audit_resp.json()
            actions_and_outcomes = {
                (item["action"], item["outcome"]) for item in audit_body["items"]
            }
            assert ("program.created", "succeeded") in actions_and_outcomes
            assert ("membership.granted", "succeeded") in actions_and_outcomes
            assert ("membership.role_changed", "succeeded") in actions_and_outcomes
            assert ("membership.expiry_changed", "succeeded") in actions_and_outcomes
            assert ("membership.suspended", "succeeded") in actions_and_outcomes
            assert ("membership.revoked", "succeeded") in actions_and_outcomes
            assert ("membership.reactivated", "succeeded") in actions_and_outcomes
            assert ("document.uploaded", "succeeded") in actions_and_outcomes
            assert ("document.uploaded", "denied") in actions_and_outcomes
            assert ("document.uploaded", "failed") in actions_and_outcomes
            assert DEV_JWT_SECRET not in audit_resp.text
            assert EPHEMERAL_BREAK_GLASS_TOKEN not in audit_resp.text
            assert coord_user.external_subject not in audit_resp.text
            assert student_user.external_subject not in audit_resp.text
            assert coord_mem_id  # referenced cleanly

            # Audit API rejects limit=101 cleanly with 422.
            over_limit = client.get(
                "/api/v1/admin/audit-logs?limit=101",
                headers={"Authorization": f"Bearer {admin_jwt}"},
            )
            assert over_limit.status_code == 422
    finally:
        _cleanup(
            migrator_factory,
            inst_ids=inst_ids,
            prog_ids=prog_ids,
            user_ids=user_ids,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=doc_ids,
            audit_ids=[],
        )
        runtime_engine.dispose()
        migrator_engine.dispose()


def test_membership_attribution_lifecycle_on_live_postgres(tmp_path: Path) -> None:
    """Verify granted_by_user_id and granted_at update on role/expiry changes on PostgreSQL."""
    settings = _build_settings(tmp_path)
    _check_pg_ready(settings)

    runtime_engine = create_db_engine(settings)
    runtime_factory = create_session_factory(runtime_engine)
    migrator_engine = create_engine(
        settings.get_sqlalchemy_url(for_migration=True),
        poolclass=pool.NullPool,
        connect_args={"options": "-csearch_path=public"},
    )
    migrator_factory = create_session_factory(migrator_engine)

    inst_ids: list[uuid.UUID] = []
    prog_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        with runtime_factory() as session:
            inst = Institution(id=uuid.uuid4(), name=f"Attr Inst {uuid.uuid4().hex[:8]}")
            prog = StudyProgram(
                id=uuid.uuid4(),
                institution_id=inst.id,
                program_code=f"AT-{uuid.uuid4().hex[:6]}",
                title="Attribution Prog",
                degree_type="master",
                default_language="en",
            )
            admin_a = User(
                id=uuid.uuid4(),
                issuer=DEV_JWT_ISSUER,
                external_subject=f"adma-{uuid.uuid4().hex[:8]}",
                global_role=GlobalRole.PLATFORM_ADMIN.value,
                is_active=True,
            )
            admin_b = User(
                id=uuid.uuid4(),
                issuer=DEV_JWT_ISSUER,
                external_subject=f"admb-{uuid.uuid4().hex[:8]}",
                global_role=GlobalRole.PLATFORM_ADMIN.value,
                is_active=True,
            )
            target = User(
                id=uuid.uuid4(),
                issuer=DEV_JWT_ISSUER,
                external_subject=f"tgt-{uuid.uuid4().hex[:8]}",
                global_role=None,
                is_active=True,
            )
            session.add_all([inst, prog, admin_a, admin_b, target])
            session.commit()
            inst_ids.append(inst.id)
            prog_ids.append(prog.id)
            user_ids.extend([admin_a.id, admin_b.id, target.id])

        p_a = _to_admin_principal(admin_a.id, admin_a.external_subject)
        p_b = _to_admin_principal(admin_b.id, admin_b.external_subject)
        svc = MembershipAdministrationService()

        with runtime_factory() as session:
            created = svc.grant_membership(
                session,
                actor=p_a,
                target_user_id=target.id,
                study_program_id=prog.id,
                role=ProgramMembershipRole.STUDENT,
                expires_at=datetime.now(UTC) + timedelta(days=5),
            )
            session.commit()
            t0 = created.granted_at
            assert created.granted_by_user_id == admin_a.id

        # Status-only suspend and reactivate by Admin B preserve Admin A attribution.
        with runtime_factory() as session:
            suspended = svc.suspend_membership(
                session,
                actor=p_b,
                target_user_id=target.id,
                membership_id=created.id,
            )
            session.commit()
            assert suspended.granted_by_user_id == admin_a.id
            assert suspended.granted_at == t0

        with runtime_factory() as session:
            reactivated = svc.reactivate_membership(
                session,
                actor=p_b,
                target_user_id=target.id,
                membership_id=created.id,
            )
            session.commit()
            assert reactivated.granted_by_user_id == admin_a.id
            assert reactivated.granted_at == t0

        # Role change by Admin B replaces attribution and timestamp atomically.
        with runtime_factory() as session:
            changed = svc.change_role(
                session,
                actor=p_b,
                target_user_id=target.id,
                membership_id=created.id,
                role=ProgramMembershipRole.FACULTY,
            )
            session.commit()
            assert changed.granted_by_user_id == admin_b.id
            assert changed.granted_at >= t0
    finally:
        _cleanup(
            migrator_factory,
            inst_ids=inst_ids,
            prog_ids=prog_ids,
            user_ids=user_ids,
            reg_ids=[],
            ver_ids=[],
            doc_ids=[],
            audit_ids=[],
        )
        runtime_engine.dispose()
        migrator_engine.dispose()


def test_upload_refresh_authorization_and_applicability_races_postgres(tmp_path: Path) -> None:
    """Verify all 5 mid-upload stale-principal races fail closed before Tx A + applicability."""
    settings = _build_settings(tmp_path)
    _check_pg_ready(settings)

    runtime_engine = create_db_engine(settings)
    runtime_factory = create_session_factory(runtime_engine)
    migrator_engine = create_engine(
        settings.get_sqlalchemy_url(for_migration=True),
        poolclass=pool.NullPool,
        connect_args={"options": "-csearch_path=public"},
    )
    migrator_factory = create_session_factory(migrator_engine)

    inst_ids: list[uuid.UUID] = []
    prog_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    reg_ids: list[uuid.UUID] = []
    ver_ids: list[uuid.UUID] = []

    try:
        with runtime_factory() as session:
            inst = Institution(id=uuid.uuid4(), name=f"Race Inst {uuid.uuid4().hex[:8]}")
            prog_a = StudyProgram(
                id=uuid.uuid4(),
                institution_id=inst.id,
                program_code=f"RA-{uuid.uuid4().hex[:6]}",
                title="Race Program A",
                degree_type="master",
                default_language="en",
            )
            prog_b = StudyProgram(
                id=uuid.uuid4(),
                institution_id=inst.id,
                program_code=f"RB-{uuid.uuid4().hex[:6]}",
                title="Race Program B",
                degree_type="master",
                default_language="en",
            )
            admin_user = User(
                id=uuid.uuid4(),
                issuer=DEV_JWT_ISSUER,
                external_subject=f"radmin-{uuid.uuid4().hex[:8]}",
                global_role=GlobalRole.PLATFORM_ADMIN.value,
                is_active=True,
            )
            coord_user = User(
                id=uuid.uuid4(),
                issuer=DEV_JWT_ISSUER,
                external_subject=f"rcoord-{uuid.uuid4().hex[:8]}",
                global_role=None,
                is_active=True,
            )
            reg_ps = Regulation(
                id=uuid.uuid4(),
                institution_id=inst.id,
                title="Race PS Reg",
                applicability_scope=ApplicabilityScope.PROGRAM_SPECIFIC.value,
            )
            reg_iw = Regulation(
                id=uuid.uuid4(),
                institution_id=inst.id,
                title="Race IW Reg",
                applicability_scope=ApplicabilityScope.INSTITUTION_WIDE.value,
            )
            reg_empty_ps = Regulation(
                id=uuid.uuid4(),
                institution_id=inst.id,
                title="Empty PS Reg",
                applicability_scope=ApplicabilityScope.PROGRAM_SPECIFIC.value,
            )
            reg_one_shared = Regulation(
                id=uuid.uuid4(),
                institution_id=inst.id,
                title="One Link Shared Reg",
                applicability_scope=ApplicabilityScope.SHARED.value,
            )
            ver_ps = RegulationVersion(
                id=uuid.uuid4(),
                regulation_id=reg_ps.id,
                version_label="v-ps",
                valid_from=date(2026, 1, 1),
                is_current=True,
            )
            ver_iw = RegulationVersion(
                id=uuid.uuid4(),
                regulation_id=reg_iw.id,
                version_label="v-iw",
                valid_from=date(2026, 1, 1),
                is_current=True,
            )
            ver_empty_ps = RegulationVersion(
                id=uuid.uuid4(),
                regulation_id=reg_empty_ps.id,
                version_label="v-eps",
                valid_from=date(2026, 1, 1),
                is_current=True,
            )
            ver_one_shared = RegulationVersion(
                id=uuid.uuid4(),
                regulation_id=reg_one_shared.id,
                version_label="v-osh",
                valid_from=date(2026, 1, 1),
                is_current=True,
            )
            session.add_all(
                [
                    inst,
                    prog_a,
                    prog_b,
                    admin_user,
                    coord_user,
                    reg_ps,
                    reg_iw,
                    reg_empty_ps,
                    reg_one_shared,
                    ver_ps,
                    ver_iw,
                    ver_empty_ps,
                    ver_one_shared,
                    ProgramRegulationApplicability(
                        regulation_id=reg_ps.id,
                        study_program_id=prog_a.id,
                        institution_id=inst.id,
                        regulation_applicability_scope=ApplicabilityScope.PROGRAM_SPECIFIC.value,
                    ),
                    ProgramRegulationApplicability(
                        regulation_id=reg_one_shared.id,
                        study_program_id=prog_a.id,
                        institution_id=inst.id,
                        regulation_applicability_scope=ApplicabilityScope.SHARED.value,
                    ),
                ]
            )
            session.commit()
            inst_ids.append(inst.id)
            prog_ids.extend([prog_a.id, prog_b.id])
            user_ids.extend([admin_user.id, coord_user.id])
            reg_ids.extend([reg_ps.id, reg_iw.id, reg_empty_ps.id, reg_one_shared.id])
            ver_ids.extend([ver_ps.id, ver_iw.id, ver_empty_ps.id, ver_one_shared.id])

        def _make_coord_principal(exp: datetime | None = None) -> HumanPrincipal:
            return HumanPrincipal(
                user_id=coord_user.id,
                issuer=coord_user.issuer,
                external_subject=coord_user.external_subject,
                global_role=None,
                is_active=True,
                memberships=(
                    ProgramMembershipGrant(
                        study_program_id=prog_a.id,
                        institution_id=inst.id,
                        role=ProgramMembershipRole.PROGRAM_COORDINATOR,
                        status=MembershipStatus.ACTIVE,
                        granted_at=datetime.now(UTC) - timedelta(days=1),
                        expires_at=None,
                    ),
                ),
                token_expires_at=exp or (datetime.now(UTC) + timedelta(minutes=10)),
            )

        def _grant_coord() -> uuid.UUID:
            mem_svc = MembershipAdministrationService()
            with runtime_factory() as session:
                existing = UserProgramMembershipRepository().get_membership(
                    session,
                    user_id=coord_user.id,
                    study_program_id=prog_a.id,
                )
                if existing is not None:
                    session.execute(
                        text(
                            "UPDATE studyreg.user_program_memberships "
                            "SET status = 'active', role = 'program_coordinator' "
                            "WHERE id = :mid"
                        ),
                        {"mid": existing.id},
                    )
                    session.commit()
                    return existing.id
                created = mem_svc.grant_membership(
                    session,
                    actor=_to_admin_principal(admin_user.id, admin_user.external_subject),
                    target_user_id=coord_user.id,
                    study_program_id=prog_a.id,
                    role=ProgramMembershipRole.PROGRAM_COORDINATOR,
                )
                session.commit()
                return created.id

        mem_id = _grant_coord()
        mem_svc = MembershipAdministrationService()

        class _HookStorage(LocalDocumentStorage):
            def __init__(self, hook: Any, **kwargs: Any) -> None:
                super().__init__(**kwargs)
                self._hook = hook
                self._fired = False

            def promote_staged_upload(self, *args: Any, **kwargs: Any) -> Any:
                res = super().promote_staged_upload(*args, **kwargs)
                if not self._fired:
                    self._fired = True
                    self._hook()
                return res

        def _run_race_scenario(
            *,
            actor: HumanPrincipal,
            version_id: uuid.UUID,
            hook: Any,
            expected_exc: type[Exception],
            payload: bytes,
        ) -> None:
            hooked_storage = _HookStorage(
                hook,
                data_dir=settings.DATA_DIR,
                document_storage_dir=settings.DOCUMENT_STORAGE_DIR,
                temp_storage_dir=settings.TEMP_STORAGE_DIR,
            )
            hooked_storage.ensure_storage_roots()
            svc = UploadOrchestrationService(
                storage=hooked_storage,
                session_factory=runtime_factory,
            )
            with pytest.raises(expected_exc):
                svc.upload_and_register(
                    regulation_version_id=version_id,
                    language="de",
                    document_type="original",
                    original_filename="race.pdf",
                    chunks=[payload],
                    actor=actor,
                    request_id=f"race-{uuid.uuid4().hex[:8]}",
                )

        # Scenario 1: Coordinator membership revoked right before Transaction A.
        def _revoke_coord() -> None:
            with runtime_factory() as session:
                mem_svc.revoke_membership(
                    session,
                    actor=_to_admin_principal(admin_user.id, admin_user.external_subject),
                    target_user_id=coord_user.id,
                    membership_id=mem_id,
                )
                session.commit()

        _run_race_scenario(
            actor=_make_coord_principal(),
            version_id=ver_ps.id,
            hook=_revoke_coord,
            expected_exc=CoordinatorAuthorizationError,
            payload=b"%PDF-1.4\n%race-1\n%%EOF\n",
        )

        # Scenario 2: Coordinator role changed to student before Transaction A.
        _grant_coord()

        def _demote_to_student() -> None:
            with runtime_factory() as session:
                mem_svc.change_role(
                    session,
                    actor=_to_admin_principal(admin_user.id, admin_user.external_subject),
                    target_user_id=coord_user.id,
                    membership_id=mem_id,
                    role=ProgramMembershipRole.STUDENT,
                )
                session.commit()

        _run_race_scenario(
            actor=_make_coord_principal(),
            version_id=ver_ps.id,
            hook=_demote_to_student,
            expected_exc=CoordinatorAuthorizationError,
            payload=b"%PDF-1.4\n%race-2\n%%EOF\n",
        )

        # Scenario 3: User deactivated before Transaction A.
        _grant_coord()

        def _deactivate_user() -> None:
            with runtime_factory() as session:
                session.execute(
                    text("UPDATE studyreg.users SET is_active = FALSE WHERE id = :uid"),
                    {"uid": coord_user.id},
                )
                session.commit()

        _run_race_scenario(
            actor=_make_coord_principal(),
            version_id=ver_ps.id,
            hook=_deactivate_user,
            expected_exc=InactiveUserError,
            payload=b"%PDF-1.4\n%race-3\n%%EOF\n",
        )

        # Scenario 4: Platform Administrator global_role removed before Transaction A.
        def _strip_platform_admin() -> None:
            with runtime_factory() as session:
                session.execute(
                    text("UPDATE studyreg.users SET global_role = NULL WHERE id = :uid"),
                    {"uid": admin_user.id},
                )
                session.commit()

        _run_race_scenario(
            actor=_to_admin_principal(admin_user.id, admin_user.external_subject),
            version_id=ver_iw.id,
            hook=_strip_platform_admin,
            expected_exc=InstitutionWideForbiddenError,
            payload=b"%PDF-1.4\n%race-4\n%%EOF\n",
        )

        # Scenario 5: Verified token expires before Transaction A.
        with runtime_factory() as session:
            session.execute(
                text("UPDATE studyreg.users SET global_role = 'platform_admin' WHERE id = :uid"),
                {"uid": admin_user.id},
            )
            session.execute(
                text("UPDATE studyreg.users SET is_active = TRUE WHERE id = :uid"),
                {"uid": coord_user.id},
            )
            session.commit()
        _grant_coord()

        short_exp_coord = _make_coord_principal(exp=datetime.now(UTC) + timedelta(milliseconds=150))
        _run_race_scenario(
            actor=short_exp_coord,
            version_id=ver_ps.id,
            hook=lambda: time.sleep(0.25),
            expected_exc=AuthenticationError,
            payload=b"%PDF-1.4\n%race-5\n%%EOF\n",
        )

        # Verify zero SourceDocuments and zero SUCCEEDED audits created, plus DENIED audits.
        with runtime_factory() as session:
            doc_count = session.execute(
                text(
                    "SELECT count(*) FROM studyreg.source_documents "
                    "WHERE regulation_version_id = ANY(:vids)"
                ),
                {"vids": [ver_ps.id, ver_iw.id]},
            ).scalar()
            assert doc_count == 0
            audits = SecurityAuditLogRepository().list_logs(
                session,
                action="document.uploaded",
                institution_id=inst.id,
                limit=50,
            )
            assert not any(a.outcome == AuditOutcome.SUCCEEDED.value for a in audits)
            denied_audits = [a for a in audits if a.outcome == AuditOutcome.DENIED.value]
            assert len(denied_audits) == 5
            # Verify intents with newly promoted PDFs were marked cleanup_pending safely.
            intents = (
                session.execute(
                    text(
                        "SELECT status FROM studyreg.upload_intents "
                        "WHERE regulation_version_id = ANY(:vids)"
                    ),
                    {"vids": [ver_ps.id, ver_iw.id]},
                )
                .scalars()
                .all()
            )
            assert intents and all(
                status_val == UploadIntentStatus.CLEANUP_PENDING.value for status_val in intents
            )

        # Scenario 6: Applicability integrity fails closed for both Admin & Coordinator on live PG.
        plain_storage = LocalDocumentStorage(
            data_dir=settings.DATA_DIR,
            document_storage_dir=settings.DOCUMENT_STORAGE_DIR,
            temp_storage_dir=settings.TEMP_STORAGE_DIR,
        )
        plain_storage.ensure_storage_roots()
        plain_svc = UploadOrchestrationService(
            storage=plain_storage, session_factory=runtime_factory
        )
        for bad_ver in (ver_empty_ps.id, ver_one_shared.id):
            for caller in (
                _make_coord_principal(),
                _to_admin_principal(admin_user.id, admin_user.external_subject),
            ):
                with pytest.raises(RegistrationIntegrityError):
                    plain_svc.upload_and_register(
                        regulation_version_id=bad_ver,
                        language="de",
                        document_type="original",
                        original_filename="invalid_app.pdf",
                        chunks=[b"%PDF-1.4\n%%EOF\n"],
                        actor=caller,
                    )
    finally:
        with migrator_factory() as session:
            session.execute(
                text(
                    "DELETE FROM studyreg.upload_intents WHERE regulation_version_id = ANY(:vids)"
                ),
                {"vids": ver_ids},
            )
            session.commit()
        _cleanup(
            migrator_factory,
            inst_ids=inst_ids,
            prog_ids=prog_ids,
            user_ids=user_ids,
            reg_ids=reg_ids,
            ver_ids=ver_ids,
            doc_ids=[],
            audit_ids=[],
        )
        runtime_engine.dispose()
        migrator_engine.dispose()


def test_audit_privilege_migration_downgrade_and_reupgrade_preserves_data(
    tmp_path: Path,
) -> None:
    """Verify Alembic 1055a820011e downgrade restores default privileges and re-upgrade locks."""
    settings = _build_settings(tmp_path)
    _check_pg_ready(settings)

    runtime_engine = create_db_engine(settings)
    runtime_factory = create_session_factory(runtime_engine)
    migrator_engine = create_engine(
        settings.get_sqlalchemy_url(for_migration=True),
        poolclass=pool.NullPool,
        connect_args={"options": "-csearch_path=public"},
    )
    migrator_factory = create_session_factory(migrator_engine)

    project_root = Path(__file__).resolve().parents[2]
    alembic_cfg = AlembicConfig(str(project_root / "alembic.ini"))
    audit_ids: list[uuid.UUID] = []

    try:
        with runtime_factory() as session:
            seeded = SecurityAuditService().record_event(
                session,
                actor=AuditActorContext.for_reconciler("reconciler-mig-roundtrip"),
                action="reconciler.check",
                resource_type="audit_table",
                outcome=AuditOutcome.SUCCEEDED,
            )
            session.commit()
            audit_ids.append(seeded.id)

        # Downgrade 1055a820011e -> 8a7fd822fa89: prior privileges restored, audit row intact.
        alembic_command.downgrade(alembic_cfg, "8a7fd822fa89")
        with runtime_factory() as session:
            assert (
                session.execute(
                    text(
                        "SELECT has_table_privilege('studyreg_app', "
                        "'studyreg.security_audit_logs', 'DELETE')"
                    )
                ).scalar()
                is True
            )
            row_count = session.execute(
                text("SELECT count(*) FROM studyreg.security_audit_logs WHERE id = :aid"),
                {"aid": seeded.id},
            ).scalar()
            assert row_count == 1

        # Re-upgrade 8a7fd822fa89 -> 1055a820011e: UPDATE/DELETE/TRUNCATE revoked again.
        alembic_command.upgrade(alembic_cfg, "head")
        with runtime_factory() as session:
            for priv, expected in (
                ("SELECT", True),
                ("INSERT", True),
                ("UPDATE", False),
                ("DELETE", False),
                ("TRUNCATE", False),
            ):
                allowed = session.execute(
                    text(
                        "SELECT has_table_privilege('studyreg_app', "
                        "'studyreg.security_audit_logs', :priv)"
                    ),
                    {"priv": priv},
                ).scalar()
                assert allowed is expected
    finally:
        alembic_command.upgrade(alembic_cfg, "head")
        _cleanup(
            migrator_factory,
            inst_ids=[],
            prog_ids=[],
            user_ids=[],
            reg_ids=[],
            ver_ids=[],
            doc_ids=[],
            audit_ids=audit_ids,
        )
        runtime_engine.dispose()
        migrator_engine.dispose()
