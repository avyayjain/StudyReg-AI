"""PostgreSQL integration tests for scoped BM25 and pgvector retrieval."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from studyreg.config import get_settings
from studyreg.db import create_db_engine, create_session_factory, db_session
from studyreg.models import (
    Chunk,
    ChunkEmbedding,
    DocumentType,
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
    Institution,
    ProcessingStatus,
    ProgramRegulationApplicability,
    Regulation,
    RegulationVersion,
    SourceDocument,
    StudyProgram,
)
from studyreg.retrieval.hybrid import HybridRetriever
from studyreg.retrieval.lexical.scoped_python import ScopedPythonBM25Retriever
from studyreg.retrieval.rerank.mock import MockCrossEncoderReranker
from studyreg.retrieval.schemas import RetrievalScope
from studyreg.retrieval.vector.pgvector import PgvectorRetriever

pytestmark = pytest.mark.integration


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


def test_bm25_and_vector_respect_program_institution_visibility_and_version(tmp_path) -> None:
    _check_reachable()
    settings = get_settings()
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)
    ids: dict[str, uuid.UUID] = {
        "institution_a": uuid.uuid4(),
        "institution_b": uuid.uuid4(),
        "program_a": uuid.uuid4(),
        "program_b": uuid.uuid4(),
        "regulation_a": uuid.uuid4(),
        "regulation_b": uuid.uuid4(),
        "version_a": uuid.uuid4(),
        "version_b": uuid.uuid4(),
        "source_a": uuid.uuid4(),
        "source_b": uuid.uuid4(),
        "chunk_a": uuid.uuid4(),
        "chunk_b": uuid.uuid4(),
    }

    try:
        with db_session(factory) as session:
            institution_a = Institution(
                id=ids["institution_a"],
                name=f"Retrieval A {ids['institution_a'].hex[:8]}",
            )
            institution_b = Institution(
                id=ids["institution_b"],
                name=f"Retrieval B {ids['institution_b'].hex[:8]}",
            )
            session.add_all([institution_a, institution_b])
            session.flush()

            program_a = StudyProgram(
                id=ids["program_a"],
                institution_id=institution_a.id,
                program_code=f"A-{ids['program_a'].hex[:8]}",
                title="Retrieval Program A",
                degree_type="Master",
                default_language="de",
            )
            program_b = StudyProgram(
                id=ids["program_b"],
                institution_id=institution_b.id,
                program_code=f"B-{ids['program_b'].hex[:8]}",
                title="Retrieval Program B",
                degree_type="Master",
                default_language="de",
            )
            session.add_all([program_a, program_b])
            session.flush()

            regulation_a = Regulation(
                id=ids["regulation_a"],
                institution_id=institution_a.id,
                title="Prüfungsordnung A",
                applicability_scope="program_specific",
                visibility="public",
            )
            regulation_b = Regulation(
                id=ids["regulation_b"],
                institution_id=institution_b.id,
                title="Prüfungsordnung B",
                applicability_scope="program_specific",
                visibility="public",
            )
            session.add_all([regulation_a, regulation_b])
            session.flush()

            link_a = ProgramRegulationApplicability(
                study_program_id=program_a.id,
                regulation_id=regulation_a.id,
                institution_id=institution_a.id,
                regulation_applicability_scope="program_specific",
                is_primary=True,
            )
            link_b = ProgramRegulationApplicability(
                study_program_id=program_b.id,
                regulation_id=regulation_b.id,
                institution_id=institution_b.id,
                regulation_applicability_scope="program_specific",
                is_primary=True,
            )
            session.add_all([link_a, link_b])

            version_a = RegulationVersion(
                id=ids["version_a"],
                regulation_id=regulation_a.id,
                version_label="2026",
                valid_from=date(2026, 1, 1),
                is_current=True,
            )
            version_b = RegulationVersion(
                id=ids["version_b"],
                regulation_id=regulation_b.id,
                version_label="2026",
                valid_from=date(2026, 1, 1),
                is_current=True,
            )
            session.add_all([version_a, version_b])
            session.flush()

            source_a = SourceDocument(
                id=ids["source_a"],
                regulation_version_id=version_a.id,
                language="de",
                document_type=DocumentType.ORIGINAL.value,
                original_filename="retrieval-a.pdf",
                storage_key=f"retrieval/{ids['source_a']}.pdf",
                sha256_checksum="a" * 64,
                page_count=1,
                processing_status=ProcessingStatus.COMPLETED.value,
            )
            source_b = SourceDocument(
                id=ids["source_b"],
                regulation_version_id=version_b.id,
                language="de",
                document_type=DocumentType.ORIGINAL.value,
                original_filename="retrieval-b.pdf",
                storage_key=f"retrieval/{ids['source_b']}.pdf",
                sha256_checksum="b" * 64,
                page_count=1,
                processing_status=ProcessingStatus.COMPLETED.value,
            )
            session.add_all([source_a, source_b])
            session.flush()

            now = datetime.now(UTC)
            job_a = IngestionJob(
                id=uuid.uuid4(),
                source_document_id=source_a.id,
                job_type=IngestionJobType.INITIAL_INGESTION.value,
                status=IngestionJobStatus.COMPLETED.value,
                attempt_number=1,
                started_at=now,
                completed_at=now,
            )
            job_b = IngestionJob(
                id=uuid.uuid4(),
                source_document_id=source_b.id,
                job_type=IngestionJobType.INITIAL_INGESTION.value,
                status=IngestionJobStatus.COMPLETED.value,
                attempt_number=1,
                started_at=now,
                completed_at=now,
            )
            session.add_all([job_a, job_b])
            session.flush()
            source_a.active_ingestion_job_id = job_a.id
            source_a.last_committed_status = ProcessingStatus.COMPLETED.value
            source_a.active_preview_generation = "retrieval-a"
            source_b.active_ingestion_job_id = job_b.id
            source_b.last_committed_status = ProcessingStatus.COMPLETED.value
            source_b.active_preview_generation = "retrieval-b"

            chunk_a = Chunk(
                id=ids["chunk_a"],
                source_document_id=source_a.id,
                content="Wiederholungsprüfung Wiederholung § 14",
                language="de",
                chunk_index=0,
                page_start=1,
                page_end=1,
                token_count=4,
            )
            chunk_b = Chunk(
                id=ids["chunk_b"],
                source_document_id=source_b.id,
                content="Wiederholungsprüfung completely separate institution",
                language="de",
                chunk_index=0,
                page_start=1,
                page_end=1,
                token_count=5,
            )
            session.add_all([chunk_a, chunk_b])
            session.flush()

            session.add_all(
                [
                    ChunkEmbedding(
                        chunk_id=chunk_a.id,
                        model_name="intfloat/multilingual-e5-small",
                        dimensions=384,
                        embedding=[1.0] + [0.0] * 383,
                    ),
                    ChunkEmbedding(
                        chunk_id=chunk_b.id,
                        model_name="intfloat/multilingual-e5-small",
                        dimensions=384,
                        embedding=[0.0] * 383 + [1.0],
                    ),
                ]
            )
            session.commit()

        scope_a = RetrievalScope(
            study_program_id=program_a.id,
            institution_id=institution_a.id,
            permitted_visibilities=("public",),
            regulation_version_id=version_a.id,
        )
        bm25 = ScopedPythonBM25Retriever()
        vector = PgvectorRetriever()
        with db_session(factory) as session:
            bm25_results = bm25.search(
                session,
                query="Wiederholungsprüfung",
                scope=scope_a,
                top_k=30,
            )
            vector_results = vector.search(
                session,
                query_vector=[1.0] + [0.0] * 383,
                scope=scope_a,
                top_k=30,
            )

        assert ids["chunk_a"] in {item.chunk_id for item in bm25_results}
        assert ids["chunk_b"] not in {item.chunk_id for item in bm25_results}
        assert ids["chunk_a"] in {item.chunk_id for item in vector_results}
        assert ids["chunk_b"] not in {item.chunk_id for item in vector_results}

        hybrid = HybridRetriever(
            bm25_retriever=bm25,
            vector_retriever=vector,
            reranker=MockCrossEncoderReranker(),
        )
        hybrid_disabled = HybridRetriever(
            bm25_retriever=bm25,
            vector_retriever=vector,
            reranker=None,
        )
        with db_session(factory) as session:
            reranked_res = hybrid.retrieve(
                session,
                query="Wiederholungsprüfung",
                query_vector=[1.0] + [0.0] * 383,
                scope=scope_a,
            )
            fallback_res = hybrid_disabled.retrieve(
                session,
                query="Wiederholungsprüfung",
                query_vector=[1.0] + [0.0] * 383,
                scope=scope_a,
            )

        assert reranked_res.reranked is True
        assert [c.chunk_id for c in reranked_res.candidates] == [ids["chunk_a"]]
        assert fallback_res.reranked is False
        assert fallback_res.fallback_reason == "reranker_disabled"
        assert [c.chunk_id for c in fallback_res.candidates] == [ids["chunk_a"]]
    finally:
        with db_session(factory) as session:
            session.execute(
                text(
                    "UPDATE studyreg.source_documents "
                    "SET active_ingestion_job_id = NULL, "
                    "last_committed_status = NULL, "
                    "active_preview_generation = NULL "
                    "WHERE id = ANY(:source_ids)"
                ),
                {"source_ids": [ids["source_a"], ids["source_b"]]},
            )
            session.execute(
                text(
                    "DELETE FROM studyreg.ingestion_jobs "
                    "WHERE source_document_id = ANY(:source_ids)"
                ),
                {"source_ids": [ids["source_a"], ids["source_b"]]},
            )
            for chunk_id in (ids["chunk_a"], ids["chunk_b"]):
                session.execute(
                    text("DELETE FROM studyreg.chunk_embeddings WHERE chunk_id = :chunk_id"),
                    {"chunk_id": chunk_id},
                )
                session.execute(
                    text("DELETE FROM studyreg.chunks WHERE id = :chunk_id"),
                    {"chunk_id": chunk_id},
                )
            for source_id in (ids["source_a"], ids["source_b"]):
                session.execute(
                    text("DELETE FROM studyreg.source_documents WHERE id = :id"),
                    {"id": source_id},
                )
            session.execute(
                text(
                    "DELETE FROM studyreg.program_regulation_applicability "
                    "WHERE regulation_id = ANY(:regulation_ids)"
                ),
                {"regulation_ids": [ids["regulation_a"], ids["regulation_b"]]},
            )
            for version_id in (ids["version_a"], ids["version_b"]):
                session.execute(
                    text("DELETE FROM studyreg.regulation_versions WHERE id = :id"),
                    {"id": version_id},
                )
            for regulation_id in (ids["regulation_a"], ids["regulation_b"]):
                session.execute(
                    text("DELETE FROM studyreg.regulations WHERE id = :id"),
                    {"id": regulation_id},
                )
            for program_id in (ids["program_a"], ids["program_b"]):
                session.execute(
                    text("DELETE FROM studyreg.study_programs WHERE id = :id"),
                    {"id": program_id},
                )
            for institution_id in (ids["institution_a"], ids["institution_b"]):
                session.execute(
                    text("DELETE FROM studyreg.institutions WHERE id = :id"),
                    {"id": institution_id},
                )
            session.commit()


def test_bm25_and_vector_enforce_full_scope_visibility_version_dates_eligibility_and_embeddings() -> (  # noqa: E501
    None
):
    _check_reachable()
    settings = get_settings()
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)

    inst_id = uuid.uuid4()
    prog_1_id = uuid.uuid4()
    prog_2_id = uuid.uuid4()

    reg_p1_id = uuid.uuid4()
    reg_p2_id = uuid.uuid4()
    reg_internal_id = uuid.uuid4()
    reg_dated_id = uuid.uuid4()
    reg_inst_wide_id = uuid.uuid4()

    ver_p1_curr_id = uuid.uuid4()
    ver_p1_hist_id = uuid.uuid4()
    ver_p2_id = uuid.uuid4()
    ver_internal_id = uuid.uuid4()
    ver_dated_id = uuid.uuid4()
    ver_inst_wide_id = uuid.uuid4()

    src_p1_curr_id = uuid.uuid4()
    src_p1_hist_id = uuid.uuid4()
    src_p2_id = uuid.uuid4()
    src_internal_id = uuid.uuid4()
    src_dated_id = uuid.uuid4()
    src_inst_wide_id = uuid.uuid4()
    src_failed_id = uuid.uuid4()
    src_degraded_no_job_id = uuid.uuid4()
    src_degraded_with_job_id = uuid.uuid4()
    src_partial_id = uuid.uuid4()

    chunk_p1_curr_id = uuid.uuid4()
    chunk_p1_hist_id = uuid.uuid4()
    chunk_p2_id = uuid.uuid4()
    chunk_internal_id = uuid.uuid4()
    chunk_dated_id = uuid.uuid4()
    chunk_inst_wide_id = uuid.uuid4()
    chunk_failed_id = uuid.uuid4()
    chunk_degraded_no_job_id = uuid.uuid4()
    chunk_degraded_with_job_id = uuid.uuid4()
    chunk_partial_id = uuid.uuid4()
    chunk_no_emb_id = uuid.uuid4()
    chunk_wrong_model_id = uuid.uuid4()

    all_source_ids = [
        src_p1_curr_id,
        src_p1_hist_id,
        src_p2_id,
        src_internal_id,
        src_dated_id,
        src_inst_wide_id,
        src_failed_id,
        src_degraded_no_job_id,
        src_degraded_with_job_id,
        src_partial_id,
    ]
    all_chunk_ids = [
        chunk_p1_curr_id,
        chunk_p1_hist_id,
        chunk_p2_id,
        chunk_internal_id,
        chunk_dated_id,
        chunk_inst_wide_id,
        chunk_failed_id,
        chunk_degraded_no_job_id,
        chunk_degraded_with_job_id,
        chunk_partial_id,
        chunk_no_emb_id,
        chunk_wrong_model_id,
    ]
    all_version_ids = [
        ver_p1_curr_id,
        ver_p1_hist_id,
        ver_p2_id,
        ver_internal_id,
        ver_dated_id,
        ver_inst_wide_id,
    ]
    all_regulation_ids = [
        reg_p1_id,
        reg_p2_id,
        reg_internal_id,
        reg_dated_id,
        reg_inst_wide_id,
    ]

    unit_vec = [1.0] + [0.0] * 383
    now = datetime.now(UTC)

    def _make_source(
        source_id: uuid.UUID,
        version_id: uuid.UUID,
        status: ProcessingStatus,
        label: str,
    ) -> SourceDocument:
        return SourceDocument(
            id=source_id,
            regulation_version_id=version_id,
            language="de",
            document_type=DocumentType.ORIGINAL.value,
            original_filename=f"{label}.pdf",
            storage_key=f"retrieval/{source_id}.pdf",
            sha256_checksum=(label.encode().hex() * 16)[:64].ljust(64, "0"),
            page_count=1,
            processing_status=status.value,
        )

    try:
        with db_session(factory) as session:
            inst = Institution(id=inst_id, name=f"Inst {inst_id.hex[:8]}")
            session.add(inst)
            session.flush()

            prog_1 = StudyProgram(
                id=prog_1_id,
                institution_id=inst_id,
                program_code=f"P1-{prog_1_id.hex[:8]}",
                title="Program One",
                degree_type="Bachelor",
                default_language="de",
            )
            prog_2 = StudyProgram(
                id=prog_2_id,
                institution_id=inst_id,
                program_code=f"P2-{prog_2_id.hex[:8]}",
                title="Program Two",
                degree_type="Master",
                default_language="de",
            )
            session.add_all([prog_1, prog_2])
            session.flush()

            regs = [
                Regulation(
                    id=reg_p1_id,
                    institution_id=inst_id,
                    title="Reg P1",
                    applicability_scope="program_specific",
                    visibility="public",
                ),
                Regulation(
                    id=reg_p2_id,
                    institution_id=inst_id,
                    title="Reg P2",
                    applicability_scope="program_specific",
                    visibility="public",
                ),
                Regulation(
                    id=reg_internal_id,
                    institution_id=inst_id,
                    title="Reg Internal",
                    applicability_scope="program_specific",
                    visibility="staff_only",
                ),
                Regulation(
                    id=reg_dated_id,
                    institution_id=inst_id,
                    title="Reg Dated",
                    applicability_scope="program_specific",
                    visibility="public",
                ),
                Regulation(
                    id=reg_inst_wide_id,
                    institution_id=inst_id,
                    title="Reg Inst Wide",
                    applicability_scope="institution_wide",
                    visibility="public",
                ),
            ]
            session.add_all(regs)
            session.flush()

            session.add_all(
                [
                    ProgramRegulationApplicability(
                        study_program_id=prog_1_id,
                        regulation_id=reg_p1_id,
                        institution_id=inst_id,
                        regulation_applicability_scope="program_specific",
                        is_primary=True,
                    ),
                    ProgramRegulationApplicability(
                        study_program_id=prog_2_id,
                        regulation_id=reg_p2_id,
                        institution_id=inst_id,
                        regulation_applicability_scope="program_specific",
                        is_primary=True,
                    ),
                    ProgramRegulationApplicability(
                        study_program_id=prog_1_id,
                        regulation_id=reg_internal_id,
                        institution_id=inst_id,
                        regulation_applicability_scope="program_specific",
                        is_primary=False,
                    ),
                    ProgramRegulationApplicability(
                        study_program_id=prog_1_id,
                        regulation_id=reg_dated_id,
                        institution_id=inst_id,
                        regulation_applicability_scope="program_specific",
                        is_primary=False,
                        effective_from=date(2025, 1, 1),
                        effective_to=date(2025, 12, 31),
                    ),
                ]
            )

            session.add_all(
                [
                    RegulationVersion(
                        id=ver_p1_curr_id,
                        regulation_id=reg_p1_id,
                        version_label="2026",
                        valid_from=date(2026, 1, 1),
                        is_current=True,
                    ),
                    RegulationVersion(
                        id=ver_p1_hist_id,
                        regulation_id=reg_p1_id,
                        version_label="2022",
                        valid_from=date(2022, 1, 1),
                        is_current=False,
                    ),
                    RegulationVersion(
                        id=ver_p2_id,
                        regulation_id=reg_p2_id,
                        version_label="2026",
                        valid_from=date(2026, 1, 1),
                        is_current=True,
                    ),
                    RegulationVersion(
                        id=ver_internal_id,
                        regulation_id=reg_internal_id,
                        version_label="2026",
                        valid_from=date(2026, 1, 1),
                        is_current=True,
                    ),
                    RegulationVersion(
                        id=ver_dated_id,
                        regulation_id=reg_dated_id,
                        version_label="2025",
                        valid_from=date(2025, 1, 1),
                        is_current=True,
                    ),
                    RegulationVersion(
                        id=ver_inst_wide_id,
                        regulation_id=reg_inst_wide_id,
                        version_label="2026",
                        valid_from=date(2026, 1, 1),
                        is_current=True,
                    ),
                ]
            )
            session.flush()

            src_p1_curr = _make_source(
                src_p1_curr_id, ver_p1_curr_id, ProcessingStatus.COMPLETED, "p1c"
            )
            src_p1_hist = _make_source(
                src_p1_hist_id, ver_p1_hist_id, ProcessingStatus.COMPLETED, "p1h"
            )
            src_p2 = _make_source(src_p2_id, ver_p2_id, ProcessingStatus.COMPLETED, "p2")
            src_internal = _make_source(
                src_internal_id, ver_internal_id, ProcessingStatus.COMPLETED, "int"
            )
            src_dated = _make_source(src_dated_id, ver_dated_id, ProcessingStatus.COMPLETED, "dat")
            src_inst_wide = _make_source(
                src_inst_wide_id, ver_inst_wide_id, ProcessingStatus.COMPLETED, "iw"
            )
            src_failed = _make_source(src_failed_id, ver_p1_curr_id, ProcessingStatus.FAILED, "fai")
            src_degraded_no_job = _make_source(
                src_degraded_no_job_id, ver_p1_curr_id, ProcessingStatus.DEGRADED, "dnj"
            )
            src_degraded_with_job = _make_source(
                src_degraded_with_job_id, ver_p1_curr_id, ProcessingStatus.DEGRADED, "dwj"
            )
            src_partial = _make_source(
                src_partial_id, ver_p1_curr_id, ProcessingStatus.PARTIAL, "par"
            )

            session.add_all(
                [
                    src_p1_curr,
                    src_p1_hist,
                    src_p2,
                    src_internal,
                    src_dated,
                    src_inst_wide,
                    src_failed,
                    src_degraded_no_job,
                    src_degraded_with_job,
                    src_partial,
                ]
            )
            session.flush()

            job_dwj = IngestionJob(
                id=uuid.uuid4(),
                source_document_id=src_degraded_with_job_id,
                job_type=IngestionJobType.INITIAL_INGESTION.value,
                status=IngestionJobStatus.COMPLETED.value,
                attempt_number=1,
                started_at=now,
                completed_at=now,
            )
            session.add(job_dwj)
            session.flush()
            src_degraded_with_job.active_ingestion_job_id = job_dwj.id
            src_degraded_with_job.last_committed_status = ProcessingStatus.COMPLETED.value
            src_degraded_with_job.active_preview_generation = "retrieval-dwj"

            chunks = [
                Chunk(
                    id=chunk_p1_curr_id,
                    source_document_id=src_p1_curr_id,
                    content="Prüfungsordnung § 14 Abs. 2 aktuell",
                    language="de",
                    chunk_index=0,
                    page_start=1,
                    page_end=1,
                    token_count=5,
                ),
                Chunk(
                    id=chunk_p1_hist_id,
                    source_document_id=src_p1_hist_id,
                    content="Prüfungsordnung § 14 Abs. 2 historisch",
                    language="de",
                    chunk_index=0,
                    page_start=1,
                    page_end=1,
                    token_count=5,
                ),
                Chunk(
                    id=chunk_p2_id,
                    source_document_id=src_p2_id,
                    content="Prüfungsordnung § 14 Abs. 2 Programm Zwei",
                    language="de",
                    chunk_index=0,
                    page_start=1,
                    page_end=1,
                    token_count=6,
                ),
                Chunk(
                    id=chunk_internal_id,
                    source_document_id=src_internal_id,
                    content="Prüfungsordnung § 14 Abs. 2 intern",
                    language="de",
                    chunk_index=0,
                    page_start=1,
                    page_end=1,
                    token_count=5,
                ),
                Chunk(
                    id=chunk_dated_id,
                    source_document_id=src_dated_id,
                    content="Prüfungsordnung § 14 Abs. 2 befristet",
                    language="de",
                    chunk_index=0,
                    page_start=1,
                    page_end=1,
                    token_count=5,
                ),
                Chunk(
                    id=chunk_inst_wide_id,
                    source_document_id=src_inst_wide_id,
                    content="Prüfungsordnung § 14 Abs. 2 hochschulweit",
                    language="de",
                    chunk_index=0,
                    page_start=1,
                    page_end=1,
                    token_count=5,
                ),
                Chunk(
                    id=chunk_failed_id,
                    source_document_id=src_failed_id,
                    content="Prüfungsordnung § 14 Abs. 2 fehlgeschlagen",
                    language="de",
                    chunk_index=0,
                    page_start=1,
                    page_end=1,
                    token_count=5,
                ),
                Chunk(
                    id=chunk_degraded_no_job_id,
                    source_document_id=src_degraded_no_job_id,
                    content="Prüfungsordnung § 14 Abs. 2 degraded ohne job",
                    language="de",
                    chunk_index=0,
                    page_start=1,
                    page_end=1,
                    token_count=7,
                ),
                Chunk(
                    id=chunk_degraded_with_job_id,
                    source_document_id=src_degraded_with_job_id,
                    content="Prüfungsordnung § 14 Abs. 2 degraded mit job",
                    language="de",
                    chunk_index=0,
                    page_start=1,
                    page_end=1,
                    token_count=7,
                ),
                Chunk(
                    id=chunk_partial_id,
                    source_document_id=src_partial_id,
                    content="Prüfungsordnung § 14 Abs. 2 partial",
                    language="de",
                    chunk_index=0,
                    page_start=1,
                    page_end=1,
                    token_count=5,
                ),
                Chunk(
                    id=chunk_no_emb_id,
                    source_document_id=src_p1_curr_id,
                    content="Prüfungsordnung § 14 Abs. 2 ohne embedding",
                    language="de",
                    chunk_index=1,
                    page_start=1,
                    page_end=1,
                    token_count=6,
                ),
                Chunk(
                    id=chunk_wrong_model_id,
                    source_document_id=src_p1_curr_id,
                    content="Prüfungsordnung § 14 Abs. 2 falsches modell",
                    language="de",
                    chunk_index=2,
                    page_start=1,
                    page_end=1,
                    token_count=6,
                ),
            ]
            session.add_all(chunks)
            session.flush()

            embeddings = [
                ChunkEmbedding(
                    chunk_id=cid,
                    model_name="intfloat/multilingual-e5-small",
                    dimensions=384,
                    embedding=unit_vec,
                )
                for cid in (
                    chunk_p1_curr_id,
                    chunk_p1_hist_id,
                    chunk_p2_id,
                    chunk_internal_id,
                    chunk_dated_id,
                    chunk_inst_wide_id,
                    chunk_failed_id,
                    chunk_degraded_no_job_id,
                    chunk_degraded_with_job_id,
                    chunk_partial_id,
                )
            ]
            embeddings.append(
                ChunkEmbedding(
                    chunk_id=chunk_wrong_model_id,
                    model_name="other-embedding-model",
                    dimensions=384,
                    embedding=unit_vec,
                )
            )
            session.add_all(embeddings)
            session.commit()

        bm25 = ScopedPythonBM25Retriever()
        vector = PgvectorRetriever()

        with db_session(factory) as session:
            # 1. Public scope on 2025-06-01 (current versions, dated regulation active).
            scope_2025_public = RetrievalScope(
                study_program_id=prog_1_id,
                institution_id=inst_id,
                permitted_visibilities=("public",),
                effective_on=date(2025, 6, 1),
                effective_corpus_fingerprint="fp-1",
            )
            bm25_2025 = {
                c.chunk_id
                for c in bm25.search(
                    session, query="Prüfungsordnung", scope=scope_2025_public, top_k=50
                )
            }
            vec_2025 = {
                c.chunk_id
                for c in vector.search(
                    session, query_vector=unit_vec, scope=scope_2025_public, top_k=50
                )
            }

            assert bm25_2025 == {
                chunk_p1_curr_id,
                chunk_dated_id,
                chunk_inst_wide_id,
                chunk_degraded_with_job_id,
                chunk_partial_id,
                chunk_no_emb_id,
                chunk_wrong_model_id,
            }
            assert vec_2025 == {
                chunk_p1_curr_id,
                chunk_dated_id,
                chunk_inst_wide_id,
                chunk_degraded_with_job_id,
                chunk_partial_id,
            }

            # 2. Same retriever, effective_on=2026-06-01 -> dated reg excluded, no stale cache.
            scope_2026_public = RetrievalScope(
                study_program_id=prog_1_id,
                institution_id=inst_id,
                permitted_visibilities=("public",),
                effective_on=date(2026, 6, 1),
                effective_corpus_fingerprint="fp-1",
            )
            bm25_2026 = {
                c.chunk_id
                for c in bm25.search(
                    session, query="Prüfungsordnung", scope=scope_2026_public, top_k=50
                )
            }
            vec_2026 = {
                c.chunk_id
                for c in vector.search(
                    session, query_vector=unit_vec, scope=scope_2026_public, top_k=50
                )
            }
            assert chunk_dated_id not in bm25_2026
            assert chunk_dated_id not in vec_2026
            assert chunk_p2_id not in bm25_2026
            assert chunk_p2_id not in vec_2026

            # 3. Staff-only visibility permitted -> staff_only regulation included.
            scope_internal = RetrievalScope(
                study_program_id=prog_1_id,
                institution_id=inst_id,
                permitted_visibilities=("public", "staff_only"),
                effective_on=date(2026, 6, 1),
                effective_corpus_fingerprint="fp-1",
            )
            assert chunk_internal_id in {
                c.chunk_id
                for c in bm25.search(
                    session, query="Prüfungsordnung", scope=scope_internal, top_k=50
                )
            }
            assert chunk_internal_id in {
                c.chunk_id
                for c in vector.search(
                    session, query_vector=unit_vec, scope=scope_internal, top_k=50
                )
            }

            # 4. Explicit historical version -> historical chunk returned, current excluded.
            scope_hist = RetrievalScope(
                study_program_id=prog_1_id,
                institution_id=inst_id,
                permitted_visibilities=("public",),
                regulation_version_id=ver_p1_hist_id,
                effective_on=date(2026, 6, 1),
                effective_corpus_fingerprint="fp-1",
            )
            bm25_hist = {
                c.chunk_id
                for c in bm25.search(session, query="Prüfungsordnung", scope=scope_hist, top_k=50)
            }
            vec_hist = {
                c.chunk_id
                for c in vector.search(session, query_vector=unit_vec, scope=scope_hist, top_k=50)
            }
            assert bm25_hist == {chunk_p1_hist_id}
            assert vec_hist == {chunk_p1_hist_id}
    finally:
        with db_session(factory) as session:
            session.execute(
                text(
                    "UPDATE studyreg.source_documents "
                    "SET active_ingestion_job_id = NULL, "
                    "last_committed_status = NULL, "
                    "active_preview_generation = NULL "
                    "WHERE id = ANY(:source_ids)"
                ),
                {"source_ids": all_source_ids},
            )
            session.execute(
                text(
                    "DELETE FROM studyreg.ingestion_jobs "
                    "WHERE source_document_id = ANY(:source_ids)"
                ),
                {"source_ids": all_source_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.chunk_embeddings WHERE chunk_id = ANY(:chunk_ids)"),
                {"chunk_ids": all_chunk_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.chunks WHERE id = ANY(:chunk_ids)"),
                {"chunk_ids": all_chunk_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.source_documents WHERE id = ANY(:source_ids)"),
                {"source_ids": all_source_ids},
            )
            session.execute(
                text(
                    "DELETE FROM studyreg.program_regulation_applicability "
                    "WHERE regulation_id = ANY(:regulation_ids)"
                ),
                {"regulation_ids": all_regulation_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.regulation_versions WHERE id = ANY(:version_ids)"),
                {"version_ids": all_version_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.regulations WHERE id = ANY(:regulation_ids)"),
                {"regulation_ids": all_regulation_ids},
            )
            session.execute(
                text("DELETE FROM studyreg.study_programs WHERE id = ANY(:program_ids)"),
                {"program_ids": [prog_1_id, prog_2_id]},
            )
            session.execute(
                text("DELETE FROM studyreg.institutions WHERE id = :inst_id"),
                {"inst_id": inst_id},
            )
            session.commit()
        engine.dispose()
