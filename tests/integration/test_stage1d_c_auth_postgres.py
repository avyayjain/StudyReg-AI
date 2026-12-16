"""Live PostgreSQL integration and multi-session concurrency tests for Phase 1D-C."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Annotated

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from studyreg.api import main as api_main
from studyreg.api.dependencies import get_current_human_principal
from studyreg.config import Settings
from studyreg.db.session import create_db_engine, create_session_factory
from studyreg.domain import RegulationVisibility
from studyreg.models import (
    GlobalRole,
    Institution,
    MembershipStatus,
    ProgramMembershipRole,
    StudyProgram,
    User,
    UserProgramMembership,
)
from studyreg.repositories import UserProgramMembershipRepository, UserRepository
from studyreg.security import (
    AuthorizationPolicy,
    HumanPrincipal,
    InactiveUserError,
    PlatformAdminRequiredError,
    VerifiedExternalIdentity,
    VisibilityDeniedError,
    issue_dev_token,
)
from studyreg.services import IdentityResolutionService

pytestmark = pytest.mark.integration


def _cleanup_auth_fixtures(
    session,
    *,
    issuer: str,
    institution_ids: list[uuid.UUID],
) -> None:
    user_ids = list(session.scalars(select(User.id).where(User.issuer == issuer)).all())
    if user_ids:
        session.execute(
            delete(UserProgramMembership).where(UserProgramMembership.user_id.in_(user_ids))
        )
        session.execute(delete(User).where(User.id.in_(user_ids)))
    if institution_ids:
        session.execute(
            delete(StudyProgram).where(StudyProgram.institution_id.in_(institution_ids))
        )
        session.execute(delete(Institution).where(Institution.id.in_(institution_ids)))


def test_identity_resolution_concurrent_first_login_and_rbac_postgres() -> None:
    """Verify atomic first-login creation under concurrency, inactive block, and RBAC."""
    engine = create_db_engine()
    factory = create_session_factory(engine)
    suffix = uuid.uuid4().hex[:8]
    issuer = f"https://idp-{suffix}.example.org"
    inst_id = uuid.uuid4()
    prog_active_id = uuid.uuid4()
    prog_expired_id = uuid.uuid4()
    subject_concurrent = f"first-login-{suffix}"

    try:
        # 1. Four concurrent separate PostgreSQL sessions resolve the exact same first-time identity
        barrier = threading.Barrier(4)
        service = IdentityResolutionService()
        now = datetime.now(UTC)
        ext_identity = VerifiedExternalIdentity(
            issuer=issuer,
            external_subject=subject_concurrent,
            expires_at=now + timedelta(minutes=15),
            scopes=frozenset({"platform_admin"}),
        )

        def _login_worker() -> tuple[uuid.UUID, bool, GlobalRole | None]:
            with factory() as sess:
                barrier.wait(timeout=10)
                principal, created = service.resolve_human_principal(
                    sess,
                    ext_identity,
                    now_utc=now,
                )
                sess.commit()
                return principal.user_id, created, principal.global_role

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(_login_worker) for _ in range(4)]
            results = [f.result(timeout=20) for f in futures]

        user_ids = {r[0] for r in results}
        created_flags = [r[1] for r in results]
        roles = {r[2] for r in results}
        assert len(user_ids) == 1
        assert created_flags.count(True) == 1
        assert created_flags.count(False) == 3
        assert roles == {None}

        resolved_user_id = next(iter(user_ids))

        # Verify database row has single user and no email/display_name columns exist
        with factory() as check:
            row_count = check.scalar(
                select(func.count(User.id)).where(
                    User.issuer == issuer,
                    User.external_subject == subject_concurrent,
                )
            )
            assert row_count == 1
            assert not hasattr(User, "email")
            assert not hasattr(User, "display_name")

            # Seed institution, two programs, and active/expired/suspended memberships
            inst = Institution(id=inst_id, name=f"AuthUni-{suffix}", is_active=True)
            p1 = StudyProgram(
                id=prog_active_id,
                institution_id=inst_id,
                program_code=f"MPMD-{suffix}",
                title="MPMD",
                degree_type="M.Sc.",
            )
            p2 = StudyProgram(
                id=prog_expired_id,
                institution_id=inst_id,
                program_code=f"MBS-{suffix}",
                title="MBS",
                degree_type="M.Sc.",
            )
            check.add_all([inst, p1, p2])
            check.flush()

            m_active = UserProgramMembership(
                id=uuid.uuid4(),
                user_id=resolved_user_id,
                study_program_id=prog_active_id,
                role=ProgramMembershipRole.FACULTY.value,
                status=MembershipStatus.ACTIVE.value,
                granted_at=now - timedelta(days=5),
                expires_at=now + timedelta(days=5),
            )
            m_expired = UserProgramMembership(
                id=uuid.uuid4(),
                user_id=resolved_user_id,
                study_program_id=prog_expired_id,
                role=ProgramMembershipRole.PROGRAM_COORDINATOR.value,
                status=MembershipStatus.ACTIVE.value,
                granted_at=now - timedelta(days=10),
                expires_at=now - timedelta(seconds=1),
            )
            check.add_all([m_active, m_expired])
            check.commit()

        # Re-resolve & verify active vs expired memberships + AuthorizationPolicy
        with factory() as sess2:
            principal, created_again = service.resolve_human_principal(
                sess2,
                ext_identity,
                now_utc=now,
            )
            assert created_again is False
            assert len(principal.memberships) == 1
            assert principal.memberships[0].study_program_id == prog_active_id

            policy = AuthorizationPolicy()
            policy.require_visibility_access(
                principal,
                study_program_id=prog_active_id,
                visibility=RegulationVisibility.STAFF_ONLY,
                at_time=now,
            )
            with pytest.raises(VisibilityDeniedError):
                policy.require_visibility_access(
                    principal,
                    study_program_id=prog_active_id,
                    visibility=RegulationVisibility.ADMIN_ONLY,
                    at_time=now,
                )
            with pytest.raises(PlatformAdminRequiredError):
                policy.require_platform_admin(principal)

            active_for_prog = UserProgramMembershipRepository().list_active_for_program(
                sess2,
                study_program_id=prog_active_id,
                now_utc=now,
            )
            assert len(active_for_prog) == 1

            # Deactivating user rejects subsequent authentication
            db_user = UserRepository().get_by_id_or_raise(sess2, resolved_user_id)
            db_user.is_active = False
            sess2.commit()

        with factory() as sess3:
            with pytest.raises(InactiveUserError):
                service.resolve_human_principal(sess3, ext_identity, now_utc=now)
    finally:
        with factory() as cleanup:
            _cleanup_auth_fixtures(cleanup, issuer=issuer, institution_ids=[inst_id])
            cleanup.commit()
        engine.dispose()


def test_fastapi_auth_dependency_end_to_end_with_postgres() -> None:
    """FastAPI dependency provisions user in Postgres cleanly without breaking upload auth."""
    suffix = uuid.uuid4().hex[:8]
    dev_secret = "integration-dev-auth-secret-123456"
    dev_issuer = f"https://dev-{suffix}.studyreg.local"
    base = Settings()
    cfg = Settings(
        _env_file=None,
        APP_NAME="StudyReg Integration Auth",
        APP_ENV="test",
        DEBUG=True,
        SECRET_KEY=base.SECRET_KEY.get_secret_value(),
        DATABASE_USER=base.DATABASE_USER,
        DATABASE_PASS=base.DATABASE_PASS.get_secret_value(),
        DATABASE_HOST=base.DATABASE_HOST,
        DATABASE_PORT=base.DATABASE_PORT,
        DATABASE_DB=base.DATABASE_DB,
        DATABASE_SCHEMA=base.DATABASE_SCHEMA,
        MIGRATION_USER=base.MIGRATION_USER,
        MIGRATION_PASS=base.MIGRATION_PASS.get_secret_value(),
        AUTH_PROVIDER="dev",
        DEV_AUTH_SECRET=dev_secret,
        DEV_AUTH_ISSUER=dev_issuer,
        DEV_AUTH_AUDIENCE="studyreg-api-dev",
    )

    app = api_main.create_app(cfg)

    @app.get("/_integration/me")
    def _me_probe(
        principal: Annotated[HumanPrincipal, Depends(get_current_human_principal)],
    ) -> dict[str, str]:
        return {
            "user_id": str(principal.user_id),
            "subject": principal.external_subject,
        }

    tok = issue_dev_token(
        signing_secret=dev_secret,
        issuer=dev_issuer,
        audience="studyreg-api-dev",
        subject=f"student-{suffix}",
    )

    engine = create_db_engine(cfg)
    factory = create_session_factory(engine)
    try:
        with TestClient(app) as client:
            assert client.get("/_integration/me").status_code == 401
            r1 = client.get("/_integration/me", headers={"Authorization": f"Bearer {tok}"})
            assert r1.status_code == 200
            uid1 = r1.json()["user_id"]

            r2 = client.get("/_integration/me", headers={"Authorization": f"Bearer {tok}"})
            assert r2.status_code == 200
            assert r2.json()["user_id"] == uid1

            # Upload route requires human JWT (401 unauth; valid JWT hits 422 form validation).
            assert client.post("/api/v1/admin/documents/upload").status_code == 401
            r_up = client.post(
                "/api/v1/admin/documents/upload",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_up.status_code == 422

        with factory() as verify_sess:
            persisted = UserRepository().get_by_issuer_and_subject(
                verify_sess,
                issuer=dev_issuer,
                external_subject=f"student-{suffix}",
            )
            assert persisted is not None
            assert str(persisted.id) == uid1
            assert persisted.global_role is None
    finally:
        with factory() as cleanup:
            _cleanup_auth_fixtures(cleanup, issuer=dev_issuer, institution_ids=[])
            cleanup.commit()
        engine.dispose()
