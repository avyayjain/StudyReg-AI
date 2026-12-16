"""Live PostgreSQL & FastAPI integration tests for Phase 1D-D security, audit & RBAC cutover."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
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
    ProgramMembershipRole,
    ProgramRegulationApplicability,
    Regulation,
    RegulationVersion,
    SecurityAuditLog,
    StudyProgram,
    User,
)
from studyreg.repositories import SecurityAuditLogRepository, UserProgramMembershipRepository
from studyreg.security import issue_dev_token
from studyreg.services import (
    AuditActorContext,
    AuditLoggingError,
    DuplicateMembershipError,
    MembershipAdministrationService,
    SecurityAuditService,
)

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
