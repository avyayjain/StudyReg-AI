"""PostgreSQL + FastAPI integration tests for Phase 1E-F cited Q&A and safe abstention."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from studyreg.api import create_app
from studyreg.config import Settings, get_settings
from studyreg.db import create_db_engine, create_session_factory, db_session
from studyreg.models import (
    Chunk,
    ChunkEmbedding,
    DocumentType,
    Institution,
    MembershipStatus,
    ProcessingStatus,
    ProgramMembershipRole,
    ProgramRegulationApplicability,
    Regulation,
    RegulationVersion,
    SourceDocument,
    StudyProgram,
    User,
    UserProgramMembership,
)
from studyreg.providers import MockEmbeddingProvider
from studyreg.qa import MockAnswerGenerationProvider, QuestionAnsweringService
from studyreg.retrieval import create_hybrid_retriever
from studyreg.security import issue_dev_token

pytestmark = pytest.mark.integration

DEV_JWT_SECRET = "integration-qa-dev-jwt-secret-key-2026"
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


def _qa_settings() -> Settings:
    base = get_settings()
    return Settings(
        _env_file=None,
        APP_ENV="test",
        DEBUG=False,
        SECRET_KEY=SecretStr("integration-qa-app-secret-key"),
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
    )


def test_qa_endpoint_end_to_end_with_postgres_auth_citations_and_abstention() -> None:
    _check_reachable()
    settings = _qa_settings()
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)

    inst_id = uuid.uuid4()
    prog_id = uuid.uuid4()
    other_prog_id = uuid.uuid4()
    user_id = uuid.uuid4()
    membership_id = uuid.uuid4()
    reg_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    src_id = uuid.uuid4()
    chunk_id = uuid.uuid4()
    subject = f"qa-user-{user_id.hex[:8]}"
    query_vec = MockEmbeddingProvider().embed_query("Wiederholungsprüfung").vector

    try:
        with db_session(factory) as session:
            session.add(Institution(id=inst_id, name=f"QA Uni {inst_id.hex[:8]}"))
            session.flush()

            session.add_all(
                [
                    StudyProgram(
                        id=prog_id,
                        institution_id=inst_id,
                        program_code=f"QA1-{prog_id.hex[:6]}",
                        title="QA Program One",
                        degree_type="Master",
                        default_language="de",
                    ),
                    StudyProgram(
                        id=other_prog_id,
                        institution_id=inst_id,
                        program_code=f"QA2-{other_prog_id.hex[:6]}",
                        title="QA Program Two",
                        degree_type="Master",
                        default_language="de",
                    ),
                ]
            )
            session.flush()

            session.add(
                User(
                    id=user_id,
                    issuer=DEV_JWT_ISSUER,
                    external_subject=subject,
                    global_role=None,
                    is_active=True,
                )
            )
            session.flush()

            session.add(
                UserProgramMembership(
                    id=membership_id,
                    user_id=user_id,
                    study_program_id=prog_id,
                    role=ProgramMembershipRole.STUDENT.value,
                    status=MembershipStatus.ACTIVE.value,
                    expires_at=datetime.now(UTC) + timedelta(hours=2),
                )
            )

            session.add(
                Regulation(
                    id=reg_id,
                    institution_id=inst_id,
                    title="QA Prüfungsordnung",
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
                    version_label="2026",
                    valid_from=date(2026, 1, 1),
                    is_current=True,
                )
            )
            session.flush()

            session.add(
                SourceDocument(
                    id=src_id,
                    regulation_version_id=ver_id,
                    language="de",
                    document_type=DocumentType.ORIGINAL.value,
                    original_filename="qa-po.pdf",
                    storage_key=f"qa/{src_id}.pdf",
                    sha256_checksum="c" * 64,
                    page_count=10,
                    processing_status=ProcessingStatus.COMPLETED.value,
                )
            )
            session.flush()

            session.add(
                Chunk(
                    id=chunk_id,
                    source_document_id=src_id,
                    content="§ 14 Abs. 2: Eine Wiederholungsprüfung ist maximal zweimal zulässig.",
                    language="de",
                    chunk_index=0,
                    page_start=5,
                    page_end=6,
                    token_count=9,
                )
            )
            session.flush()

            session.add(
                ChunkEmbedding(
                    chunk_id=chunk_id,
                    model_name="intfloat/multilingual-e5-small",
                    dimensions=384,
                    embedding=query_vec,
                )
            )
            session.commit()

        app = create_app(settings)
        app.state.qa_service = QuestionAnsweringService(
            embedding_provider=MockEmbeddingProvider(),
            retriever=create_hybrid_retriever(settings),
            answer_provider=MockAnswerGenerationProvider(),
        )
        token = issue_dev_token(
            subject=subject,
            signing_secret=DEV_JWT_SECRET,
            issuer=DEV_JWT_ISSUER,
            audience=DEV_JWT_AUDIENCE,
        )

        with TestClient(app) as client:
            # 1. Unauthenticated -> 401
            assert (
                client.post(
                    f"/api/v1/programs/{prog_id}/qa", json={"question": "§ 14?"}
                ).status_code
                == 401
            )

            # 2. Unauthorized program -> 403
            assert (
                client.post(
                    f"/api/v1/programs/{other_prog_id}/qa",
                    headers={"Authorization": f"Bearer {token}"},
                    json={"question": "Wiederholungsprüfung § 14?"},
                ).status_code
                == 403
            )

            # 3. Authorized program -> 200 with verified citation
            res = client.post(
                f"/api/v1/programs/{prog_id}/qa",
                headers={"Authorization": f"Bearer {token}"},
                json={"question": "Wie oft ist eine Wiederholungsprüfung nach § 14 zulässig?"},
            )
            assert res.status_code == 200
            data = res.json()
            assert data["status"] == "answered"
            assert data["abstained"] is False
            assert len(data["citations"]) == 1
            cit = data["citations"][0]
            assert cit["chunk_id"] == str(chunk_id)
            assert cit["source_document_id"] == str(src_id)
            assert cit["regulation_id"] == str(reg_id)
            assert cit["regulation_version_id"] == str(ver_id)
            assert cit["page_start"] == 5
            assert cit["page_end"] == 6

            # 4. Abstention when provider unavailable
            app.state.qa_service = QuestionAnsweringService(
                embedding_provider=MockEmbeddingProvider(),
                retriever=create_hybrid_retriever(settings),
                answer_provider=None,
            )
            abstain_res = client.post(
                f"/api/v1/programs/{prog_id}/qa",
                headers={"Authorization": f"Bearer {token}"},
                json={"question": "Wie oft ist eine Wiederholungsprüfung nach § 14 zulässig?"},
            )
            assert abstain_res.status_code == 200
            abstain_data = abstain_res.json()
            assert abstain_data["status"] == "abstained"
            assert abstain_data["abstained"] is True
            assert abstain_data["abstention_reason"] == "generation_unavailable"
            assert abstain_data["citations"] == []
    finally:
        with db_session(factory) as session:
            session.execute(
                text("DELETE FROM studyreg.chunk_embeddings WHERE chunk_id = :chunk_id"),
                {"chunk_id": chunk_id},
            )
            session.execute(
                text("DELETE FROM studyreg.chunks WHERE id = :chunk_id"),
                {"chunk_id": chunk_id},
            )
            session.execute(
                text("DELETE FROM studyreg.source_documents WHERE id = :src_id"),
                {"src_id": src_id},
            )
            session.execute(
                text(
                    "DELETE FROM studyreg.program_regulation_applicability "
                    "WHERE regulation_id = :reg_id"
                ),
                {"reg_id": reg_id},
            )
            session.execute(
                text("DELETE FROM studyreg.regulation_versions WHERE id = :ver_id"),
                {"ver_id": ver_id},
            )
            session.execute(
                text("DELETE FROM studyreg.regulations WHERE id = :reg_id"),
                {"reg_id": reg_id},
            )
            session.execute(
                text("DELETE FROM studyreg.user_program_memberships WHERE id = :mid"),
                {"mid": membership_id},
            )
            session.execute(
                text("DELETE FROM studyreg.users WHERE id = :uid"),
                {"uid": user_id},
            )
            session.execute(
                text("DELETE FROM studyreg.study_programs WHERE id = ANY(:pids)"),
                {"pids": [prog_id, other_prog_id]},
            )
            session.execute(
                text("DELETE FROM studyreg.institutions WHERE id = :inst_id"),
                {"inst_id": inst_id},
            )
            session.commit()
        engine.dispose()
