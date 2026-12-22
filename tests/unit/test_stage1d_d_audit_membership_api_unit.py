"""Unit and route tests for Stage 1D-D audit trail, membership admin, and protected APIs."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from studyreg.api import main as api_main
from studyreg.api.dependencies import (
    get_current_human_principal,
    get_institution_repository,
    get_membership_admin_service,
    get_program_admin_service,
    get_security_audit_service,
    get_study_program_repository,
)
from studyreg.config import Settings
from studyreg.db import get_db_session
from studyreg.models import (
    ApplicabilityScope,
    AuditActorType,
    AuditOutcome,
    GlobalRole,
    IngestionJob,
    Institution,
    MembershipStatus,
    ProgramMembershipRole,
    ProgramRegulationApplicability,
    Regulation,
    RegulationVersion,
    SecurityAuditLog,
    SourceDocument,
    StudyProgram,
    User,
    UserProgramMembership,
)
from studyreg.repositories.security_audit_log import MAX_AUDIT_LIST_LIMIT
from studyreg.schemas import GrantMembershipRequest, PatchMembershipRequest
from studyreg.security import (
    REDACTED_EMAIL,
    REDACTED_IBAN,
    REDACTED_PHONE,
    REDACTED_STUDENT_ID,
    CoordinatorAuthorizationError,
    HumanPrincipal,
    InstitutionWideForbiddenError,
    PlatformAdminRequiredError,
    ProgramMembershipGrant,
)
from studyreg.services import (
    AuditActorContext,
    AuditLoggingError,
    DuplicateMembershipError,
    InvalidMembershipTransitionError,
    MembershipAdministrationService,
    MembershipRecordSummary,
    MembershipValidationError,
    RegistrationIntegrityError,
    SecurityAuditService,
    UploadOrchestrationService,
)
from studyreg.storage import LocalDocumentStorage

pytestmark = pytest.mark.unit


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        APP_NAME="StudyReg AI Test",
        APP_ENV="test",
        DEBUG=True,
        SECRET_KEY="stage1dd-unit-secret-key",
        DATABASE_USER="studyreg_app",
        DATABASE_PASS="RuntimeSecret#11",
        DATABASE_HOST="localhost",
        DATABASE_PORT=5432,
        DATABASE_DB="studyreg_ai",
        DATABASE_SCHEMA="studyreg",
        MIGRATION_USER="studyreg_migrator",
        MIGRATION_PASS="MigrationSecret#22",
        ADMIN_API_TOKEN="unit-bootstrap-breakglass-token",
        AUTH_PROVIDER="dev",
        DEV_AUTH_SECRET="unit-dev-jwt-secret-key-stage1dd-1234",
        DATA_DIR=tmp_path / "data",
        DOCUMENT_STORAGE_DIR=tmp_path / "data" / "documents",
        TEMP_STORAGE_DIR=tmp_path / "data" / "temp",
    )


def _human_admin() -> HumanPrincipal:
    return HumanPrincipal(
        user_id=uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
        issuer="https://dev.studyreg.local",
        external_subject="secret-admin-subject-never-expose",
        global_role=GlobalRole.PLATFORM_ADMIN,
        is_active=True,
        memberships=(),
        token_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


def _human_member(
    *,
    program_id: uuid.UUID,
    institution_id: uuid.UUID,
    role: ProgramMembershipRole = ProgramMembershipRole.STUDENT,
    expired_program_id: uuid.UUID | None = None,
) -> HumanPrincipal:
    now = datetime.now(UTC)
    grants = [
        ProgramMembershipGrant(
            study_program_id=program_id,
            institution_id=institution_id,
            role=role,
            status=MembershipStatus.ACTIVE,
            granted_at=now - timedelta(days=2),
            expires_at=now + timedelta(days=30),
        )
    ]
    if expired_program_id is not None:
        grants.append(
            ProgramMembershipGrant(
                study_program_id=expired_program_id,
                institution_id=institution_id,
                role=ProgramMembershipRole.STUDENT,
                status=MembershipStatus.ACTIVE,
                granted_at=now - timedelta(days=10),
                expires_at=now - timedelta(minutes=5),
            )
        )
    return HumanPrincipal(
        user_id=uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"),
        issuer="https://dev.studyreg.local",
        external_subject="secret-student-subject-never-expose",
        global_role=None,
        is_active=True,
        memberships=tuple(grants),
        token_expires_at=now + timedelta(hours=1),
    )


class _DummySession:
    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0
        self.closed = 0

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed += 1


def _build_api_app(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    principal: HumanPrincipal | None,
) -> FastAPI:
    class _DummyEngine:
        def dispose(self) -> None:
            return None

    monkeypatch.setattr(api_main, "create_db_engine", lambda _cfg: _DummyEngine())
    monkeypatch.setattr(api_main, "create_session_factory", lambda _eng: lambda: None)

    app = api_main.create_app(_make_settings(tmp_path))
    if principal is not None:
        app.dependency_overrides[get_current_human_principal] = lambda: principal
    return app


def test_audit_actor_context_enforces_human_vs_non_human_invariants() -> None:
    """Human events require actor_user_id; non-human require actor_identifier only."""
    uid = uuid.uuid4()
    human_ctx = AuditActorContext(
        actor_type=AuditActorType.HUMAN_USER,
        actor_user_id=uid,
        request_id="req-abc",
    )
    assert human_ctx.actor_user_id == uid
    assert human_ctx.actor_identifier is None

    worker_ctx = AuditActorContext.for_worker("worker-pod-1")
    assert worker_ctx.actor_type == AuditActorType.WORKER_SERVICE
    assert worker_ctx.actor_identifier == "worker-pod-1"
    assert worker_ctx.actor_user_id is None

    reconciler_ctx = AuditActorContext.for_reconciler("reconciler-cron")
    assert reconciler_ctx.actor_type == AuditActorType.RECONCILER_JOB

    break_glass_ctx = AuditActorContext.for_break_glass("bootstrap-token-slot-1")
    assert break_glass_ctx.actor_type == AuditActorType.BREAK_GLASS_TOKEN

    with pytest.raises(AuditLoggingError):
        AuditActorContext(actor_type=AuditActorType.HUMAN_USER, actor_user_id=None)
    with pytest.raises(AuditLoggingError):
        AuditActorContext(
            actor_type=AuditActorType.HUMAN_USER,
            actor_user_id=uid,
            actor_identifier="unexpected",
        )
    with pytest.raises(AuditLoggingError):
        AuditActorContext(
            actor_type=AuditActorType.WORKER_SERVICE,
            actor_user_id=uid,
            actor_identifier="worker-1",
        )
    with pytest.raises(AuditLoggingError):
        AuditActorContext(
            actor_type=AuditActorType.BREAK_GLASS_TOKEN,
            actor_identifier="   ",
        )


def test_security_audit_service_sanitizes_metadata_and_never_commits() -> None:
    """Allowlist drops secrets/PII keys, scrubs strings, and avoids session.commit()."""
    recorded: list[SecurityAuditLog] = []

    class _FakeRepo:
        def append(self, session: Any, entry: SecurityAuditLog) -> SecurityAuditLog:
            recorded.append(entry)
            return entry

    dummy_session = _DummySession()
    svc = SecurityAuditService(audit_repo=_FakeRepo())  # type: ignore[arg-type]
    admin = _human_admin()

    entry = svc.record_event(
        dummy_session,  # type: ignore[arg-type]
        actor=AuditActorContext.from_human_principal(admin, request_id="req-student-email@htw.de"),
        action="membership.granted",
        resource_type="user_program_membership",
        resource_id=uuid.uuid4(),
        outcome=AuditOutcome.SUCCEEDED,
        metadata={
            "role": "program_coordinator",
            "reason_code": (
                "Email max@htw-berlin.de Tel +49 30 12345678 "
                "IBAN DE89370400440532013000 Matrikelnummer 1234567"
            ),
            "bearer_token": "super-secret-jwt-value",
            "password": "my-secret-password",
            "email": "student@example.org",
            "external_subject": "oidc-sub-123",
            "claims": {"sub": "secret"},
        },
    )

    assert len(recorded) == 1
    assert dummy_session.commits == 0
    assert dummy_session.rollbacks == 0
    assert REDACTED_EMAIL in (entry.request_id or "")
    assert "max@htw-berlin.de" not in str(entry.audit_metadata)
    assert REDACTED_EMAIL in entry.audit_metadata["reason_code"]
    assert REDACTED_PHONE in entry.audit_metadata["reason_code"]
    assert REDACTED_IBAN in entry.audit_metadata["reason_code"]
    assert REDACTED_STUDENT_ID in entry.audit_metadata["reason_code"]
    for forbidden_key in ("bearer_token", "password", "email", "external_subject", "claims"):
        assert forbidden_key not in entry.audit_metadata
    assert "super-secret-jwt-value" not in str(entry.audit_metadata)


def test_membership_administration_service_validation_and_transitions() -> None:
    """MembershipAdministrationService enforces admin-only access and clean transitions."""
    now = datetime.now(UTC)
    inst_id = uuid.uuid4()
    prog_id = uuid.uuid4()
    target_user_id = uuid.uuid4()
    admin = _human_admin()
    coordinator = _human_member(
        program_id=prog_id,
        institution_id=inst_id,
        role=ProgramMembershipRole.PROGRAM_COORDINATOR,
    )

    inst = Institution(id=inst_id, name="HTW Berlin", is_active=True)
    prog = StudyProgram(
        id=prog_id,
        institution_id=inst_id,
        program_code="MPMD",
        title="M.Sc. MPMD",
        degree_type="master",
        default_language="en",
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    target_user = User(
        id=target_user_id,
        issuer="https://dev.studyreg.local",
        external_subject="user-1",
        global_role=None,
        is_active=True,
    )
    memberships: dict[uuid.UUID, UserProgramMembership] = {}
    audits: list[SecurityAuditLog] = []

    class _UserRepo:
        def get_by_id(self, _s: Any, uid: uuid.UUID, **_kw: Any) -> User | None:
            return target_user if uid == target_user_id else None

    class _ProgRepo:
        def get_by_id(self, _s: Any, pid: uuid.UUID, **_kw: Any) -> StudyProgram | None:
            return prog if pid == prog_id else None

    class _InstRepo:
        def get_by_id(self, _s: Any, iid: uuid.UUID, **_kw: Any) -> Institution | None:
            return inst if iid == inst_id else None

    class _MemRepo:
        def get_membership(
            self, _s: Any, *, user_id: uuid.UUID, study_program_id: uuid.UUID, **_kw: Any
        ) -> UserProgramMembership | None:
            for item in memberships.values():
                if item.user_id == user_id and item.study_program_id == study_program_id:
                    return item
            return None

        def get_by_id(self, _s: Any, mid: uuid.UUID, **_kw: Any) -> UserProgramMembership | None:
            return memberships.get(mid)

        def create(self, _s: Any, m: UserProgramMembership) -> UserProgramMembership:
            m.id = uuid.uuid4()
            m.created_at = now
            m.updated_at = now
            memberships[m.id] = m
            return m

        def flush_changes(self, _s: Any, m: UserProgramMembership) -> UserProgramMembership:
            m.updated_at = datetime.now(UTC)
            return m

    class _AuditRepo:
        def append(self, _s: Any, entry: SecurityAuditLog) -> SecurityAuditLog:
            entry.id = uuid.uuid4()
            audits.append(entry)
            return entry

    svc = MembershipAdministrationService(
        user_repo=_UserRepo(),  # type: ignore[arg-type]
        program_repo=_ProgRepo(),  # type: ignore[arg-type]
        institution_repo=_InstRepo(),  # type: ignore[arg-type]
        membership_repo=_MemRepo(),  # type: ignore[arg-type]
        audit_service=SecurityAuditService(audit_repo=_AuditRepo()),  # type: ignore[arg-type]
    )
    session = _DummySession()

    # Coordinator cannot manage memberships.
    with pytest.raises(PlatformAdminRequiredError):
        svc.grant_membership(
            session,  # type: ignore[arg-type]
            actor=coordinator,
            target_user_id=target_user_id,
            study_program_id=prog_id,
            role=ProgramMembershipRole.STUDENT,
        )

    # Cannot grant platform_admin via program memberships.
    with pytest.raises(MembershipValidationError):
        svc.grant_membership(
            session,  # type: ignore[arg-type]
            actor=admin,
            target_user_id=target_user_id,
            study_program_id=prog_id,
            role="platform_admin",
        )

    # Grant -> Duplicate rejected -> Role change -> Suspend -> Revoke -> Reactivate.
    granted = svc.grant_membership(
        session,  # type: ignore[arg-type]
        actor=admin,
        target_user_id=target_user_id,
        study_program_id=prog_id,
        role=ProgramMembershipRole.STUDENT,
        expires_at=now + timedelta(days=30),
    )
    assert granted.role == "student"
    assert granted.status == "active"

    with pytest.raises(DuplicateMembershipError):
        svc.grant_membership(
            session,  # type: ignore[arg-type]
            actor=admin,
            target_user_id=target_user_id,
            study_program_id=prog_id,
            role=ProgramMembershipRole.FACULTY,
        )

    svc.change_role(
        session,  # type: ignore[arg-type]
        actor=admin,
        target_user_id=target_user_id,
        membership_id=granted.id,
        role=ProgramMembershipRole.PROGRAM_COORDINATOR,
    )
    svc.suspend_membership(
        session,  # type: ignore[arg-type]
        actor=admin,
        target_user_id=target_user_id,
        membership_id=granted.id,
    )
    with pytest.raises(InvalidMembershipTransitionError):
        svc.suspend_membership(
            session,  # type: ignore[arg-type]
            actor=admin,
            target_user_id=target_user_id,
            membership_id=granted.id,
        )
    svc.revoke_membership(
        session,  # type: ignore[arg-type]
        actor=admin,
        target_user_id=target_user_id,
        membership_id=granted.id,
    )
    with pytest.raises(InvalidMembershipTransitionError):
        svc.change_role(
            session,  # type: ignore[arg-type]
            actor=admin,
            target_user_id=target_user_id,
            membership_id=granted.id,
            role=ProgramMembershipRole.STUDENT,
        )
    reactivated = svc.reactivate_membership(
        session,  # type: ignore[arg-type]
        actor=admin,
        target_user_id=target_user_id,
        membership_id=granted.id,
    )
    assert reactivated.status == "active"
    assert session.commits == 0
    assert [a.action for a in audits] == [
        "membership.granted",
        "membership.role_changed",
        "membership.suspended",
        "membership.revoked",
        "membership.reactivated",
    ]


def test_membership_request_schema_guards() -> None:
    """Membership schemas forbid platform_admin role, empty patches, and null role/status."""
    with pytest.raises(ValidationError):
        GrantMembershipRequest(study_program_id=uuid.uuid4(), role="platform_admin")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        PatchMembershipRequest()
    with pytest.raises(ValidationError):
        PatchMembershipRequest(role=None)
    # Explicitly clearing expires_at is valid.
    clear_exp = PatchMembershipRequest(expires_at=None)
    assert "expires_at" in clear_exp.model_fields_set


def test_me_and_programs_routes_enforce_auth_and_hide_sensitive_fields(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """`/api/v1/me` and `/api/v1/programs*` enforce RBAC and hide internal credentials."""
    now = datetime.now(UTC)
    inst_id = uuid.uuid4()
    prog_active_id = uuid.uuid4()
    prog_expired_id = uuid.uuid4()
    prog_other_id = uuid.uuid4()
    student = _human_member(
        program_id=prog_active_id,
        institution_id=inst_id,
        expired_program_id=prog_expired_id,
    )

    prog_active = StudyProgram(
        id=prog_active_id,
        institution_id=inst_id,
        program_code="MPMD",
        title="Master MPMD",
        degree_type="master",
        default_language="en",
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    prog_other = StudyProgram(
        id=prog_other_id,
        institution_id=inst_id,
        program_code="MBS",
        title="Master MBS",
        degree_type="master",
        default_language="de",
        is_active=True,
        created_at=now,
        updated_at=now,
    )

    class _FakeProgRepo:
        def list_programs(self, _s: Any, **_kw: Any) -> list[StudyProgram]:
            return [prog_other, prog_active]

        def list_by_ids(self, _s: Any, ids: list[uuid.UUID], **_kw: Any) -> list[StudyProgram]:
            return [p for p in (prog_active, prog_other) if p.id in set(ids)]

        def get_by_id(self, _s: Any, pid: uuid.UUID) -> StudyProgram | None:
            return {prog_active_id: prog_active, prog_other_id: prog_other}.get(pid)

    # 1. Unauthenticated caller fails with 401 on /me and /programs
    anon_app = _build_api_app(monkeypatch, tmp_path, principal=None)
    anon_app.dependency_overrides[get_db_session] = lambda: _DummySession()
    with TestClient(anon_app) as client:
        assert client.get("/api/v1/me").status_code == 401
        assert client.get("/api/v1/programs").status_code == 401
        assert client.get(f"/api/v1/programs/{prog_active_id}").status_code == 401
        assert client.get(f"/api/v1/programs/{prog_active_id}/regulations").status_code == 401
        assert (
            client.get(
                f"/api/v1/programs/{prog_active_id}/documents/{uuid.uuid4()}/status"
            ).status_code
            == 401
        )
        # ADMIN_API_TOKEN is also rejected on /me and /admin/audit-logs
        headers = {"Authorization": "Bearer unit-bootstrap-breakglass-token"}
        assert client.get("/api/v1/me", headers=headers).status_code == 401
        assert client.get("/api/v1/admin/audit-logs", headers=headers).status_code == 401

    # 2. Student sees active unexpired membership on /me and /programs, 403 on other & admin routes.
    student_app = _build_api_app(monkeypatch, tmp_path, principal=student)
    student_app.dependency_overrides[get_db_session] = lambda: _DummySession()
    student_app.dependency_overrides[get_study_program_repository] = lambda: _FakeProgRepo()
    with TestClient(student_app) as client:
        me_resp = client.get("/api/v1/me")
        assert me_resp.status_code == 200
        me_body = me_resp.json()
        assert me_body["user_id"] == str(student.user_id)
        assert me_body["global_role"] is None
        assert len(me_body["memberships"]) == 1
        assert me_body["memberships"][0]["study_program_id"] == str(prog_active_id)
        assert "external_subject" not in me_resp.text
        assert "secret-student-subject" not in me_resp.text

        progs_resp = client.get("/api/v1/programs")
        assert progs_resp.status_code == 200
        assert [item["id"] for item in progs_resp.json()["items"]] == [str(prog_active_id)]

        assert client.get(f"/api/v1/programs/{prog_active_id}").status_code == 200
        assert client.get(f"/api/v1/programs/{prog_other_id}").status_code == 403
        assert client.get(f"/api/v1/programs/{prog_other_id}/regulations").status_code == 403
        assert (
            client.get(
                f"/api/v1/programs/{prog_other_id}/documents/{uuid.uuid4()}/status"
            ).status_code
            == 403
        )
        assert client.get("/api/v1/admin/institutions").status_code == 403
        assert client.get("/api/v1/admin/programs").status_code == 403
        assert client.get("/api/v1/admin/audit-logs").status_code == 403
        assert client.get(f"/api/v1/admin/users/{uuid.uuid4()}/memberships").status_code == 403

    # 3. Admin routes accessible cleanly to Platform Admin
    admin_app = _build_api_app(monkeypatch, tmp_path, principal=_human_admin())
    admin_app.dependency_overrides[get_db_session] = lambda: _DummySession()
    admin_app.dependency_overrides[get_study_program_repository] = lambda: _FakeProgRepo()
    admin_app.dependency_overrides[get_institution_repository] = lambda: type(
        "FakeInstRepo",
        (),
        {"list_institutions": lambda self, _s, **_kw: []},
    )()
    admin_app.dependency_overrides[get_program_admin_service] = lambda: type(
        "FakeProgAdmin", (), {}
    )()
    admin_app.dependency_overrides[get_membership_admin_service] = lambda: type(
        "FakeMemAdmin",
        (),
        {
            "list_user_memberships": lambda self, _s, **_kw: [
                MembershipRecordSummary(
                    id=uuid.uuid4(),
                    user_id=student.user_id,
                    study_program_id=prog_active_id,
                    institution_id=inst_id,
                    program_code="MPMD",
                    program_title="Master MPMD",
                    role="student",
                    status="active",
                    granted_by_user_id=None,
                    granted_at=now,
                    expires_at=None,
                    created_at=now,
                    updated_at=now,
                )
            ]
        },
    )()
    admin_app.dependency_overrides[get_security_audit_service] = lambda: type(
        "FakeAuditSvc",
        (),
        {
            "list_logs": lambda self, _s, **_kw: [],
            "count_logs": lambda self, _s, **_kw: 0,
        },
    )()

    with TestClient(admin_app) as client:
        assert client.get("/api/v1/admin/institutions").status_code == 200
        assert client.get("/api/v1/admin/programs").status_code == 200
        assert len(client.get("/api/v1/programs").json()["items"]) == 2
        assert client.get(f"/api/v1/admin/users/{student.user_id}/memberships").status_code == 200
        assert client.get("/api/v1/admin/audit-logs").status_code == 200
        assert client.get("/api/v1/admin/audit-logs?limit=100").status_code == 200
        assert client.get("/api/v1/admin/audit-logs?limit=101").status_code == 422


def test_audit_pagination_maximum_is_100() -> None:
    """Repository and SecurityAuditService enforce MAX_AUDIT_LIST_LIMIT == 100."""
    assert MAX_AUDIT_LIST_LIMIT == 100
    from studyreg.repositories import SecurityAuditLogRepository

    repo = SecurityAuditLogRepository()
    svc = SecurityAuditService(audit_repo=repo)
    session = _DummySession()

    with pytest.raises(ValueError):
        repo.list_logs(session, limit=101)  # type: ignore[arg-type]
    with pytest.raises(AuditLoggingError):
        svc.list_logs(session, limit=101)  # type: ignore[arg-type]


def test_membership_attribution_updates_on_role_and_expiry_and_preserves_on_status_only() -> None:
    """Role/expiry edits update granted_by_user_id/granted_at; status-only edits preserve them."""
    now = datetime.now(UTC)
    inst_id = uuid.uuid4()
    prog_id = uuid.uuid4()
    target_user_id = uuid.uuid4()
    admin_one = _human_admin()
    admin_two = HumanPrincipal(
        user_id=uuid.UUID("cccccccc-cccc-cccc-cccc-cccccccccccc"),
        issuer="https://dev.studyreg.local",
        external_subject="admin-two-sub",
        global_role=GlobalRole.PLATFORM_ADMIN,
        is_active=True,
        memberships=(),
        token_expires_at=now + timedelta(hours=1),
    )

    inst = Institution(id=inst_id, name="HTW Berlin", is_active=True)
    prog = StudyProgram(
        id=prog_id,
        institution_id=inst_id,
        program_code="MPMD",
        title="M.Sc. MPMD",
        degree_type="master",
        default_language="en",
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    target_user = User(
        id=target_user_id,
        issuer="https://dev.studyreg.local",
        external_subject="user-attr",
        global_role=None,
        is_active=True,
    )
    memberships: dict[uuid.UUID, UserProgramMembership] = {}
    audits: list[SecurityAuditLog] = []

    class _UserRepo:
        def get_by_id(self, _s: Any, uid: uuid.UUID, **_kw: Any) -> User | None:
            return target_user if uid == target_user_id else None

    class _ProgRepo:
        def get_by_id(self, _s: Any, pid: uuid.UUID, **_kw: Any) -> StudyProgram | None:
            return prog if pid == prog_id else None

    class _InstRepo:
        def get_by_id(self, _s: Any, iid: uuid.UUID, **_kw: Any) -> Institution | None:
            return inst if iid == inst_id else None

    class _MemRepo:
        def get_membership(
            self, _s: Any, *, user_id: uuid.UUID, study_program_id: uuid.UUID, **_kw: Any
        ) -> UserProgramMembership | None:
            for item in memberships.values():
                if item.user_id == user_id and item.study_program_id == study_program_id:
                    return item
            return None

        def get_by_id(self, _s: Any, mid: uuid.UUID, **_kw: Any) -> UserProgramMembership | None:
            return memberships.get(mid)

        def create(self, _s: Any, m: UserProgramMembership) -> UserProgramMembership:
            m.id = uuid.uuid4()
            m.created_at = now
            m.updated_at = now
            memberships[m.id] = m
            return m

        def flush_changes(self, _s: Any, m: UserProgramMembership) -> UserProgramMembership:
            m.updated_at = datetime.now(UTC)
            return m

    class _AuditRepo:
        def append(self, _s: Any, entry: SecurityAuditLog) -> SecurityAuditLog:
            entry.id = uuid.uuid4()
            audits.append(entry)
            return entry

    svc = MembershipAdministrationService(
        user_repo=_UserRepo(),  # type: ignore[arg-type]
        program_repo=_ProgRepo(),  # type: ignore[arg-type]
        institution_repo=_InstRepo(),  # type: ignore[arg-type]
        membership_repo=_MemRepo(),  # type: ignore[arg-type]
        audit_service=SecurityAuditService(audit_repo=_AuditRepo()),  # type: ignore[arg-type]
    )
    session = _DummySession()

    initial_exp = now + timedelta(days=20)
    granted = svc.grant_membership(
        session,  # type: ignore[arg-type]
        actor=admin_one,
        target_user_id=target_user_id,
        study_program_id=prog_id,
        role=ProgramMembershipRole.STUDENT,
        expires_at=initial_exp,
    )
    assert granted.granted_by_user_id == admin_one.user_id
    t_initial = granted.granted_at

    # No-op role and expiry updates preserve old attribution and emit no audit.
    noop_role = svc.change_role(
        session,  # type: ignore[arg-type]
        actor=admin_two,
        target_user_id=target_user_id,
        membership_id=granted.id,
        role=ProgramMembershipRole.STUDENT,
    )
    noop_exp = svc.update_expiry(
        session,  # type: ignore[arg-type]
        actor=admin_two,
        target_user_id=target_user_id,
        membership_id=granted.id,
        expires_at=initial_exp,
    )
    assert noop_role.granted_by_user_id == admin_one.user_id
    assert noop_exp.granted_at == t_initial
    assert len(audits) == 1

    # Status-only suspend / reactivate / revoke preserve attribution.
    suspended = svc.suspend_membership(
        session,  # type: ignore[arg-type]
        actor=admin_two,
        target_user_id=target_user_id,
        membership_id=granted.id,
    )
    assert suspended.granted_by_user_id == admin_one.user_id
    assert suspended.granted_at == t_initial

    reactivated = svc.reactivate_membership(
        session,  # type: ignore[arg-type]
        actor=admin_two,
        target_user_id=target_user_id,
        membership_id=granted.id,
    )
    assert reactivated.granted_by_user_id == admin_one.user_id
    assert reactivated.granted_at == t_initial

    # Actual change_role replaces attribution.
    role_updated = svc.change_role(
        session,  # type: ignore[arg-type]
        actor=admin_two,
        target_user_id=target_user_id,
        membership_id=granted.id,
        role=ProgramMembershipRole.FACULTY,
    )
    assert role_updated.granted_by_user_id == admin_two.user_id
    assert role_updated.granted_at >= t_initial

    # Actual update_expiry replaces attribution back to admin_one.
    exp_updated = svc.update_expiry(
        session,  # type: ignore[arg-type]
        actor=admin_one,
        target_user_id=target_user_id,
        membership_id=granted.id,
        expires_at=now + timedelta(days=60),
    )
    assert exp_updated.granted_by_user_id == admin_one.user_id

    # Expired reactivation + expiry clear via apply_patch updates attribution to admin_two.
    stored = memberships[granted.id]
    stored.status = MembershipStatus.SUSPENDED.value
    stored.granted_at = now - timedelta(days=2)
    stored.expires_at = now - timedelta(minutes=5)
    patched = svc.apply_patch(
        session,  # type: ignore[arg-type]
        actor=admin_two,
        target_user_id=target_user_id,
        membership_id=granted.id,
        status=MembershipStatus.ACTIVE,
        expires_at=None,
    )
    assert patched.granted_by_user_id == admin_two.user_id
    assert patched.expires_at is None
    assert patched.granted_at >= exp_updated.granted_at

    # Status-only revoke preserves admin_two.
    revoked = svc.revoke_membership(
        session,  # type: ignore[arg-type]
        actor=admin_one,
        target_user_id=target_user_id,
        membership_id=granted.id,
    )
    assert revoked.granted_by_user_id == admin_two.user_id
    assert revoked.granted_at == patched.granted_at


def test_upload_orchestration_enforces_scope_rbac_and_applicability_unit(tmp_path: Path) -> None:
    """UploadOrchestrationService enforces fresh auth, applicability integrity, and scope RBAC."""
    now = datetime.now(UTC)
    inst_id = uuid.uuid4()
    other_inst_id = uuid.uuid4()
    prog_a = uuid.uuid4()
    prog_b = uuid.uuid4()
    prog_foreign = uuid.uuid4()
    ver_id = uuid.uuid4()
    reg_id = uuid.uuid4()

    coord_a = _human_member(
        program_id=prog_a,
        institution_id=inst_id,
        role=ProgramMembershipRole.PROGRAM_COORDINATOR,
    )
    admin = _human_admin()
    audit_events: list[SecurityAuditLog] = []

    class _FakeVersionRepo:
        def get_by_id(self, _s: Any, vid: uuid.UUID) -> RegulationVersion | None:
            if vid == ver_id:
                return RegulationVersion(
                    id=ver_id,
                    regulation_id=reg_id,
                    version_label="v1",
                    valid_from=now.date(),
                    is_current=True,
                )
            return None

    def _make_service(
        scope: ApplicabilityScope | str,
        links: list[ProgramRegulationApplicability],
        *,
        actor_principal: HumanPrincipal = coord_a,
        missing_programs: set[uuid.UUID] | None = None,
    ) -> UploadOrchestrationService:
        storage = LocalDocumentStorage(
            data_dir=tmp_path / "data",
            document_storage_dir=tmp_path / "data" / "documents",
            temp_storage_dir=tmp_path / "data" / "temp",
        )
        storage.ensure_storage_roots()

        all_programs = {
            prog_a: StudyProgram(
                id=prog_a,
                institution_id=inst_id,
                program_code="A",
                title="Program A",
                degree_type="master",
                default_language="en",
                is_active=True,
            ),
            prog_b: StudyProgram(
                id=prog_b,
                institution_id=inst_id,
                program_code="B",
                title="Program B",
                degree_type="master",
                default_language="en",
                is_active=True,
            ),
            prog_foreign: StudyProgram(
                id=prog_foreign,
                institution_id=other_inst_id,
                program_code="F",
                title="Foreign Program",
                degree_type="master",
                default_language="en",
                is_active=True,
            ),
        }

        class _FakeRegRepo:
            def get_by_id(self, _s: Any, rid: uuid.UUID) -> Any:
                if rid == reg_id:
                    if isinstance(scope, ApplicabilityScope):
                        return Regulation(
                            id=reg_id,
                            institution_id=inst_id,
                            title="Test Reg",
                            applicability_scope=scope.value,
                        )
                    return SimpleNamespace(
                        id=reg_id,
                        institution_id=inst_id,
                        title="Test Reg",
                        applicability_scope=scope,
                    )
                return None

        class _FakeAppRepo:
            def lock_regulation(self, _s: Any, rid: uuid.UUID) -> Regulation | None:
                return _FakeRegRepo().get_by_id(_s, rid)

            def list_links_for_regulation(
                self, _s: Any, rid: uuid.UUID
            ) -> list[ProgramRegulationApplicability]:
                return list(links)

        class _FakeProgRepo:
            def list_by_ids(self, _s: Any, ids: list[uuid.UUID], **_kw: Any) -> list[StudyProgram]:
                skip = missing_programs or set()
                return [all_programs[pid] for pid in ids if pid in all_programs and pid not in skip]

        class _FakeUserRepo:
            def get_by_id(self, _s: Any, uid: uuid.UUID, **_kw: Any) -> User | None:
                if uid != actor_principal.user_id:
                    return None
                return User(
                    id=actor_principal.user_id,
                    issuer=actor_principal.issuer,
                    external_subject=actor_principal.external_subject,
                    global_role=(
                        actor_principal.global_role.value
                        if actor_principal.global_role is not None
                        else None
                    ),
                    is_active=actor_principal.is_active,
                )

        class _FakeMembershipRepo:
            def get_active_for_user(
                self, _s: Any, *, user_id: uuid.UUID, **_kw: Any
            ) -> list[tuple[UserProgramMembership, uuid.UUID]]:
                if user_id != actor_principal.user_id:
                    return []
                rows: list[tuple[UserProgramMembership, uuid.UUID]] = []
                for g in actor_principal.memberships:
                    rows.append(
                        (
                            UserProgramMembership(
                                user_id=user_id,
                                study_program_id=g.study_program_id,
                                role=g.role.value,
                                status=g.status.value,
                                granted_at=g.granted_at,
                                expires_at=g.expires_at,
                            ),
                            g.institution_id,
                        )
                    )
                return rows

        class _FakeAuditRepo:
            def append(self, _s: Any, entry: SecurityAuditLog) -> SecurityAuditLog:
                audit_events.append(entry)
                return entry

        return UploadOrchestrationService(
            storage=storage,
            session_factory=lambda: _DummySession(),  # type: ignore[arg-type,return-value]
            version_repo=_FakeVersionRepo(),  # type: ignore[arg-type]
            regulation_repo=_FakeRegRepo(),  # type: ignore[arg-type]
            applicability_repo=_FakeAppRepo(),  # type: ignore[arg-type]
            program_repo=_FakeProgRepo(),  # type: ignore[arg-type]
            user_repo=_FakeUserRepo(),  # type: ignore[arg-type]
            membership_repo=_FakeMembershipRepo(),  # type: ignore[arg-type]
            security_audit_service=SecurityAuditService(audit_repo=_FakeAuditRepo()),  # type: ignore[arg-type]
        )

    def _link(
        pid: uuid.UUID,
        scope: ApplicabilityScope | str,
        *,
        link_inst_id: uuid.UUID = inst_id,
    ) -> Any:
        return SimpleNamespace(
            regulation_id=reg_id,
            study_program_id=pid,
            institution_id=link_inst_id,
            regulation_applicability_scope=(
                scope.value if isinstance(scope, ApplicabilityScope) else scope
            ),
            is_primary=False,
        )

    # 1. Shared regulation across A and B rejects coordinator who only holds A.
    shared_svc = _make_service(
        ApplicabilityScope.SHARED,
        [_link(prog_a, ApplicabilityScope.SHARED), _link(prog_b, ApplicabilityScope.SHARED)],
    )
    with pytest.raises(CoordinatorAuthorizationError):
        shared_svc.upload_and_register(
            regulation_version_id=ver_id,
            language="de",
            document_type="original",
            original_filename="spo.pdf",
            chunks=[b"%PDF-1.4\n%%EOF\n"],
            actor=coord_a,
        )

    # 2. Institution-wide regulation rejects coordinator A cleanly.
    inst_svc = _make_service(ApplicabilityScope.INSTITUTION_WIDE, [])
    with pytest.raises(InstitutionWideForbiddenError):
        inst_svc.upload_and_register(
            regulation_version_id=ver_id,
            language="de",
            document_type="original",
            original_filename="rahmen.pdf",
            chunks=[b"%PDF-1.4\n%%EOF\n"],
            actor=coord_a,
        )

    # 3. Structural applicability failures fail closed for BOTH Coordinator and Platform Admin!
    invalid_cases: list[
        tuple[ApplicabilityScope | str, list[ProgramRegulationApplicability], set[uuid.UUID]]
    ] = [
        (ApplicabilityScope.PROGRAM_SPECIFIC, [], set()),
        (
            ApplicabilityScope.PROGRAM_SPECIFIC,
            [
                _link(prog_a, ApplicabilityScope.PROGRAM_SPECIFIC),
                _link(prog_b, ApplicabilityScope.PROGRAM_SPECIFIC),
            ],
            set(),
        ),
        (
            ApplicabilityScope.SHARED,
            [_link(prog_a, ApplicabilityScope.SHARED)],
            set(),
        ),
        (
            ApplicabilityScope.SHARED,
            [_link(prog_a, ApplicabilityScope.SHARED), _link(prog_a, ApplicabilityScope.SHARED)],
            set(),
        ),
        (
            ApplicabilityScope.INSTITUTION_WIDE,
            [_link(prog_a, ApplicabilityScope.INSTITUTION_WIDE)],
            set(),
        ),
        (
            ApplicabilityScope.PROGRAM_SPECIFIC,
            [_link(prog_foreign, ApplicabilityScope.PROGRAM_SPECIFIC)],
            set(),
        ),
        (
            ApplicabilityScope.PROGRAM_SPECIFIC,
            [_link(prog_foreign, ApplicabilityScope.PROGRAM_SPECIFIC, link_inst_id=other_inst_id)],
            set(),
        ),
        (
            ApplicabilityScope.PROGRAM_SPECIFIC,
            [_link(prog_a, ApplicabilityScope.PROGRAM_SPECIFIC)],
            {prog_a},
        ),
        ("bogus_scope", [], set()),
    ]
    for scope_val, link_list, missing_set in invalid_cases:
        for caller in (coord_a, admin):
            svc_bad = _make_service(
                scope_val,
                link_list,
                actor_principal=caller,
                missing_programs=missing_set,
            )
            with pytest.raises(RegistrationIntegrityError):
                svc_bad.upload_and_register(
                    regulation_version_id=ver_id,
                    language="de",
                    document_type="original",
                    original_filename="spo.pdf",
                    chunks=[b"%PDF-1.4\n%%EOF\n"],
                    actor=caller,
                )


def test_audit_privilege_migration_resolves_custom_runtime_role_safely(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Offline Alembic SQL for 1055a820011e quotes and targets the configured DATABASE_USER."""
    from pathlib import Path as _Path

    from alembic import command as alembic_command
    from alembic.config import Config

    from studyreg.config import get_settings

    project_root = _Path(__file__).resolve().parents[2]
    try:
        for role_name in ("studyreg_app", "custom_runtime_role"):
            monkeypatch.setenv("DATABASE_USER", role_name)
            get_settings.cache_clear()
            capsys.readouterr()

            cfg = Config(str(project_root / "alembic.ini"))
            alembic_command.upgrade(cfg, "8a7fd822fa89:1055a820011e", sql=True)
            alembic_command.downgrade(cfg, "1055a820011e:8a7fd822fa89", sql=True)

            rendered_sql = capsys.readouterr().out
            expected_table = '"studyreg"."security_audit_logs"'
            expected_role = f'"{role_name}"'
            assert (
                f"REVOKE ALL PRIVILEGES ON TABLE {expected_table} FROM {expected_role}"
                in rendered_sql
            )
            assert (
                f"GRANT SELECT, INSERT ON TABLE {expected_table} TO {expected_role}" in rendered_sql
            )
            assert (
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {expected_table} TO {expected_role}"
                in rendered_sql
            )
    finally:
        get_settings.cache_clear()


def test_program_catalog_filters_regulations_by_visibility(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Program catalog returns only retrievable regulations allowed by the caller's role."""
    program_id = uuid.uuid4()
    institution_id = uuid.uuid4()
    student = _human_member(program_id=program_id, institution_id=institution_id)
    now = datetime.now(UTC)

    def _regulation(regulation_id: uuid.UUID, visibility: str):
        return SimpleNamespace(
            id=regulation_id,
            title=f"{visibility} regulation",
            regulation_code=None,
            description=None,
            applicability_scope="program_specific",
            visibility=visibility,
            created_at=now,
            updated_at=now,
        )

    public_reg = _regulation(uuid.uuid4(), "public")
    member_reg = _regulation(uuid.uuid4(), "program_members")
    staff_reg = _regulation(uuid.uuid4(), "staff_only")

    class _CatalogService:
        def list_online_retrievable_regulations(self, _session: Any, **kwargs: Any):
            assert set(kwargs["visibility_levels"]) == {"public", "program_members"}
            return [
                regulation
                for regulation in (public_reg, member_reg, staff_reg)
                if regulation.visibility in kwargs["visibility_levels"]
            ]

    app = _build_api_app(monkeypatch, tmp_path, principal=student)
    app.dependency_overrides[get_db_session] = lambda: _DummySession()
    app.dependency_overrides[get_program_admin_service] = lambda: _CatalogService()

    with TestClient(app) as client:
        response = client.get(f"/api/v1/programs/{program_id}/regulations")

    assert response.status_code == 200
    payload = response.json()
    assert payload["study_program_id"] == str(program_id)
    assert payload["total"] == 2
    assert {item["id"] for item in payload["items"]} == {
        str(public_reg.id),
        str(member_reg.id),
    }
    assert "staff regulation" not in response.text


def test_program_document_status_checks_scope_and_returns_only_safe_fields(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Document status is program/visibility scoped and excludes storage/worker internals."""
    program_id = uuid.uuid4()
    institution_id = uuid.uuid4()
    regulation_id = uuid.uuid4()
    version_id = uuid.uuid4()
    document_id = uuid.uuid4()
    job_id = uuid.uuid4()
    now = datetime.now(UTC)
    student = _human_member(program_id=program_id, institution_id=institution_id)

    institution = Institution(
        id=institution_id,
        name="Catalog Test University",
        is_active=True,
        corpus_fingerprint="1" * 64,
        created_at=now,
        updated_at=now,
    )
    program = StudyProgram(
        id=program_id,
        institution_id=institution_id,
        program_code="CATALOG-1",
        title="Catalog Test Program",
        degree_type="master",
        default_language="en",
        is_active=True,
        corpus_fingerprint="2" * 64,
        created_at=now,
        updated_at=now,
    )
    regulation = Regulation(
        id=regulation_id,
        institution_id=institution_id,
        title="Examination Regulations",
        applicability_scope="program_specific",
        visibility="program_members",
        created_at=now,
        updated_at=now,
    )
    version = RegulationVersion(
        id=version_id,
        regulation_id=regulation_id,
        version_label="2026",
        valid_from=now.date(),
        is_current=True,
        created_at=now,
        updated_at=now,
    )
    document = SourceDocument(
        id=document_id,
        regulation_version_id=version_id,
        language="en",
        document_type="original",
        original_filename="regulations.pdf",
        storage_key="documents/catalog-test/regulations.pdf",
        sha256_checksum="a" * 64,
        processing_status="processing",
        created_at=now,
        updated_at=now,
    )
    link = ProgramRegulationApplicability(
        id=uuid.uuid4(),
        study_program_id=program_id,
        regulation_id=regulation_id,
        institution_id=institution_id,
        regulation_applicability_scope="program_specific",
        effective_from=now.date(),
        created_at=now,
        updated_at=now,
    )
    job = IngestionJob(
        id=job_id,
        source_document_id=document_id,
        job_type="initial_ingestion",
        status="processing",
        attempt_number=2,
        worker_id="internal-worker-id",
        created_at=now,
        updated_at=now,
    )

    class _StatusSession:
        def __init__(self, *, visible: str = "program_members") -> None:
            regulation.visibility = visible
            self.records = {
                (StudyProgram, program_id): program,
                (Institution, institution_id): institution,
                (SourceDocument, document_id): document,
                (RegulationVersion, version_id): version,
                (Regulation, regulation_id): regulation,
            }
            self.scalar_results = [link, job]

        def get(self, model: type, record_id: uuid.UUID):
            return self.records.get((model, record_id))

        def scalar(self, _statement: Any):
            return self.scalar_results.pop(0)

    app = _build_api_app(monkeypatch, tmp_path, principal=student)
    visible_session = _StatusSession()
    app.dependency_overrides[get_db_session] = lambda: visible_session

    with TestClient(app) as client:
        response = client.get(f"/api/v1/programs/{program_id}/documents/{document_id}/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["processing_status"] == "processing"
    assert payload["latest_job"]["status"] == "processing"
    assert payload["latest_job"]["attempt_number"] == 2
    assert "worker_id" not in response.text
    assert "storage_key" not in response.text
    assert "sanitized_error_message" not in response.text

    unrelated_session = _StatusSession()
    unrelated_session.scalar_results[0] = None
    unrelated_app = _build_api_app(monkeypatch, tmp_path, principal=student)
    unrelated_app.dependency_overrides[get_db_session] = lambda: unrelated_session
    with TestClient(unrelated_app) as client:
        unrelated = client.get(f"/api/v1/programs/{program_id}/documents/{document_id}/status")
    assert unrelated.status_code == 404

    hidden_app = _build_api_app(monkeypatch, tmp_path, principal=student)
    hidden_app.dependency_overrides[get_db_session] = lambda: _StatusSession(visible="staff_only")
    with TestClient(hidden_app) as client:
        denied = client.get(f"/api/v1/programs/{program_id}/documents/{document_id}/status")
    assert denied.status_code == 403
