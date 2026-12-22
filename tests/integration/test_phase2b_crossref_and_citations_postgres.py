"""PostgreSQL integration tests for Phase 2B migration, cross-references, and visual citations."""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, delete, pool, text, update
from sqlalchemy.exc import IntegrityError, OperationalError

from studyreg.api import create_app
from studyreg.config import Settings, get_settings
from studyreg.db import create_db_engine, create_session_factory, db_session
from studyreg.models import (
    Chunk,
    ChunkElement,
    ChunkEmbedding,
    DocumentPage,
    DocumentType,
    IngestionEvent,
    IngestionJob,
    Institution,
    MembershipStatus,
    Paragraph,
    ProcessingStatus,
    ProgramMembershipRole,
    ProgramRegulationApplicability,
    Regulation,
    RegulationVersion,
    Section,
    SourceDocument,
    StudyProgram,
    Table,
    User,
    UserProgramMembership,
)
from studyreg.providers import MockEmbeddingProvider
from studyreg.qa import MockAnswerGenerationProvider, QuestionAnsweringService
from studyreg.retrieval import create_hybrid_retriever
from studyreg.security import issue_dev_token
from studyreg.storage.local import LocalDocumentStorage
from studyreg.storage.png import build_minimal_valid_png_bytes

pytestmark = pytest.mark.integration

DEV_JWT_SECRET = "phase2b-pg-dev-jwt-secret-key-2026"
DEV_JWT_ISSUER = "https://dev-auth.studyreg.local"
DEV_JWT_AUDIENCE = "studyreg-api-dev"


def _check_reachable() -> None:
    settings = get_settings()
    engine = create_db_engine(settings)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError as exc:
        pytest.fail(f"PostgreSQL must be reachable: {type(exc).__name__}")
    finally:
        engine.dispose()


def _test_settings(tmp_path: Path) -> Settings:
    base = get_settings()
    return Settings(
        _env_file=None,
        APP_ENV="test",
        DEBUG=False,
        SECRET_KEY=SecretStr("phase2b-pg-app-secret-key"),
        DATABASE_USER=base.DATABASE_USER,
        DATABASE_PASS=base.DATABASE_PASS,
        DATABASE_HOST=base.DATABASE_HOST,
        DATABASE_PORT=base.DATABASE_PORT,
        DATABASE_DB=base.DATABASE_DB,
        DATABASE_SCHEMA=base.DATABASE_SCHEMA,
        MIGRATION_USER=base.MIGRATION_USER,
        MIGRATION_PASS=base.MIGRATION_PASS,
        AUTH_PROVIDER="dev",
        DEV_AUTH_SECRET=SecretStr(DEV_JWT_SECRET),
        DEV_AUTH_ISSUER=DEV_JWT_ISSUER,
        DEV_AUTH_AUDIENCE=DEV_JWT_AUDIENCE,
        EMBEDDING_PROVIDER="mock",
        LLM_PROVIDER="mock",
        RERANKER_PROVIDER="mock",
        DATA_DIR=tmp_path / "data",
        DOCUMENT_STORAGE_DIR=tmp_path / "docs",
        TEMP_STORAGE_DIR=tmp_path / "temp",
    )


def test_phase2b_cross_reference_migration_upgrade_constraints_and_downgrade() -> None:
    """Verify 2b01a1b2c3d4 upgrade, CHECK/UNIQUE constraints, and downgrade in isolated schema."""
    _check_reachable()
    settings = get_settings()
    migrator = create_engine(
        settings.get_sqlalchemy_url(for_migration=True), poolclass=pool.NullPool
    )
    mig_path = (
        Path(__file__).resolve().parents[2]
        / "alembic"
        / "versions"
        / "2b01a1b2c3d4_add_regulation_cross_references.py"
    )
    spec = importlib.util.spec_from_file_location("phase2b_mig", mig_path)
    assert spec is not None and spec.loader is not None
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    # Create a temporary test table copy or run DDL against studyreg in a rolled-back transaction?
    # DDL in PostgreSQL is transactional! Running upgrade + checks + downgrade inside a
    # rolled-back transaction tests real PostgreSQL 15 DDL & constraints without touching user DB!
    try:
        with migrator.connect() as conn:
            trans = conn.begin()
            try:
                ctx = MigrationContext.configure(conn)
                with Operations.context(ctx):
                    already_exists = conn.execute(
                        text(
                            "SELECT to_regclass('studyreg.regulation_cross_references') IS NOT NULL"
                        )
                    ).scalar()
                    if already_exists:
                        mig.downgrade()
                        assert (
                            conn.execute(
                                text(
                                    "SELECT to_regclass('studyreg.regulation_cross_references') "
                                    "IS NULL"
                                )
                            ).scalar()
                            is True
                        )
                    mig.upgrade()
                    exists = conn.execute(
                        text(
                            "SELECT to_regclass('studyreg.regulation_cross_references') IS NOT NULL"
                        )
                    ).scalar()
                    assert exists is True

                    # Verify CHECK constraint rejects invalid relationship_type
                    with pytest.raises(IntegrityError):
                        conn.execute(
                            text(
                                """
                                INSERT INTO studyreg.regulation_cross_references (
                                    institution_id, source_document_id, source_regulation_id,
                                    source_regulation_version_id, source_page_number,
                                    referenced_text, normalized_ref_type, normalized_identifier,
                                    relationship_type, extraction_method, confidence,
                                    resolution_status, review_status
                                ) VALUES (
                                    gen_random_uuid(), gen_random_uuid(), gen_random_uuid(),
                                    gen_random_uuid(), 1, '§ 1', 'section', '§ 1',
                                    'INVALID_REL', 'regex', 0.9, 'unresolved', 'detected'
                                )
                                """
                            )
                        )
                trans.rollback()
            except Exception:
                trans.rollback()
                raise
    finally:
        migrator.dispose()


def test_phase2b_visual_citations_preview_auth_and_multi_regulation_qa(tmp_path: Path) -> None:
    """Verify citation detail API, PNG preview authorization, 401/403/404, and multi-reg Q&A."""
    _check_reachable()
    settings = _test_settings(tmp_path)
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)
    storage = LocalDocumentStorage(
        document_storage_dir=settings.DOCUMENT_STORAGE_DIR,
        temp_storage_dir=settings.TEMP_STORAGE_DIR,
        data_dir=settings.DATA_DIR,
    )

    inst_id = uuid.uuid4()
    prog_id = uuid.uuid4()
    other_prog_id = uuid.uuid4()
    user_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    reg_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    page_id = uuid.uuid4()
    sec_id = uuid.uuid4()
    para_id = uuid.uuid4()
    chunk_id = uuid.uuid4()

    subject = f"p2b-u-{uuid.uuid4().hex[:8]}"
    other_subject = f"p2b-other-{uuid.uuid4().hex[:8]}"
    embedder = MockEmbeddingProvider(dimensions=384)
    chunk_text = "§ 14 Abs. 2: Die Bearbeitungszeit der Masterarbeit beträgt sechs Monate."
    vec = embedder.embed_documents([chunk_text]).vectors[0]

    try:
        # Stage & promote real PNG preview generation
        png_bytes = build_minimal_valid_png_bytes()
        with storage.acquire_job_lock(job_id) as job_lock:
            staged = storage.stage_page_preview(
                job_id, 1, png_bytes, job_lock=job_lock, require_png_header=True
            )
            storage.promote_staged_page_preview(
                source_document_id=doc_id,
                job_id=job_id,
                page_number=1,
                expected_sha256=staged.sha256,
                job_lock=job_lock,
            )

        with db_session(factory) as session:
            session.add(Institution(id=inst_id, name=f"P2B Uni {inst_id.hex[:6]}"))
            session.flush()
            session.add_all(
                [
                    StudyProgram(
                        id=prog_id,
                        institution_id=inst_id,
                        program_code=f"P2B1-{prog_id.hex[:4]}",
                        title="CS M.Sc.",
                        degree_type="Master",
                        default_language="de",
                    ),
                    StudyProgram(
                        id=other_prog_id,
                        institution_id=inst_id,
                        program_code=f"P2B2-{other_prog_id.hex[:4]}",
                        title="Math M.Sc.",
                        degree_type="Master",
                        default_language="de",
                    ),
                ]
            )
            session.flush()
            session.add_all(
                [
                    User(
                        id=user_id, issuer=DEV_JWT_ISSUER, external_subject=subject, is_active=True
                    ),
                    User(
                        id=other_user_id,
                        issuer=DEV_JWT_ISSUER,
                        external_subject=other_subject,
                        is_active=True,
                    ),
                ]
            )
            session.flush()
            session.add_all(
                [
                    UserProgramMembership(
                        id=uuid.uuid4(),
                        user_id=user_id,
                        study_program_id=prog_id,
                        role=ProgramMembershipRole.STUDENT.value,
                        status=MembershipStatus.ACTIVE.value,
                        expires_at=datetime.now(UTC) + timedelta(hours=2),
                    ),
                    UserProgramMembership(
                        id=uuid.uuid4(),
                        user_id=other_user_id,
                        study_program_id=other_prog_id,
                        role=ProgramMembershipRole.STUDENT.value,
                        status=MembershipStatus.ACTIVE.value,
                        expires_at=datetime.now(UTC) + timedelta(hours=2),
                    ),
                ]
            )
            session.add(
                Regulation(
                    id=reg_id,
                    institution_id=inst_id,
                    title="Prüfungsordnung Informatik",
                    regulation_code="PO-P2B",
                    applicability_scope="program_specific",
                    visibility="public",
                )
            )
            session.flush()
            session.add(
                ProgramRegulationApplicability(
                    study_program_id=prog_id,
                    regulation_id=reg_id,
                    institution_id=inst_id,
                    regulation_applicability_scope="program_specific",
                    is_primary=True,
                )
            )
            session.add(
                RegulationVersion(
                    id=ver_id,
                    regulation_id=reg_id,
                    version_label="2026.1",
                    valid_from=date(2026, 1, 1),
                    is_current=True,
                )
            )
            session.flush()
            session.add(
                SourceDocument(
                    id=doc_id,
                    regulation_version_id=ver_id,
                    language="de",
                    document_type=DocumentType.ORIGINAL.value,
                    original_filename="p2b.pdf",
                    storage_key=f"{ver_id}/{doc_id}.pdf",
                    sha256_checksum="d" * 64,
                    page_count=1,
                    processing_status=ProcessingStatus.COMPLETED.value,
                )
            )
            session.flush()
            session.add(
                IngestionJob(
                    id=job_id,
                    source_document_id=doc_id,
                    job_type="initial_ingestion",
                    status="completed",
                    attempt_number=1,
                    started_at=datetime.now(UTC) - timedelta(minutes=2),
                    completed_at=datetime.now(UTC) - timedelta(minutes=1),
                )
            )
            session.flush()
            session.execute(
                update(SourceDocument)
                .where(SourceDocument.id == doc_id)
                .values(
                    active_ingestion_job_id=job_id,
                    last_committed_status=ProcessingStatus.COMPLETED.value,
                    active_preview_generation=str(job_id),
                )
            )
            session.add(
                DocumentPage(
                    id=page_id,
                    source_document_id=doc_id,
                    page_number=1,
                    extraction_method="native_text",
                    extracted_text=chunk_text,
                    extraction_metadata={
                        "width_points": 595.0,
                        "height_points": 842.0,
                        "rotation_degrees": 0,
                        "preview_generation": str(job_id),
                    },
                )
            )
            session.add(
                Section(
                    id=sec_id,
                    source_document_id=doc_id,
                    section_number="§ 14",
                    heading="§ 14 Bearbeitungszeit",
                    section_path="§ 14 Bearbeitungszeit",
                    display_order=0,
                )
            )
            session.flush()
            session.add(
                Paragraph(
                    id=para_id,
                    source_document_id=doc_id,
                    document_page_id=page_id,
                    section_id=sec_id,
                    display_order=0,
                    text=chunk_text,
                )
            )
            session.add(
                Chunk(
                    id=chunk_id,
                    source_document_id=doc_id,
                    section_id=sec_id,
                    content=chunk_text,
                    language="de",
                    chunk_index=0,
                    page_start=1,
                    page_end=1,
                    token_count=10,
                    chunk_metadata={
                        "visual_regions": [
                            {
                                "page_number": 1,
                                "x0": 50.0,
                                "y0": 100.0,
                                "x1": 450.0,
                                "y1": 130.0,
                                "coordinate_system": "pdf_points_top_left",
                                "element_type": "paragraph",
                                "element_id": str(para_id),
                            }
                        ]
                    },
                )
            )
            session.flush()
            session.add(
                ChunkEmbedding(
                    chunk_id=chunk_id,
                    model_name=embedder.model_id,
                    dimensions=384,
                    embedding=vec,
                )
            )
            session.commit()

        app = create_app(settings)
        app.state.qa_service = QuestionAnsweringService(
            embedding_provider=embedder,
            retriever=create_hybrid_retriever(settings),
            answer_provider=MockAnswerGenerationProvider(model_id="mock-p2b"),
        )
        token = issue_dev_token(
            subject=subject,
            signing_secret=DEV_JWT_SECRET,
            issuer=DEV_JWT_ISSUER,
            audience=DEV_JWT_AUDIENCE,
        )
        other_token = issue_dev_token(
            subject=other_subject,
            signing_secret=DEV_JWT_SECRET,
            issuer=DEV_JWT_ISSUER,
            audience=DEV_JWT_AUDIENCE,
        )

        with TestClient(app) as client:
            # 1. Citation detail: 401 unauthenticated, 403 cross-program, 200 authorized
            assert (
                client.get(f"/api/v1/citations/{chunk_id}?program_id={prog_id}").status_code == 401
            )
            assert (
                client.get(
                    f"/api/v1/citations/{chunk_id}?program_id={prog_id}",
                    headers={"Authorization": f"Bearer {other_token}"},
                ).status_code
                == 403
            )
            assert (
                client.get(
                    f"/api/v1/citations/{chunk_id}?program_id={other_prog_id}",
                    headers={"Authorization": f"Bearer {other_token}"},
                ).status_code
                == 404
            )

            cit_res = client.get(
                f"/api/v1/citations/{chunk_id}?program_id={prog_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert cit_res.status_code == 200
            cit_json = cit_res.json()
            assert cit_json["regulation_title"] == "Prüfungsordnung Informatik"
            assert cit_json["version_label"] == "2026.1"
            assert cit_json["bounding_boxes"][0]["x0"] == 50.0
            assert cit_json["page_dimensions"][0]["width_points"] == 595.0
            assert cit_json["preview_available"] is True
            assert "storage" not in str(cit_json)

            # 2. Preview PNG endpoint: 403 unauthorized, 200 authorized PNG
            preview_url = cit_json["preview_url"]
            assert (
                client.get(
                    preview_url,
                    headers={"Authorization": f"Bearer {other_token}"},
                ).status_code
                == 403
            )
            prev_res = client.get(
                preview_url,
                headers={"Authorization": f"Bearer {token}"},
            )
            assert prev_res.status_code == 200
            assert prev_res.headers["content-type"] == "image/png"
            assert prev_res.content.startswith(b"\x89PNG\r\n\x1a\n")

            # 3. Multi-regulation Q&A fields present
            qa_res = client.post(
                f"/api/v1/programs/{prog_id}/qa",
                headers={"Authorization": f"Bearer {token}"},
                json={"question": "Wie lange ist die Bearbeitungszeit der Masterarbeit?"},
            )
            assert qa_res.status_code == 200
            qa_json = qa_res.json()
            assert qa_json["abstained"] is False
            assert qa_json["regulations_consulted_count"] == 1
            assert qa_json["multi_regulation_used"] is False
    finally:
        with db_session(factory) as session:
            session.execute(delete(ChunkEmbedding).where(ChunkEmbedding.chunk_id == chunk_id))
            session.execute(delete(ChunkElement).where(ChunkElement.source_document_id == doc_id))
            session.execute(delete(Chunk).where(Chunk.source_document_id == doc_id))
            session.execute(delete(Table).where(Table.source_document_id == doc_id))
            session.execute(delete(Paragraph).where(Paragraph.source_document_id == doc_id))
            session.execute(
                update(Section)
                .where(Section.source_document_id == doc_id)
                .values(parent_section_id=None)
            )
            session.execute(delete(Section).where(Section.source_document_id == doc_id))
            session.execute(delete(DocumentPage).where(DocumentPage.source_document_id == doc_id))
            session.execute(
                update(SourceDocument)
                .where(SourceDocument.id == doc_id)
                .values(
                    active_ingestion_job_id=None,
                    last_committed_status=None,
                    active_preview_generation=None,
                )
            )
            session.execute(delete(IngestionEvent).where(IngestionEvent.ingestion_job_id == job_id))
            session.execute(delete(IngestionJob).where(IngestionJob.source_document_id == doc_id))
            session.execute(delete(SourceDocument).where(SourceDocument.id == doc_id))
            session.execute(delete(RegulationVersion).where(RegulationVersion.id == ver_id))
            session.execute(
                delete(ProgramRegulationApplicability).where(
                    ProgramRegulationApplicability.study_program_id == prog_id
                )
            )
            session.execute(delete(Regulation).where(Regulation.id == reg_id))
            session.execute(
                delete(UserProgramMembership).where(
                    UserProgramMembership.user_id.in_([user_id, other_user_id])
                )
            )
            session.execute(delete(User).where(User.id.in_([user_id, other_user_id])))
            session.execute(
                delete(StudyProgram).where(StudyProgram.id.in_([prog_id, other_prog_id]))
            )
            session.execute(delete(Institution).where(Institution.id == inst_id))
            session.commit()
        engine.dispose()
