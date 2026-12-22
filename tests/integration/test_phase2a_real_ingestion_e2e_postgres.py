"""PostgreSQL + FastAPI end-to-end integration tests for Phase 2A real PDF ingestion & RAG."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from studyreg.api import create_app
from studyreg.config import Settings, get_settings
from studyreg.db import create_db_engine, create_session_factory, db_session
from studyreg.models import (
    Chunk,
    ChunkEmbedding,
    DocumentPage,
    DocumentType,
    IngestionJob,
    Institution,
    MembershipStatus,
    Paragraph,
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
from studyreg.providers.document_parser import PdfPlumberTesseractParser
from studyreg.qa import MockAnswerGenerationProvider, QuestionAnsweringService
from studyreg.retrieval import create_hybrid_retriever
from studyreg.security import issue_dev_token
from studyreg.services import UploadOrchestrationService
from studyreg.storage.local import LocalDocumentStorage
from studyreg.worker import IngestionDocumentProcessor, SingleJobExecutor

pytestmark = pytest.mark.integration

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"
DEV_JWT_SECRET = "phase2a-e2e-dev-jwt-secret-key-2026"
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


def _e2e_settings(tmp_path: Path) -> Settings:
    base = get_settings()
    return Settings(
        _env_file=None,
        APP_ENV="test",
        DEBUG=False,
        SECRET_KEY=SecretStr("phase2a-e2e-app-secret-key"),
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
        PARSER_PROVIDER="pdfplumber_tesseract",
        OCR_MODE="never",
        DATA_DIR=tmp_path / "data",
        DOCUMENT_STORAGE_DIR=tmp_path / "docs",
        TEMP_STORAGE_DIR=tmp_path / "temp",
    )


def test_phase2a_real_german_and_english_pdf_ingestion_to_rag_e2e(tmp_path: Path) -> None:
    _check_reachable()
    settings = _e2e_settings(tmp_path)
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)
    storage = LocalDocumentStorage(
        document_storage_dir=settings.DOCUMENT_STORAGE_DIR,
        temp_storage_dir=settings.TEMP_STORAGE_DIR,
        data_dir=settings.DATA_DIR,
    )

    inst_id = uuid.uuid4()
    prog_id = uuid.uuid4()
    coord_id = uuid.uuid4()
    student_id = uuid.uuid4()
    reg_de_id = uuid.uuid4()
    ver_de_id = uuid.uuid4()
    reg_en_id = uuid.uuid4()
    ver_en_id = uuid.uuid4()

    coord_subject = f"coord-{uuid.uuid4().hex[:8]}"
    student_subject = f"stud-{uuid.uuid4().hex[:8]}"

    try:
        with db_session(factory) as session:
            session.add(Institution(id=inst_id, name=f"P2A Uni {inst_id.hex[:6]}"))
            session.flush()
            session.add(
                StudyProgram(
                    id=prog_id,
                    institution_id=inst_id,
                    program_code=f"P2A-{prog_id.hex[:6]}",
                    title="Computer Science M.Sc.",
                    degree_type="Master",
                    default_language="de",
                )
            )
            session.flush()
            session.add_all(
                [
                    User(
                        id=coord_id,
                        issuer=DEV_JWT_ISSUER,
                        external_subject=coord_subject,
                        is_active=True,
                    ),
                    User(
                        id=student_id,
                        issuer=DEV_JWT_ISSUER,
                        external_subject=student_subject,
                        is_active=True,
                    ),
                ]
            )
            session.flush()
            session.add_all(
                [
                    UserProgramMembership(
                        id=uuid.uuid4(),
                        user_id=coord_id,
                        study_program_id=prog_id,
                        role=ProgramMembershipRole.PROGRAM_COORDINATOR.value,
                        status=MembershipStatus.ACTIVE.value,
                        expires_at=datetime.now(UTC) + timedelta(hours=2),
                    ),
                    UserProgramMembership(
                        id=uuid.uuid4(),
                        user_id=student_id,
                        study_program_id=prog_id,
                        role=ProgramMembershipRole.STUDENT.value,
                        status=MembershipStatus.ACTIVE.value,
                        expires_at=datetime.now(UTC) + timedelta(hours=2),
                    ),
                ]
            )
            session.add_all(
                [
                    Regulation(
                        id=reg_de_id,
                        institution_id=inst_id,
                        title="Prüfungsordnung Informatik",
                        regulation_code="PO-DE",
                        applicability_scope="program_specific",
                        visibility="public",
                    ),
                    Regulation(
                        id=reg_en_id,
                        institution_id=inst_id,
                        title="Master Examination Regulations",
                        regulation_code="PO-EN",
                        applicability_scope="program_specific",
                        visibility="public",
                    ),
                ]
            )
            session.flush()
            session.add_all(
                [
                    ProgramRegulationApplicability(
                        study_program_id=prog_id,
                        regulation_id=reg_de_id,
                        institution_id=inst_id,
                        regulation_applicability_scope="program_specific",
                        is_primary=True,
                    ),
                    ProgramRegulationApplicability(
                        study_program_id=prog_id,
                        regulation_id=reg_en_id,
                        institution_id=inst_id,
                        regulation_applicability_scope="program_specific",
                        is_primary=False,
                    ),
                    RegulationVersion(
                        id=ver_de_id,
                        regulation_id=reg_de_id,
                        version_label="2026-DE",
                        valid_from=date(2026, 1, 1),
                        is_current=True,
                    ),
                    RegulationVersion(
                        id=ver_en_id,
                        regulation_id=reg_en_id,
                        version_label="2026-EN",
                        valid_from=date(2026, 1, 1),
                        is_current=True,
                    ),
                ]
            )
            session.commit()

        # 1. Upload real German & English PDFs via UploadOrchestrationService
        app = create_app(settings)
        embedder = MockEmbeddingProvider(dimensions=384)
        app.state.qa_service = QuestionAnsweringService(
            embedding_provider=embedder,
            retriever=create_hybrid_retriever(settings),
            answer_provider=MockAnswerGenerationProvider(model_id="mock-p2a"),
        )
        student_token = issue_dev_token(
            subject=student_subject,
            signing_secret=DEV_JWT_SECRET,
            issuer=DEV_JWT_ISSUER,
            audience=DEV_JWT_AUDIENCE,
        )

        orchestration = UploadOrchestrationService(
            session_factory=factory,
            storage=storage,
        )
        from studyreg.services import IdentityResolutionService

        with db_session(factory) as session:
            from studyreg.security import VerifiedExternalIdentity

            coord_principal, _ = IdentityResolutionService().resolve_human_principal(
                session,
                VerifiedExternalIdentity(
                    issuer=DEV_JWT_ISSUER,
                    external_subject=coord_subject,
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                ),
            )

        de_bytes = (FIXTURES_DIR / "de_regulation_sample.pdf").read_bytes()
        en_bytes = (FIXTURES_DIR / "en_regulation_sample.pdf").read_bytes()

        de_reg = orchestration.upload_and_register(
            regulation_version_id=ver_de_id,
            language="de",
            document_type=DocumentType.ORIGINAL,
            original_filename="de_regulation_sample.pdf",
            chunks=[de_bytes],
            actor=coord_principal,
            request_id="req-de",
        )
        en_reg = orchestration.upload_and_register(
            regulation_version_id=ver_en_id,
            language="en",
            document_type=DocumentType.ORIGINAL,
            original_filename="en_regulation_sample.pdf",
            chunks=[en_bytes],
            actor=coord_principal,
            request_id="req-en",
        )

        # 2. Run SingleJobExecutor with real IngestionDocumentProcessor (PdfPlumberTesseractParser)
        processor = IngestionDocumentProcessor(
            parser_provider=PdfPlumberTesseractParser(),
            embedding_provider=embedder,
            ocr_mode="never",
        )
        executor = SingleJobExecutor(
            session_factory=factory,
            storage=storage,
            processor=processor,
            lease_duration_seconds=60,
            heartbeat_interval_seconds=15,
        )
        for job_id in (de_reg.ingestion_job_id, en_reg.ingestion_job_id):
            with storage.acquire_job_lock(job_id) as job_lock:
                outcome = executor.execute_job(
                    job_id=job_id,
                    worker_id="e2e-worker-1",
                    job_lock=job_lock,
                )
            assert outcome.status == "completed", (
                outcome.status,
                outcome.error_code,
                outcome.error_message,
            )

        # 3. Verify derived PostgreSQL tables & preview PNGs
        with db_session(factory) as session:
            for doc_id in (de_reg.source_document_id, en_reg.source_document_id):
                doc = session.get(SourceDocument, doc_id)
                assert doc is not None
                assert doc.processing_status == "completed"
                assert doc.page_count == 1
                assert (
                    len(
                        session.scalars(
                            select(DocumentPage).where(DocumentPage.source_document_id == doc_id)
                        ).all()
                    )
                    == 1
                )
                assert (
                    len(
                        session.scalars(
                            select(Section).where(Section.source_document_id == doc_id)
                        ).all()
                    )
                    >= 1
                )
                assert (
                    len(
                        session.scalars(
                            select(Table).where(Table.source_document_id == doc_id)
                        ).all()
                    )
                    == 1
                )
                chunks = session.scalars(
                    select(Chunk).where(Chunk.source_document_id == doc_id)
                ).all()
                assert len(chunks) >= 1
                embs = session.scalars(
                    select(ChunkEmbedding).where(
                        ChunkEmbedding.chunk_id.in_([c.id for c in chunks])
                    )
                ).all()
                assert len(embs) == len(chunks)

        # 4. Verify FastAPI status + bilingual Q&A against real ingested PDFs
        with TestClient(app) as client:
            st_res = client.get(
                f"/api/v1/programs/{prog_id}/documents/{de_reg.source_document_id}/status",
                headers={"Authorization": f"Bearer {student_token}"},
            )
            assert st_res.status_code == 200
            st_json = st_res.json()
            assert st_json["processing_status"] == "completed"
            assert st_json["page_count"] == 1
            assert st_json["latest_job"]["status"] == "completed"

            qa_de = client.post(
                f"/api/v1/programs/{prog_id}/qa",
                headers={"Authorization": f"Bearer {student_token}"},
                json={"question": "Wie lange ist die Bearbeitungszeit der Masterarbeit?"},
            )
            assert qa_de.status_code == 200
            qa_de_json = qa_de.json()
            assert qa_de_json["abstained"] is False
            assert len(qa_de_json["citations"]) >= 1

            qa_en = client.post(
                f"/api/v1/programs/{prog_id}/qa",
                headers={"Authorization": f"Bearer {student_token}"},
                json={"question": "How many ECTS credits are required for thesis registration?"},
            )
            assert qa_en.status_code == 200
            qa_en_json = qa_en.json()
            assert qa_en_json["abstained"] is False
            assert len(qa_en_json["citations"]) >= 1

            # Student cannot upload to admin endpoint
            forbidden_upload = client.post(
                "/api/v1/admin/documents/upload",
                headers={"Authorization": f"Bearer {student_token}"},
                data={
                    "regulation_version_id": str(ver_de_id),
                    "language": "de",
                    "document_type": "original",
                },
                files={"file": ("test.pdf", de_bytes, "application/pdf")},
            )
            assert forbidden_upload.status_code == 403
    finally:
        with db_session(factory) as session:
            doc_ids = select(SourceDocument.id).where(
                SourceDocument.regulation_version_id.in_([ver_de_id, ver_en_id])
            )
            chunk_ids = select(Chunk.id).where(Chunk.source_document_id.in_(doc_ids))
            from sqlalchemy import create_engine, delete, pool, update

            from studyreg.models import (
                ChunkElement,
                IngestionEvent,
                UploadIntent,
            )

            migrator_engine = create_engine(
                settings.get_sqlalchemy_url(for_migration=True),
                poolclass=pool.NullPool,
            )
            try:
                with migrator_engine.begin() as mconn:
                    mconn.execute(
                        text(
                            "DELETE FROM studyreg.security_audit_logs "
                            "WHERE actor_user_id = ANY(:uids)"
                        ),
                        {"uids": [coord_id, student_id]},
                    )
            finally:
                migrator_engine.dispose()

            session.execute(delete(ChunkEmbedding).where(ChunkEmbedding.chunk_id.in_(chunk_ids)))
            session.execute(
                delete(ChunkElement).where(ChunkElement.source_document_id.in_(doc_ids))
            )
            session.execute(delete(Chunk).where(Chunk.source_document_id.in_(doc_ids)))
            session.execute(delete(Table).where(Table.source_document_id.in_(doc_ids)))
            session.execute(delete(Paragraph).where(Paragraph.source_document_id.in_(doc_ids)))
            session.execute(
                update(Section)
                .where(Section.source_document_id.in_(doc_ids))
                .values(parent_section_id=None)
            )
            session.execute(delete(Section).where(Section.source_document_id.in_(doc_ids)))
            session.execute(
                delete(DocumentPage).where(DocumentPage.source_document_id.in_(doc_ids))
            )
            session.execute(
                update(SourceDocument)
                .where(SourceDocument.id.in_(doc_ids))
                .values(
                    active_ingestion_job_id=None,
                    last_committed_status=None,
                    active_preview_generation=None,
                )
            )
            job_ids = select(IngestionJob.id).where(IngestionJob.source_document_id.in_(doc_ids))
            session.execute(
                delete(IngestionEvent).where(IngestionEvent.ingestion_job_id.in_(job_ids))
            )
            session.execute(
                delete(IngestionJob).where(IngestionJob.source_document_id.in_(doc_ids))
            )
            session.execute(delete(SourceDocument).where(SourceDocument.id.in_(doc_ids)))
            session.execute(
                delete(UploadIntent).where(
                    UploadIntent.regulation_version_id.in_([ver_de_id, ver_en_id])
                )
            )
            session.execute(
                delete(RegulationVersion).where(RegulationVersion.id.in_([ver_de_id, ver_en_id]))
            )
            session.execute(
                delete(ProgramRegulationApplicability).where(
                    ProgramRegulationApplicability.study_program_id == prog_id
                )
            )
            session.execute(delete(Regulation).where(Regulation.id.in_([reg_de_id, reg_en_id])))
            session.execute(
                delete(UserProgramMembership).where(
                    UserProgramMembership.study_program_id == prog_id
                )
            )
            session.execute(delete(User).where(User.id.in_([coord_id, student_id])))
            session.execute(delete(StudyProgram).where(StudyProgram.id == prog_id))
            session.execute(delete(Institution).where(Institution.id == inst_id))
            session.commit()
        engine.dispose()
