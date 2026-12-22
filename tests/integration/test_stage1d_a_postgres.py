"""Live PostgreSQL 15 integration tests for Phase 1D-A schema, constraints, and migration."""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from alembic import op
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from studyreg.config import get_settings
from studyreg.db.base import Base
from studyreg.db.session import create_db_engine
from studyreg.domain.fingerprints import EMPTY_CORPUS_FINGERPRINT
from studyreg.models import (
    ApplicabilityScope,
    AuditActorType,
    AuditOutcome,
    GlobalRole,
    Institution,
    MembershipStatus,
    ProgramMembershipRole,
    ProgramRegulationApplicability,
    QueryLanguage,
    QueryLog,
    Regulation,
    RegulationVersion,
    RegulationVisibility,
    RetrievalMode,
    SecurityAuditLog,
    StudyProgram,
    User,
    UserProgramMembership,
)

pytestmark = pytest.mark.integration

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_ENV_PATH = PROJECT_ROOT / "alembic" / "env.py"
MIGRATION_1DA_PATH = (
    PROJECT_ROOT / "alembic" / "versions" / "8a7fd822fa89_add_multi_program_and_identity_.py"
)


def _load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextmanager
def _isolated_1da_migration_ops() -> Iterator[tuple[Connection, ModuleType]]:
    """Bind revision 8a7fd822fa89 to an uncommitted PostgreSQL DDL transaction."""
    alembic_env = _load_module("alembic_env_1da_isolated", ALEMBIC_ENV_PATH)
    mig = _load_module("mig_8a7fd822fa89_isolated", MIGRATION_1DA_PATH)
    engine = alembic_env.build_migration_engine(get_settings())
    try:
        with engine.connect() as conn:
            tx = conn.begin()
            try:
                migration_ctx = MigrationContext.configure(
                    connection=conn,
                    opts={
                        "target_metadata": Base.metadata,
                        "version_table_schema": "studyreg",
                        "include_schemas": True,
                    },
                )
                with migration_ctx.begin_transaction():
                    with Operations.context(migration_ctx):
                        assert op.get_bind() is conn
                        yield conn, mig
            finally:
                tx.rollback()
    finally:
        engine.dispose()


def _seed_institution_and_programs(
    session: Session,
    *,
    suffix: str,
) -> tuple[Institution, StudyProgram, StudyProgram]:
    inst = Institution(id=uuid.uuid4(), name=f"Uni Alpha {suffix}")
    p1 = StudyProgram(
        id=uuid.uuid4(),
        institution_id=inst.id,
        program_code=f"PROG-1-{suffix}",
        title="Program One",
        degree_type="M.Sc.",
    )
    p2 = StudyProgram(
        id=uuid.uuid4(),
        institution_id=inst.id,
        program_code=f"PROG-2-{suffix}",
        title="Program Two",
        degree_type="B.Sc.",
    )
    session.add_all([inst, p1, p2])
    session.flush()
    return inst, p1, p2


def test_phase1d_a_applicability_and_cross_institution_constraints() -> None:
    """Verify live PostgreSQL enforcement of unique pairs, single-program index, and FKs."""
    engine = create_db_engine()
    try:
        with Session(engine) as session:
            suffix = uuid.uuid4().hex[:8]
            inst_a, prog_a1, prog_a2 = _seed_institution_and_programs(session, suffix=f"a-{suffix}")
            inst_b, prog_b1, _ = _seed_institution_and_programs(session, suffix=f"b-{suffix}")

            assert inst_a.corpus_fingerprint == EMPTY_CORPUS_FINGERPRINT
            assert prog_a1.corpus_fingerprint == EMPTY_CORPUS_FINGERPRINT

            # 1. Duplicate program_code inside same institution rejected; same code across insts ok.
            with pytest.raises(IntegrityError), session.begin_nested():
                session.add(
                    StudyProgram(
                        id=uuid.uuid4(),
                        institution_id=inst_a.id,
                        program_code=prog_a1.program_code,
                        title="Duplicate Code",
                        degree_type="B.Sc.",
                    )
                )
                session.flush()

            cross_inst_same_code = StudyProgram(
                id=uuid.uuid4(),
                institution_id=inst_b.id,
                program_code=prog_a1.program_code,
                title="Same Code Different Institution",
                degree_type="M.Sc.",
            )
            session.add(cross_inst_same_code)
            session.flush()

            # 2. Invalid scope & visibility rejected by PostgreSQL CHECK constraints.
            with pytest.raises(IntegrityError), session.begin_nested():
                session.execute(
                    text(
                        "INSERT INTO studyreg.regulations "
                        "(id, institution_id, title, applicability_scope, visibility) "
                        "VALUES (:id, :inst_id, 'Bad Scope', 'bogus_scope', 'public')"
                    ),
                    {"id": uuid.uuid4(), "inst_id": inst_a.id},
                )

            with pytest.raises(IntegrityError), session.begin_nested():
                session.execute(
                    text(
                        "INSERT INTO studyreg.regulations "
                        "(id, institution_id, title, applicability_scope, visibility) "
                        "VALUES (:id, :inst_id, 'Bad Vis', 'shared', 'world')"
                    ),
                    {"id": uuid.uuid4(), "inst_id": inst_a.id},
                )

            # 3. program_specific partial unique index blocks second link; unique pair blocks dup.
            reg_ps = Regulation(
                id=uuid.uuid4(),
                institution_id=inst_a.id,
                title="Program Specific PO",
                applicability_scope=ApplicabilityScope.PROGRAM_SPECIFIC.value,
                visibility=RegulationVisibility.PUBLIC.value,
            )
            reg_shared = Regulation(
                id=uuid.uuid4(),
                institution_id=inst_a.id,
                title="Shared Module Handbook",
                applicability_scope=ApplicabilityScope.SHARED.value,
                visibility=RegulationVisibility.PROGRAM_MEMBERS.value,
            )
            reg_iw = Regulation(
                id=uuid.uuid4(),
                institution_id=inst_a.id,
                title="Institution Wide APO",
                applicability_scope=ApplicabilityScope.INSTITUTION_WIDE.value,
                visibility=RegulationVisibility.PUBLIC.value,
            )
            session.add_all([reg_ps, reg_shared, reg_iw])
            session.flush()

            link_ps1 = ProgramRegulationApplicability(
                id=uuid.uuid4(),
                study_program_id=prog_a1.id,
                regulation_id=reg_ps.id,
                institution_id=inst_a.id,
                regulation_applicability_scope=ApplicabilityScope.PROGRAM_SPECIFIC.value,
                is_primary=True,
            )
            session.add(link_ps1)
            session.flush()

            # Second program for program_specific rejected by uq_pra_single_program_specific.
            with pytest.raises(IntegrityError), session.begin_nested():
                session.execute(
                    text(
                        "INSERT INTO studyreg.program_regulation_applicability "
                        "(id, study_program_id, regulation_id, institution_id, "
                        "regulation_applicability_scope) "
                        "VALUES (:id, :pid, :rid, :iid, 'program_specific')"
                    ),
                    {"id": uuid.uuid4(), "pid": prog_a2.id, "rid": reg_ps.id, "iid": inst_a.id},
                )

            # Duplicate (study_program_id, regulation_id) pair rejected for shared.
            session.add(
                ProgramRegulationApplicability(
                    id=uuid.uuid4(),
                    study_program_id=prog_a1.id,
                    regulation_id=reg_shared.id,
                    institution_id=inst_a.id,
                    regulation_applicability_scope=ApplicabilityScope.SHARED.value,
                )
            )
            session.add(
                ProgramRegulationApplicability(
                    id=uuid.uuid4(),
                    study_program_id=prog_a2.id,
                    regulation_id=reg_shared.id,
                    institution_id=inst_a.id,
                    regulation_applicability_scope=ApplicabilityScope.SHARED.value,
                )
            )
            session.flush()

            with pytest.raises(IntegrityError), session.begin_nested():
                session.execute(
                    text(
                        "INSERT INTO studyreg.program_regulation_applicability "
                        "(id, study_program_id, regulation_id, institution_id, "
                        "regulation_applicability_scope) "
                        "VALUES (:id, :pid, :rid, :iid, 'shared')"
                    ),
                    {"id": uuid.uuid4(), "pid": prog_a1.id, "rid": reg_shared.id, "iid": inst_a.id},
                )

            # 4. institution_wide regulation cannot receive explicit links (CHECK + composite FK).
            with pytest.raises(IntegrityError), session.begin_nested():
                session.execute(
                    text(
                        "INSERT INTO studyreg.program_regulation_applicability "
                        "(id, study_program_id, regulation_id, institution_id, "
                        "regulation_applicability_scope) "
                        "VALUES (:id, :pid, :rid, :iid, 'institution_wide')"
                    ),
                    {"id": uuid.uuid4(), "pid": prog_a1.id, "rid": reg_iw.id, "iid": inst_a.id},
                )

            with pytest.raises(IntegrityError), session.begin_nested():
                session.execute(
                    text(
                        "INSERT INTO studyreg.program_regulation_applicability "
                        "(id, study_program_id, regulation_id, institution_id, "
                        "regulation_applicability_scope) "
                        "VALUES (:id, :pid, :rid, :iid, 'shared')"
                    ),
                    {"id": uuid.uuid4(), "pid": prog_a1.id, "rid": reg_iw.id, "iid": inst_a.id},
                )

            # 5. Cross-institution link rejected by composite same-institution FK regardless of iid.
            for attempted_inst_id in (inst_a.id, inst_b.id):
                with pytest.raises(IntegrityError), session.begin_nested():
                    session.execute(
                        text(
                            "INSERT INTO studyreg.program_regulation_applicability "
                            "(id, study_program_id, regulation_id, institution_id, "
                            "regulation_applicability_scope) "
                            "VALUES (:id, :pid, :rid, :iid, 'shared')"
                        ),
                        {
                            "id": uuid.uuid4(),
                            "pid": prog_b1.id,
                            "rid": reg_shared.id,
                            "iid": attempted_inst_id,
                        },
                    )

            session.rollback()
    finally:
        engine.dispose()


def test_phase1d_a_users_memberships_audit_and_query_logs_postgres() -> None:
    """Verify PostgreSQL constraints on users, memberships, security_audit_logs, and query_logs."""
    engine = create_db_engine()
    try:
        with Session(engine) as session:
            suffix = uuid.uuid4().hex[:8]
            inst, prog1, _ = _seed_institution_and_programs(session, suffix=suffix)

            # Users: unique (issuer, external_subject) & global_role CHECK.
            user_admin = User(
                id=uuid.uuid4(),
                issuer="https://idp.example.org",
                external_subject=f"admin-{suffix}",
                global_role=GlobalRole.PLATFORM_ADMIN.value,
            )
            user_student = User(
                id=uuid.uuid4(),
                issuer="https://idp.example.org",
                external_subject=f"student-{suffix}",
                global_role=None,
            )
            session.add_all([user_admin, user_student])
            session.flush()

            with pytest.raises(IntegrityError), session.begin_nested():
                session.execute(
                    text(
                        "INSERT INTO studyreg.users (id, issuer, external_subject) "
                        "VALUES (:id, :iss, :sub)"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "iss": user_student.issuer,
                        "sub": user_student.external_subject,
                    },
                )

            with pytest.raises(IntegrityError), session.begin_nested():
                session.execute(
                    text(
                        "INSERT INTO studyreg.users (id, issuer, external_subject, global_role) "
                        "VALUES (:id, 'https://idp.example.org', :sub, 'student')"
                    ),
                    {"id": uuid.uuid4(), "sub": f"badrole-{suffix}"},
                )

            # Memberships: unique (user_id, study_program_id), role/status/expiry CHECKs.
            now = datetime.now(UTC)
            mem = UserProgramMembership(
                id=uuid.uuid4(),
                user_id=user_student.id,
                study_program_id=prog1.id,
                role=ProgramMembershipRole.STUDENT.value,
                status=MembershipStatus.ACTIVE.value,
                granted_by_user_id=user_admin.id,
                granted_at=now,
                expires_at=now + timedelta(days=180),
            )
            session.add(mem)
            session.flush()

            with pytest.raises(IntegrityError), session.begin_nested():
                session.execute(
                    text(
                        "INSERT INTO studyreg.user_program_memberships "
                        "(id, user_id, study_program_id, role, status, granted_at) "
                        "VALUES (:id, :uid, :pid, 'faculty', 'active', now())"
                    ),
                    {"id": uuid.uuid4(), "uid": user_student.id, "pid": prog1.id},
                )

            with pytest.raises(IntegrityError), session.begin_nested():
                session.execute(
                    text(
                        "INSERT INTO studyreg.user_program_memberships "
                        "(id, user_id, study_program_id, role, status, granted_at, expires_at) "
                        "VALUES (:id, :uid, :pid, 'student', 'active', :ga, :ea)"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "uid": user_admin.id,
                        "pid": prog1.id,
                        "ga": now,
                        "ea": now - timedelta(seconds=10),
                    },
                )

            # SecurityAuditLog: human vs non-human CHECK, actor_type/outcome/metadata CHECKs.
            session.add_all(
                [
                    SecurityAuditLog(
                        id=uuid.uuid4(),
                        actor_type=AuditActorType.HUMAN_USER.value,
                        actor_user_id=user_admin.id,
                        actor_identifier=None,
                        action="grant_membership",
                        resource_type="user_program_membership",
                        resource_id=mem.id,
                        institution_id=inst.id,
                        study_program_id=prog1.id,
                        outcome=AuditOutcome.SUCCEEDED.value,
                        request_id="req-123",
                        audit_metadata={"role": "student"},
                    ),
                    SecurityAuditLog(
                        id=uuid.uuid4(),
                        actor_type=AuditActorType.WORKER_SERVICE.value,
                        actor_user_id=None,
                        actor_identifier="worker-svc-01",
                        action="reconcile_storage",
                        resource_type="source_document",
                        outcome=AuditOutcome.SUCCEEDED.value,
                        audit_metadata={},
                    ),
                ]
            )
            session.flush()

            insert_audit_sql = (
                "INSERT INTO studyreg.security_audit_logs "
                "(id, actor_type, actor_user_id, actor_identifier, "
                "action, resource_type, outcome) "
            )
            bad_audit_sqls = [
                # human_user missing actor_user_id
                (
                    insert_audit_sql
                    + "VALUES (:id, 'human_user', NULL, 'x', 'a', 'r', 'succeeded')",
                    {"id": uuid.uuid4()},
                ),
                # human_user with non-null actor_identifier
                (
                    insert_audit_sql
                    + "VALUES (:id, 'human_user', :uid, 'x', 'a', 'r', 'succeeded')",
                    {"id": uuid.uuid4(), "uid": user_admin.id},
                ),
                # worker_service with non-null actor_user_id
                (
                    insert_audit_sql
                    + "VALUES (:id, 'worker_service', :uid, 'svc', 'a', 'r', 'succeeded')",
                    {"id": uuid.uuid4(), "uid": user_admin.id},
                ),
                # break_glass_token missing actor_identifier
                (
                    insert_audit_sql
                    + "VALUES (:id, 'break_glass_token', NULL, NULL, 'a', 'r', 'succeeded')",
                    {"id": uuid.uuid4()},
                ),
                # Invalid outcome
                (
                    insert_audit_sql
                    + "VALUES (:id, 'reconciler_job', NULL, 'rec-1', 'a', 'r', 'unknown')",
                    {"id": uuid.uuid4()},
                ),
                # Invalid actor_type
                (
                    insert_audit_sql
                    + "VALUES (:id, 'studyreg_app', NULL, 'db', 'a', 'r', 'succeeded')",
                    {"id": uuid.uuid4()},
                ),
            ]
            for stmt, params in bad_audit_sqls:
                with pytest.raises(IntegrityError), session.begin_nested():
                    session.execute(text(stmt), params)

            # QueryLog: preserves historical null study_program_id + links program + same-reg check.
            reg = Regulation(id=uuid.uuid4(), institution_id=inst.id, title="QL Test Reg")
            ver = RegulationVersion(
                id=uuid.uuid4(),
                regulation_id=reg.id,
                version_label="2026",
                valid_from=date(2026, 1, 1),
                is_current=True,
            )
            session.add_all([reg, ver])
            session.flush()

            q_hist = QueryLog(
                id=uuid.uuid4(),
                study_program_id=None,
                regulation_id=reg.id,
                regulation_version_id=ver.id,
                scrubbed_query_text="Legacy question",
                detected_language=QueryLanguage.EN.value,
                answer_language=QueryLanguage.EN.value,
                retrieval_mode=RetrievalMode.HYBRID.value,
                total_latency_ms=20,
            )
            q_prog = QueryLog(
                id=uuid.uuid4(),
                study_program_id=prog1.id,
                regulation_id=reg.id,
                regulation_version_id=ver.id,
                scrubbed_query_text="Program question",
                detected_language=QueryLanguage.DE.value,
                answer_language=QueryLanguage.DE.value,
                retrieval_mode=RetrievalMode.HYBRID.value,
                total_latency_ms=25,
            )
            session.add_all([q_hist, q_prog])
            session.flush()

            with pytest.raises(IntegrityError), session.begin_nested():
                session.add(
                    QueryLog(
                        id=uuid.uuid4(),
                        study_program_id=uuid.uuid4(),
                        scrubbed_query_text="Unknown program",
                        detected_language="en",
                        answer_language="en",
                        total_latency_ms=5,
                    )
                )
                session.flush()

            session.rollback()
    finally:
        engine.dispose()


def test_isolated_migration_8a7fd822fa89_backfill_and_downgrade_roundtrip() -> None:
    """Verify live PostgreSQL upgrade backfill & downgrade reconstruction inside rolled-back DDL."""
    with _isolated_1da_migration_ops() as (conn, mig):
        # 1. Downgrade from 8a7fd822fa89 back to f942459f5664 inside uncommitted tx.
        # Drop later Phase 2B dependent table inside the same rolled-back transaction if present.
        conn.execute(text("DROP TABLE IF EXISTS studyreg.regulation_cross_references"))
        mig.downgrade()
        cols_after_down = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'studyreg' AND table_name = 'regulations'"
                )
            ).fetchall()
        }
        assert "institution" in cols_after_down
        assert "institution_id" not in cols_after_down

        # 2. Seed two regulations with distinct casing/spacing names (must NOT be merged).
        reg1_id, reg2_id, reg3_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        name_a = f"Exact Uni {reg1_id.hex[:6]}"
        name_b = f"exact uni {reg1_id.hex[:6]}"
        conn.execute(
            text(
                "INSERT INTO studyreg.regulations (id, title, institution) VALUES "
                "(:r1, 'Reg One', :n1), "
                "(:r2, 'Reg Two', :n1), "
                "(:r3, 'Reg Three', :n2)"
            ),
            {"r1": reg1_id, "r2": reg2_id, "r3": reg3_id, "n1": name_a, "n2": name_b},
        )

        # 3. Re-run upgrade(): distinct names create distinct institutions & populate FKs cleanly.
        mig.upgrade()
        cols_after_up = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'studyreg' AND table_name = 'regulations'"
                )
            ).fetchall()
        }
        assert "institution_id" in cols_after_up
        assert "institution" not in cols_after_up

        inst_rows = conn.execute(
            text(
                "SELECT r.id, i.id, i.name, i.corpus_fingerprint "
                "FROM studyreg.regulations r "
                "JOIN studyreg.institutions i ON i.id = r.institution_id "
                "WHERE r.id IN (:r1, :r2, :r3)"
            ),
            {"r1": reg1_id, "r2": reg2_id, "r3": reg3_id},
        ).fetchall()
        by_reg: dict[Any, Any] = {row[0]: row for row in inst_rows}
        assert by_reg[reg1_id][1] == by_reg[reg2_id][1]  # same string -> same institution row
        assert by_reg[reg1_id][1] != by_reg[reg3_id][1]  # different casing -> preserved separate
        assert by_reg[reg1_id][2] == name_a
        assert by_reg[reg3_id][2] == name_b
        assert by_reg[reg1_id][3] == EMPTY_CORPUS_FINGERPRINT

        # 4. Run downgrade() again and verify legacy institution strings restore cleanly.
        mig.downgrade()
        restored = dict(
            conn.execute(
                text(
                    "SELECT id, institution FROM studyreg.regulations WHERE id IN (:r1, :r2, :r3)"
                ),
                {"r1": reg1_id, "r2": reg2_id, "r3": reg3_id},
            ).fetchall()
        )
        assert restored == {reg1_id: name_a, reg2_id: name_a, reg3_id: name_b}
