"""Unit and route tests for Stage 1D-D audit trail, membership admin, and protected APIs."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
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
    Institution,
    MembershipStatus,
    ProgramMembershipRole,
    ProgramRegulationApplicability,
    Regulation,
    RegulationVersion,
    SecurityAuditLog,
    StudyProgram,
    User,
    UserProgramMembership,
)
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


def test_upload_orchestration_enforces_scope_rbac_unit(tmp_path: Path) -> None:
    """UploadOrchestrationService enforces program_specific, shared, and inst-wide scopes."""
    now = datetime.now(UTC)
    inst_id = uuid.uuid4()
    prog_a = uuid.uuid4()
    prog_b = uuid.uuid4()
    ver_id = uuid.uuid4()
    reg_id = uuid.uuid4()

    coord_a = _human_member(
        program_id=prog_a,
        institution_id=inst_id,
        role=ProgramMembershipRole.PROGRAM_COORDINATOR,
    )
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
        scope: ApplicabilityScope, linked: list[uuid.UUID]
    ) -> UploadOrchestrationService:
        storage = LocalDocumentStorage(
            data_dir=tmp_path / "data",
            document_storage_dir=tmp_path / "data" / "documents",
            temp_storage_dir=tmp_path / "data" / "temp",
        )
        storage.ensure_storage_roots()

        class _FakeRegRepo:
            def get_by_id(self, _s: Any, rid: uuid.UUID) -> Regulation | None:
                if rid == reg_id:
                    return Regulation(
                        id=reg_id,
                        institution_id=inst_id,
                        title="Test Reg",
                        applicability_scope=scope.value,
                    )
                return None

        class _FakeAppRepo:
            def list_links_for_regulation(
                self, _s: Any, rid: uuid.UUID
            ) -> list[ProgramRegulationApplicability]:
                return [
                    ProgramRegulationApplicability(
                        regulation_id=rid,
                        study_program_id=pid,
                        institution_id=inst_id,
                        regulation_applicability_scope=scope.value,
                        is_primary=False,
                    )
                    for pid in linked
                ]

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
            security_audit_service=SecurityAuditService(audit_repo=_FakeAuditRepo()),  # type: ignore[arg-type]
        )

    # 1. Shared regulation across A and B rejects coordinator who only holds A.
    shared_svc = _make_service(ApplicabilityScope.SHARED, [prog_a, prog_b])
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

    assert len(audit_events) == 2
    assert all(ev.action == "document.uploaded" and ev.outcome == "denied" for ev in audit_events)
