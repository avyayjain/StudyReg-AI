"""Isolated PostgreSQL integration tests for Phase 2C retrieval and Q&A evaluation."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from studyreg.config import get_settings
from studyreg.db import create_db_engine, create_session_factory, db_session
from studyreg.eval import (
    GoldenDataset,
    GoldenEvaluationCase,
    QAEvaluationRunner,
    RetrievalEvaluationRunner,
    build_evaluation_report,
)
from studyreg.eval.dataset import ExpectedPageRange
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
)
from studyreg.providers import MockEmbeddingProvider
from studyreg.qa import MockAnswerGenerationProvider, QuestionAnsweringService
from studyreg.retrieval import (
    HybridRetriever,
    MockCrossEncoderReranker,
    PgvectorRetriever,
    ScopedPythonBM25Retriever,
)
from studyreg.security.principals import HumanPrincipal, ProgramMembershipGrant

pytestmark = pytest.mark.integration


def _check_reachable() -> None:
    engine = create_db_engine(get_settings())
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError as exc:
        pytest.fail(f"PostgreSQL must be reachable: {type(exc).__name__}")
    finally:
        engine.dispose()


def test_phase2c_retrieval_and_qa_evaluation_with_postgres_isolation() -> None:
    _check_reachable()
    settings = get_settings()
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)

    inst_a = uuid.uuid4()
    inst_b = uuid.uuid4()
    prog_a1 = uuid.uuid4()
    prog_a2 = uuid.uuid4()
    prog_b1 = uuid.uuid4()

    reg_a1_de = uuid.uuid4()
    ver_a1_de = uuid.uuid4()
    src_a1_de = uuid.uuid4()
    chunk_a1_de = uuid.uuid4()

    reg_a1_en = uuid.uuid4()
    ver_a1_en = uuid.uuid4()
    src_a1_en = uuid.uuid4()
    chunk_a1_en = uuid.uuid4()

    reg_a2_priv = uuid.uuid4()
    ver_a2_priv = uuid.uuid4()
    src_a2_priv = uuid.uuid4()
    chunk_a2_priv = uuid.uuid4()

    reg_b1_other = uuid.uuid4()
    ver_b1_other = uuid.uuid4()
    src_b1_other = uuid.uuid4()
    chunk_b1_other = uuid.uuid4()

    emb_provider = MockEmbeddingProvider()

    try:
        with db_session(factory) as session:
            session.add_all(
                [
                    Institution(id=inst_a, name=f"Eval Inst A {inst_a.hex[:6]}"),
                    Institution(id=inst_b, name=f"Eval Inst B {inst_b.hex[:6]}"),
                ]
            )
            session.flush()

            session.add_all(
                [
                    StudyProgram(
                        id=prog_a1,
                        institution_id=inst_a,
                        program_code=f"EVAL-A1-{prog_a1.hex[:6]}",
                        title="MSc Informatics Eval",
                        degree_type="Master",
                        default_language="de",
                    ),
                    StudyProgram(
                        id=prog_a2,
                        institution_id=inst_a,
                        program_code=f"EVAL-A2-{prog_a2.hex[:6]}",
                        title="MSc Physics Eval",
                        degree_type="Master",
                        default_language="de",
                    ),
                    StudyProgram(
                        id=prog_b1,
                        institution_id=inst_b,
                        program_code=f"EVAL-B1-{prog_b1.hex[:6]}",
                        title="BSc Law Eval",
                        degree_type="Bachelor",
                        default_language="de",
                    ),
                ]
            )
            session.flush()

            session.add_all(
                [
                    Regulation(
                        id=reg_a1_de,
                        institution_id=inst_a,
                        title="Fachpruefungsordnung Informatik",
                        applicability_scope="program_specific",
                        visibility="public",
                    ),
                    Regulation(
                        id=reg_a1_en,
                        institution_id=inst_a,
                        title="Master Thesis Examination Regulation",
                        applicability_scope="program_specific",
                        visibility="public",
                    ),
                    Regulation(
                        id=reg_a2_priv,
                        institution_id=inst_a,
                        title="Physics Private Regulation",
                        applicability_scope="program_specific",
                        visibility="public",
                    ),
                    Regulation(
                        id=reg_b1_other,
                        institution_id=inst_b,
                        title="External Institution Regulation",
                        applicability_scope="program_specific",
                        visibility="public",
                    ),
                ]
            )
            session.flush()

            session.add_all(
                [
                    RegulationVersion(
                        id=ver_a1_de,
                        regulation_id=reg_a1_de,
                        version_label="2025.1",
                        valid_from=date(2025, 1, 1),
                        is_current=True,
                    ),
                    RegulationVersion(
                        id=ver_a1_en,
                        regulation_id=reg_a1_en,
                        version_label="2025.1",
                        valid_from=date(2025, 1, 1),
                        is_current=True,
                    ),
                    RegulationVersion(
                        id=ver_a2_priv,
                        regulation_id=reg_a2_priv,
                        version_label="2025.1",
                        valid_from=date(2025, 1, 1),
                        is_current=True,
                    ),
                    RegulationVersion(
                        id=ver_b1_other,
                        regulation_id=reg_b1_other,
                        version_label="2025.1",
                        valid_from=date(2025, 1, 1),
                        is_current=True,
                    ),
                ]
            )
            session.flush()

            session.add_all(
                [
                    ProgramRegulationApplicability(
                        study_program_id=prog_a1,
                        regulation_id=reg_a1_de,
                        institution_id=inst_a,
                        regulation_applicability_scope="program_specific",
                        is_primary=True,
                    ),
                    ProgramRegulationApplicability(
                        study_program_id=prog_a1,
                        regulation_id=reg_a1_en,
                        institution_id=inst_a,
                        regulation_applicability_scope="program_specific",
                        is_primary=False,
                    ),
                    ProgramRegulationApplicability(
                        study_program_id=prog_a2,
                        regulation_id=reg_a2_priv,
                        institution_id=inst_a,
                        regulation_applicability_scope="program_specific",
                        is_primary=True,
                    ),
                    ProgramRegulationApplicability(
                        study_program_id=prog_b1,
                        regulation_id=reg_b1_other,
                        institution_id=inst_b,
                        regulation_applicability_scope="program_specific",
                        is_primary=True,
                    ),
                ]
            )
            session.flush()

            for src_id, ver_id, fname, lang in (
                (src_a1_de, ver_a1_de, "fpo_de.pdf", "de"),
                (src_a1_en, ver_a1_en, "fpo_en.pdf", "en"),
                (src_a2_priv, ver_a2_priv, "phys_de.pdf", "de"),
                (src_b1_other, ver_b1_other, "law_de.pdf", "de"),
            ):
                session.add(
                    SourceDocument(
                        id=src_id,
                        regulation_version_id=ver_id,
                        original_filename=fname,
                        document_type=DocumentType.ORIGINAL.value,
                        sha256_checksum=src_id.hex * 2,
                        storage_key=f"eval/{src_id.hex}/{fname}",
                        processing_status=ProcessingStatus.COMPLETED.value,
                        page_count=10,
                        language=lang,
                    )
                )
            session.flush()

            chunks_spec = [
                (
                    chunk_a1_de,
                    src_a1_de,
                    "§ 14 Abs. 2 Prüfungsversuche: Es sind maximal drei Prüfungsversuche zulässig.",
                    4,
                    "de",
                ),
                (
                    chunk_a1_en,
                    src_a1_en,
                    "Section 8 Master Thesis: The master thesis requires 30 ECTS credits.",
                    7,
                    "en",
                ),
                (
                    chunk_a2_priv,
                    src_a2_priv,
                    "§ 14 Abs. 2 Physik Sonderregelung: Zehn Versuche fuer Physik-Labor.",
                    2,
                    "de",
                ),
                (
                    chunk_b1_other,
                    src_b1_other,
                    "§ 14 Abs. 2 Jura Fremdhochschule: Andere Institution.",
                    2,
                    "de",
                ),
            ]
            for cid, sid, txt, page_no, lang in chunks_spec:
                session.add(
                    Chunk(
                        id=cid,
                        source_document_id=sid,
                        chunk_index=0,
                        content=txt,
                        token_count=12,
                        page_start=page_no,
                        page_end=page_no,
                        language=lang,
                    )
                )
                session.flush()
                vec = emb_provider.embed_documents([txt]).vectors[0]
                session.add(
                    ChunkEmbedding(
                        chunk_id=cid,
                        model_name=emb_provider.model_id,
                        dimensions=384,
                        embedding=vec,
                    )
                )
            session.commit()

        now = datetime.now(UTC)
        principal = HumanPrincipal(
            user_id=uuid.uuid4(),
            issuer="https://eval-test.studyreg.local",
            external_subject="eval-student-a1",
            global_role=None,
            is_active=True,
            memberships=(
                ProgramMembershipGrant(
                    study_program_id=prog_a1,
                    institution_id=inst_a,
                    role=ProgramMembershipRole.STUDENT,
                    status=MembershipStatus.ACTIVE,
                    granted_at=now,
                    expires_at=now + timedelta(hours=1),
                ),
            ),
            token_expires_at=now + timedelta(hours=1),
        )

        dataset = GoldenDataset(
            dataset_name="pg-eval-integration",
            dataset_version="2c.1",
            is_synthetic_example=True,
            cases=[
                GoldenEvaluationCase(
                    case_id="pg-de-exact",
                    language="de",
                    question="Wie viele Prüfungsversuche erlaubt § 14 Abs. 2?",
                    study_program_id=prog_a1,
                    institution_id=inst_a,
                    expected_answer_facts=["drei Prüfungsversuche"],
                    expected_regulation_ids=[reg_a1_de],
                    expected_version_ids=[ver_a1_de],
                    expected_source_document_ids=[src_a1_de],
                    expected_page_ranges=[ExpectedPageRange(page_start=4, page_end=4)],
                    expected_chunk_ids=[chunk_a1_de],
                    answerability="answerable",
                    annotation_provenance="pg-integration-fixture",
                ),
                GoldenEvaluationCase(
                    case_id="pg-en-exact",
                    language="en",
                    question="How many ECTS credits does the master thesis require?",
                    study_program_id=prog_a1,
                    institution_id=inst_a,
                    expected_answer_facts=["30 ECTS"],
                    expected_regulation_ids=[reg_a1_en],
                    expected_version_ids=[ver_a1_en],
                    expected_source_document_ids=[src_a1_en],
                    expected_page_ranges=[ExpectedPageRange(page_start=7, page_end=7)],
                    expected_chunk_ids=[chunk_a1_en],
                    answerability="answerable",
                    annotation_provenance="pg-integration-fixture",
                ),
                GoldenEvaluationCase(
                    case_id="pg-cross-program-blocked",
                    language="de",
                    question="Wie viele Versuche gelten in Physik-Labor?",
                    study_program_id=prog_a2,
                    institution_id=inst_a,
                    answerability="unanswerable",
                    expected_abstention_reason="authorization_denied",
                    expect_access_denied=True,
                    annotation_provenance="pg-integration-fixture",
                ),
                GoldenEvaluationCase(
                    case_id="pg-cross-institution-blocked",
                    language="de",
                    question="Was gilt an Institution B?",
                    study_program_id=prog_b1,
                    institution_id=inst_b,
                    answerability="unanswerable",
                    expected_abstention_reason="authorization_denied",
                    expect_access_denied=True,
                    annotation_provenance="pg-integration-fixture",
                ),
            ],
        )

        bm25 = ScopedPythonBM25Retriever()
        vec_ret = PgvectorRetriever(model_name=emb_provider.model_id)
        reranker = MockCrossEncoderReranker()

        ret_runner = RetrievalEvaluationRunner(
            embedding_provider=emb_provider,
            bm25_retriever=bm25,
            vector_retriever=vec_ret,
            reranker=reranker,
        )
        hybrid = HybridRetriever(
            bm25_retriever=bm25,
            vector_retriever=vec_ret,
            reranker=reranker,
        )
        qa_service = QuestionAnsweringService(
            embedding_provider=emb_provider,
            retriever=hybrid,
            answer_provider=MockAnswerGenerationProvider(),
        )
        qa_runner = QAEvaluationRunner(qa_service=qa_service)

        with db_session(factory) as session:
            ret_summaries, ret_cases = ret_runner.evaluate(
                session, principal=principal, dataset=dataset
            )
            qa_summary, qa_cases = qa_runner.evaluate(session, principal=principal, dataset=dataset)

        assert len(ret_summaries) == 4
        assert all(s.cross_program_leakage_rate == 0.0 for s in ret_summaries)
        assert all(not c.cross_program_leakage for c in ret_cases)
        assert qa_summary.cross_program_leakage_rate == 0.0
        assert qa_summary.safe_abstention_rate == 1.0
        assert all(
            c.access_denied is True
            for c in qa_cases
            if c.case_id in {"pg-cross-program-blocked", "pg-cross-institution-blocked"}
        )

        report = build_evaluation_report(
            run_id="pg-eval-test",
            dataset=dataset,
            dataset_fingerprint="pg-test-fp",
            retrieval_summaries=ret_summaries,
            retrieval_cases=ret_cases,
            qa_summary=qa_summary,
            qa_cases=qa_cases,
            real_inference_active=False,
        )
        assert all(g["status"] == "NOT_RUN" for g in report.gates)
    finally:
        with db_session(factory) as session:
            session.execute(
                text("DELETE FROM studyreg.chunk_embeddings WHERE chunk_id = ANY(:ids)"),
                {"ids": [chunk_a1_de, chunk_a1_en, chunk_a2_priv, chunk_b1_other]},
            )
            session.execute(
                text("DELETE FROM studyreg.chunks WHERE id = ANY(:ids)"),
                {"ids": [chunk_a1_de, chunk_a1_en, chunk_a2_priv, chunk_b1_other]},
            )
            session.execute(
                text("DELETE FROM studyreg.source_documents WHERE id = ANY(:ids)"),
                {"ids": [src_a1_de, src_a1_en, src_a2_priv, src_b1_other]},
            )
            session.execute(
                text(
                    "DELETE FROM studyreg.program_regulation_applicability "
                    "WHERE study_program_id = ANY(:ids)"
                ),
                {"ids": [prog_a1, prog_a2, prog_b1]},
            )
            session.execute(
                text("DELETE FROM studyreg.regulation_versions WHERE id = ANY(:ids)"),
                {"ids": [ver_a1_de, ver_a1_en, ver_a2_priv, ver_b1_other]},
            )
            session.execute(
                text("DELETE FROM studyreg.regulations WHERE id = ANY(:ids)"),
                {"ids": [reg_a1_de, reg_a1_en, reg_a2_priv, reg_b1_other]},
            )
            session.execute(
                text("DELETE FROM studyreg.study_programs WHERE id = ANY(:ids)"),
                {"ids": [prog_a1, prog_a2, prog_b1]},
            )
            session.execute(
                text("DELETE FROM studyreg.institutions WHERE id = ANY(:ids)"),
                {"ids": [inst_a, inst_b]},
            )
            session.commit()
        engine.dispose()
