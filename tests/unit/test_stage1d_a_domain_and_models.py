"""Unit tests for Phase 1D-A pure-Python domain rules and ORM model metadata."""

from __future__ import annotations

import hashlib
import sys
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from studyreg.db.base import Base
from studyreg.domain import (
    EMPTY_CORPUS_FINGERPRINT,
    ApplicabilityCardinalityError,
    ApplicabilityScope,
    DomainValidationError,
    InstitutionMismatchError,
    InvalidApplicabilityScopeError,
    InvalidCorpusFingerprintError,
    InvalidRegulationVisibilityError,
    RegulationVisibility,
    assert_can_attach_program_link,
    compute_effective_corpus_fingerprint,
    parse_applicability_scope,
    parse_regulation_visibility,
    validate_corpus_fingerprint,
    validate_regulation_applicability,
)
from studyreg.models import (
    AuditActorType,
    AuditOutcome,
    GlobalRole,
    Institution,
    MembershipStatus,
    ProgramMembershipRole,
    ProgramRegulationApplicability,
    QueryLog,
    SecurityAuditLog,
    StudyProgram,
    User,
    UserProgramMembership,
)

pytestmark = pytest.mark.unit


def test_domain_package_remains_framework_independent() -> None:
    """Domain modules must not pull in SQLAlchemy, FastAPI, Redis, or provider adapters."""
    domain_files = [
        "studyreg.domain",
        "studyreg.domain.applicability",
        "studyreg.domain.exceptions",
        "studyreg.domain.fingerprints",
    ]
    for mod_name in domain_files:
        assert mod_name in sys.modules
    # Inspect module source imports directly to confirm zero infrastructure coupling.
    import inspect

    import studyreg.domain.applicability as app_mod
    import studyreg.domain.exceptions as exc_mod
    import studyreg.domain.fingerprints as fp_mod

    for mod in (app_mod, exc_mod, fp_mod):
        src = inspect.getsource(mod)
        for forbidden in (
            "sqlalchemy",
            "fastapi",
            "redis",
            "studyreg.models",
            "studyreg.providers",
        ):
            assert forbidden not in src


def test_scope_and_visibility_parsing_validation() -> None:
    assert parse_applicability_scope("program_specific") is ApplicabilityScope.PROGRAM_SPECIFIC
    assert parse_applicability_scope("shared") is ApplicabilityScope.SHARED
    assert parse_applicability_scope("institution_wide") is ApplicabilityScope.INSTITUTION_WIDE

    for bad_scope in ("", "   ", "program", "PROGRAM_SPECIFIC", " program_specific", None, 123):
        with pytest.raises(InvalidApplicabilityScopeError) as exc_info:
            parse_applicability_scope(bad_scope)
        assert exc_info.value.error_code == "INVALID_APPLICABILITY_SCOPE"
        assert "scope" in exc_info.value.context

    assert parse_regulation_visibility("public") is RegulationVisibility.PUBLIC
    assert parse_regulation_visibility("program_members") is RegulationVisibility.PROGRAM_MEMBERS
    assert parse_regulation_visibility("staff_only") is RegulationVisibility.STAFF_ONLY
    assert parse_regulation_visibility("admin_only") is RegulationVisibility.ADMIN_ONLY

    for bad_vis in ("", "guest", "PUBLIC", None):
        with pytest.raises(InvalidRegulationVisibilityError) as vis_exc:
            parse_regulation_visibility(bad_vis)
        assert vis_exc.value.error_code == "INVALID_REGULATION_VISIBILITY"


def test_program_specific_applicability_draft_vs_published_and_limits() -> None:
    reg_id = uuid.uuid4()
    inst_id = uuid.uuid4()
    p1, p2 = uuid.uuid4(), uuid.uuid4()

    # Draft with 0 links is allowed; 1 link is allowed; 2 links is ALWAYS rejected.
    draft_zero = validate_regulation_applicability(
        scope=ApplicabilityScope.PROGRAM_SPECIFIC,
        linked_program_ids=(),
        is_published_or_active=False,
        regulation_id=reg_id,
    )
    assert draft_zero.linked_program_ids == ()
    assert draft_zero.applies_institution_wide is False

    draft_one = validate_regulation_applicability(
        scope="program_specific",
        linked_program_ids=[p1],
        is_published_or_active=False,
        regulation_id=reg_id,
        regulation_institution_id=inst_id,
        linked_program_institution_ids=[inst_id],
    )
    assert draft_one.linked_program_ids == (p1,)

    with pytest.raises(ApplicabilityCardinalityError) as draft_two_exc:
        validate_regulation_applicability(
            scope="program_specific",
            linked_program_ids=[p1, p2],
            is_published_or_active=False,
            regulation_id=reg_id,
        )
    assert draft_two_exc.value.error_code == "INVALID_APPLICABILITY_CARDINALITY"
    assert draft_two_exc.value.max_allowed == 1
    assert draft_two_exc.value.link_count == 2
    assert draft_two_exc.value.regulation_id == reg_id

    # Published / activated: 0 links rejected, 1 link accepted, 2 links rejected.
    with pytest.raises(ApplicabilityCardinalityError) as pub_zero_exc:
        validate_regulation_applicability(
            scope="program_specific",
            linked_program_ids=(),
            is_published_or_active=True,
            regulation_id=reg_id,
        )
    assert pub_zero_exc.value.min_required == 1
    assert pub_zero_exc.value.max_allowed == 1
    assert pub_zero_exc.value.is_published_or_active is True

    pub_one = validate_regulation_applicability(
        scope="program_specific",
        linked_program_ids=[p1],
        is_published_or_active=True,
    )
    assert pub_one.linked_program_ids == (p1,)

    with pytest.raises(ApplicabilityCardinalityError):
        validate_regulation_applicability(
            scope="program_specific",
            linked_program_ids=[p1, p2],
            is_published_or_active=True,
        )


def test_shared_applicability_draft_vs_published_and_multiple_links() -> None:
    reg_id = uuid.uuid4()
    p1, p2, p3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    # Draft permits 0, 1, 2, 3 links.
    for links in ([], [p1], [p1, p2], [p1, p2, p3]):
        ev = validate_regulation_applicability(
            scope=ApplicabilityScope.SHARED,
            linked_program_ids=links,
            is_published_or_active=False,
        )
        assert ev.linked_program_ids == tuple(links)

    # Published requires >= 2 links: 0 and 1 are rejected.
    for bad_links in ([], [p1]):
        with pytest.raises(ApplicabilityCardinalityError) as exc_info:
            validate_regulation_applicability(
                scope="shared",
                linked_program_ids=bad_links,
                is_published_or_active=True,
                regulation_id=reg_id,
            )
        assert exc_info.value.min_required == 2
        assert exc_info.value.max_allowed is None
        assert exc_info.value.link_count == len(bad_links)

    for good_links in ([p1, p2], [p1, p2, p3]):
        ev = validate_regulation_applicability(
            scope="shared",
            linked_program_ids=good_links,
            is_published_or_active=True,
        )
        assert ev.linked_program_ids == tuple(good_links)
        assert ev.applies_institution_wide is False


def test_institution_wide_applicability_and_cross_institution_checks() -> None:
    reg_id = uuid.uuid4()
    inst_a, inst_b = uuid.uuid4(), uuid.uuid4()
    p1 = uuid.uuid4()

    # Zero links succeeds in both draft and published.
    for is_pub in (False, True):
        ev = validate_regulation_applicability(
            scope="institution_wide",
            linked_program_ids=(),
            is_published_or_active=is_pub,
        )
        assert ev.applies_institution_wide is True
        assert ev.linked_program_ids == ()

    # Nonzero links ALWAYS rejected (draft and published).
    for is_pub in (False, True):
        with pytest.raises(ApplicabilityCardinalityError) as exc_info:
            validate_regulation_applicability(
                scope="institution_wide",
                linked_program_ids=[p1],
                is_published_or_active=is_pub,
                regulation_id=reg_id,
            )
        assert exc_info.value.max_allowed == 0
        assert exc_info.value.link_count == 1

    # Duplicate program link rejected.
    with pytest.raises(DomainValidationError) as dup_exc:
        validate_regulation_applicability(
            scope="shared",
            linked_program_ids=[p1, p1],
            is_published_or_active=True,
        )
    assert dup_exc.value.error_code == "DUPLICATE_PROGRAM_LINK"

    # Cross-institution mismatch rejected with structured context.
    with pytest.raises(InstitutionMismatchError) as inst_exc:
        validate_regulation_applicability(
            scope="program_specific",
            linked_program_ids=[p1],
            regulation_id=reg_id,
            regulation_institution_id=inst_a,
            linked_program_institution_ids=[inst_b],
        )
    assert inst_exc.value.error_code == "INSTITUTION_MISMATCH"
    assert inst_exc.value.expected_institution_id == inst_a
    assert inst_exc.value.actual_institution_id == inst_b
    assert inst_exc.value.study_program_id == p1

    # Attach guard rejects second program on program_specific and cross-institution link.
    with pytest.raises(ApplicabilityCardinalityError):
        assert_can_attach_program_link(
            scope="program_specific",
            existing_linked_program_ids=[p1],
            candidate_program_id=uuid.uuid4(),
        )
    with pytest.raises(InstitutionMismatchError):
        assert_can_attach_program_link(
            scope="shared",
            existing_linked_program_ids=[],
            candidate_program_id=p1,
            regulation_institution_id=inst_a,
            candidate_program_institution_id=inst_b,
        )


def test_canonical_effective_corpus_fingerprint_determinism_and_validation() -> None:
    expected_empty = hashlib.sha256(b"").hexdigest()
    assert EMPTY_CORPUS_FINGERPRINT == expected_empty
    assert (
        EMPTY_CORPUS_FINGERPRINT
        == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )

    prog_fp = "a" * 64
    inst_fp = "b" * 64
    expected_canonical = hashlib.sha256(
        f"program:{prog_fp}|institution:{inst_fp}".encode()
    ).hexdigest()

    actual = compute_effective_corpus_fingerprint(
        program_fingerprint=prog_fp,
        institution_fingerprint=inst_fp,
    )
    assert actual == expected_canonical
    assert (
        compute_effective_corpus_fingerprint(
            program_fingerprint=prog_fp,
            institution_fingerprint=inst_fp,
        )
        == actual
    )

    # Order / field swap produces a distinct fingerprint.
    swapped = compute_effective_corpus_fingerprint(
        program_fingerprint=inst_fp,
        institution_fingerprint=prog_fp,
    )
    assert swapped != actual

    for bad_fp in ("A" * 64, "a" * 63, "g" * 64, f" {'a' * 64}", None):
        with pytest.raises(InvalidCorpusFingerprintError):
            validate_corpus_fingerprint(bad_fp, label="program_fingerprint")
        with pytest.raises(InvalidCorpusFingerprintError):
            compute_effective_corpus_fingerprint(
                program_fingerprint=bad_fp,  # type: ignore[arg-type]
                institution_fingerprint=inst_fp,
            )


def test_phase1d_a_orm_schemas_constraints_and_validators() -> None:
    """Verify columns, exclusions (no institution_code/email/reg fingerprint), and checks."""
    inst_table = Base.metadata.tables["studyreg.institutions"]
    assert "institution_code" not in inst_table.c
    assert {"id", "name", "is_active", "corpus_fingerprint", "created_at", "updated_at"}.issubset(
        inst_table.c.keys()
    )

    reg_table = Base.metadata.tables["studyreg.regulations"]
    assert "institution" not in reg_table.c
    assert "corpus_fingerprint" not in reg_table.c
    assert {"institution_id", "applicability_scope", "visibility"}.issubset(reg_table.c.keys())

    prog_table = Base.metadata.tables["studyreg.study_programs"]
    assert {c.name for c in prog_table.constraints if hasattr(c, "columns")} >= {
        "uq_study_programs_institution_code",
        "uq_study_programs_id_institution",
    }

    pra_table = Base.metadata.tables["studyreg.program_regulation_applicability"]
    assert "uq_pra_single_program_specific" in {idx.name for idx in pra_table.indexes}

    user_table = Base.metadata.tables["studyreg.users"]
    assert "email" not in user_table.c
    assert "display_name" not in user_table.c

    # ORM-level defaults and validation spot checks
    assert inst_table.c.corpus_fingerprint.default is not None
    assert inst_table.c.corpus_fingerprint.default.arg == EMPTY_CORPUS_FINGERPRINT
    assert inst_table.c.corpus_fingerprint.server_default is not None

    prog_table = Base.metadata.tables["studyreg.study_programs"]
    assert prog_table.c.corpus_fingerprint.default is not None
    assert prog_table.c.corpus_fingerprint.default.arg == EMPTY_CORPUS_FINGERPRINT
    assert prog_table.c.corpus_fingerprint.server_default is not None

    inst = Institution(name="Example Uni", corpus_fingerprint=EMPTY_CORPUS_FINGERPRINT)
    assert inst.corpus_fingerprint == EMPTY_CORPUS_FINGERPRINT
    with pytest.raises(ValueError):
        Institution(name="  ")
    with pytest.raises(InvalidCorpusFingerprintError):
        Institution(name="Example Uni", corpus_fingerprint="not-sha256")

    prog = StudyProgram(
        institution_id=uuid.uuid4(),
        program_code="P-100",
        title="Master of Analytics",
        degree_type="M.Sc.",
        corpus_fingerprint=EMPTY_CORPUS_FINGERPRINT,
    )
    assert prog.corpus_fingerprint == EMPTY_CORPUS_FINGERPRINT
    with pytest.raises(ValueError, match="default_language"):
        StudyProgram(
            institution_id=uuid.uuid4(),
            program_code="P-101",
            title="Test",
            degree_type="B.Sc.",
            default_language="fr",
        )

    with pytest.raises(ValueError):
        ProgramRegulationApplicability(
            study_program_id=uuid.uuid4(),
            regulation_id=uuid.uuid4(),
            institution_id=uuid.uuid4(),
            regulation_applicability_scope="institution_wide",
        )

    with pytest.raises(ValueError, match="global_role"):
        User(issuer="https://idp.example.org", external_subject="sub-1", global_role="student")

    admin_user = User(
        issuer="https://idp.example.org",
        external_subject="sub-admin",
        global_role=GlobalRole.PLATFORM_ADMIN.value,
    )
    assert admin_user.global_role == "platform_admin"

    now = datetime.now(UTC)
    with pytest.raises(ValueError, match="expires_at"):
        UserProgramMembership(
            user_id=uuid.uuid4(),
            study_program_id=uuid.uuid4(),
            role=ProgramMembershipRole.STUDENT.value,
            status=MembershipStatus.ACTIVE.value,
            granted_at=now,
            expires_at=now - timedelta(seconds=1),
        )

    audit = SecurityAuditLog(
        actor_type=AuditActorType.WORKER_SERVICE.value,
        actor_identifier="worker-1",
        action="ingestion_claimed",
        resource_type="ingestion_job",
        outcome=AuditOutcome.SUCCEEDED.value,
        audit_metadata={"job_id": "abc", "token": "secret-should-scrub"},
    )
    assert audit.audit_metadata["token"] == "***"

    ql = QueryLog(
        scrubbed_query_text="Unscoped historical query",
        detected_language="en",
        answer_language="en",
        total_latency_ms=15,
    )
    assert ql.study_program_id is None
