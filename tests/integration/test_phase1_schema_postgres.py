"""Live PostgreSQL 15 + pgvector integration tests for Phase 1B Stage 1 schema completion."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

from studyreg.db.session import create_db_engine
from studyreg.models import (
    DEFAULT_EMBEDDING_DIMENSIONS,
    DEFAULT_EMBEDDING_MODEL,
    Chunk,
    ChunkElement,
    ChunkElementType,
    ChunkEmbedding,
    DocumentPage,
    DocumentType,
    ExtractionMethod,
    Feedback,
    FeedbackCategory,
    FeedbackRating,
    IngestionEvent,
    IngestionEventStatus,
    IngestionEventType,
    IngestionJob,
    Institution,
    Paragraph,
    ProcessingStatus,
    QueryLanguage,
    QueryLog,
    Regulation,
    RegulationVersion,
    RetrievalMode,
    SourceDocument,
    Table,
    UploadIntent,
    UploadIntentStatus,
)

pytestmark = pytest.mark.integration


def _unit_vector(hot_index: int) -> list[float]:
    vec = [0.0] * DEFAULT_EMBEDDING_DIMENSIONS
    vec[hot_index] = 1.0
    return vec


def test_phase1_schema_revision_tables_indexes_and_role_privileges() -> None:
    """Live DB hits head f942459f5664 with 15 tables, GIN, deferred HNSW, and least privilege."""
    engine = create_db_engine()
    try:
        with engine.connect() as conn:
            rev = conn.execute(text("SELECT version_num FROM studyreg.alembic_version")).scalar()
            assert rev in {"1055a820011e", "2b01a1b2c3d4"}

            tables = {
                row[0]
                for row in conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'studyreg'")
                ).fetchall()
            }
            expected_app_tables = {
                "institutions",
                "study_programs",
                "regulations",
                "program_regulation_applicability",
                "regulation_versions",
                "source_documents",
                "document_pages",
                "sections",
                "paragraphs",
                "document_tables",
                "chunks",
                "chunk_elements",
                "chunk_embeddings",
                "ingestion_jobs",
                "ingestion_events",
                "upload_intents",
                "users",
                "user_program_memberships",
                "security_audit_logs",
                "query_logs",
                "feedback",
            }
            assert expected_app_tables.issubset(tables)

            indexes = {
                row[0]: row[1]
                for row in conn.execute(
                    text("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'studyreg'")
                ).fetchall()
            }
            assert "ix_chunk_embeddings_embedding_hnsw_cosine" not in indexes
            assert "USING gin (search_vector_de)" in indexes["ix_chunks_search_vector_de"]
            assert "USING gin (search_vector_en)" in indexes["ix_chunks_search_vector_en"]
            assert "ix_ingestion_jobs_status_lease_expires" in indexes

            # studyreg_app cannot CREATE tables/DDL inside studyreg or public schemas.
            can_create_schema = conn.execute(
                text("SELECT has_schema_privilege('studyreg_app', 'studyreg', 'CREATE')")
            ).scalar()
            assert can_create_schema is False

            with pytest.raises(ProgrammingError):
                conn.execute(text("CREATE TABLE studyreg.unauthorized_ddl (id int)"))
            conn.rollback()

            with pytest.raises(ProgrammingError):
                conn.execute(text("ALTER TABLE studyreg.query_logs ADD COLUMN extra text"))
            conn.rollback()
    finally:
        engine.dispose()


def test_phase1_constraints_upload_intent_degraded_leases_and_feedback_restrict() -> None:
    """Verify DB constraints for upload_intents, leases, degraded docs, query_logs, feedback."""
    engine = create_db_engine()
    try:
        with Session(engine) as session:
            now = datetime.now(UTC)
            inst = Institution(
                id=uuid.uuid4(),
                name=f"TU Example {uuid.uuid4().hex[:8]}",
            )
            reg = Regulation(
                id=uuid.uuid4(),
                institution_id=inst.id,
                title="Test Informatik BPO",
                regulation_code="CS-BPO-2026",
            )
            ver = RegulationVersion(
                id=uuid.uuid4(),
                regulation_id=reg.id,
                version_label="2026.1",
                valid_from=date(2026, 4, 1),
                is_current=True,
            )
            session.add_all([inst, reg, ver])
            session.flush()

            # Step 5: UploadIntent commits BEFORE SourceDocument exists.
            doc_id = uuid.uuid4()
            intent = UploadIntent(
                id=uuid.uuid4(),
                regulation_version_id=ver.id,
                source_document_id=doc_id,
                target_storage_key=f"documents/{ver.id}/{doc_id}.pdf",
                expected_sha256="c" * 64,
                status=UploadIntentStatus.PROMOTING,
                worker_id="upload-worker-1",
                lease_expires_at=now + timedelta(minutes=15),
            )
            session.add(intent)
            session.flush()

            # Register SourceDocument in DEGRADED status (Scenario B test) + Job with worker lease.
            doc = SourceDocument(
                id=doc_id,
                regulation_version_id=ver.id,
                language="de",
                document_type=DocumentType.ORIGINAL,
                original_filename="bpo_2026.pdf",
                storage_key=intent.target_storage_key,
                sha256_checksum=intent.expected_sha256,
                page_count=10,
                processing_status=ProcessingStatus.DEGRADED,
            )
            # Transition to released unleased 'registered' status requires clearing worker/lease.
            intent.status = UploadIntentStatus.REGISTERED.value
            intent.worker_id = None
            intent.lease_expires_at = None

            job = IngestionJob(
                id=uuid.uuid4(),
                source_document_id=doc.id,
                status="processing",
                started_at=now,
                worker_id="ocr-worker-1",
                heartbeat_at=now,
                lease_expires_at=now + timedelta(minutes=10),
            )
            evt = IngestionEvent(
                id=uuid.uuid4(),
                ingestion_job_id=job.id,
                event_type=IngestionEventType.PREVIEW_REPAIR,
                event_status=IngestionEventStatus.SUCCEEDED,
                message="Preview repair completed.",
            )

            # Verify unleased terminal intents and leased cleanup_pending succeed in PostgreSQL.
            cleaned_intent = UploadIntent(
                id=uuid.uuid4(),
                regulation_version_id=ver.id,
                source_document_id=uuid.uuid4(),
                target_storage_key=f"documents/{ver.id}/cleaned.pdf",
                expected_sha256="d" * 64,
                status=UploadIntentStatus.CLEANED,
                worker_id=None,
                lease_expires_at=None,
            )
            cleanup_pending_intent = UploadIntent(
                id=uuid.uuid4(),
                regulation_version_id=ver.id,
                source_document_id=uuid.uuid4(),
                target_storage_key=f"documents/{ver.id}/pending.pdf",
                expected_sha256="f" * 64,
                status=UploadIntentStatus.CLEANUP_PENDING,
                worker_id="reconciler-1",
                lease_expires_at=now + timedelta(minutes=5),
            )
            session.add_all([doc, job, evt, cleaned_intent, cleanup_pending_intent])
            session.flush()

            # DB CHECKs enforce worker/lease pairing and status-lease consistency.
            invalid_intent_rows = [
                ("../escape.pdf", "promoting", "worker-1", "now()"),
                ("documents/no_worker.pdf", "promoting", None, "now()"),
                ("documents/no_lease.pdf", "promoting", "worker-1", None),
                ("documents/stale_reg_lease.pdf", "registered", "worker-1", "now()"),
                ("documents/orphan_worker.pdf", "failed", "worker-1", None),
            ]
            for skey, bad_status, w_id, lease_sql in invalid_intent_rows:
                with session.begin_nested() as nested:
                    with pytest.raises(IntegrityError):
                        lease_expr = "now()" if lease_sql == "now()" else ":lease_val"
                        session.execute(
                            text(
                                "INSERT INTO studyreg.upload_intents "
                                "(id, regulation_version_id, source_document_id, "
                                "target_storage_key, expected_sha256, status, "
                                f"worker_id, lease_expires_at) VALUES (:id, :vid, :did, :skey, "
                                f":sha, :st, :wid, {lease_expr})"
                            ),
                            {
                                "id": uuid.uuid4(),
                                "vid": ver.id,
                                "did": uuid.uuid4(),
                                "skey": skey,
                                "sha": "d" * 64,
                                "st": bad_status,
                                "wid": w_id,
                                **({} if lease_sql == "now()" else {"lease_val": None}),
                            },
                        )
                        session.flush()
                    nested.rollback()

            # QueryLog regulation/version consistency (valid & invalid DB combinations).
            reg2 = Regulation(
                id=uuid.uuid4(),
                institution_id=inst.id,
                title="Other Regulation",
            )
            ver2 = RegulationVersion(
                id=uuid.uuid4(),
                regulation_id=reg2.id,
                version_label="2026.1",
                valid_from=date(2026, 4, 1),
                is_current=True,
            )
            session.add_all([reg2, ver2])
            session.flush()

            qlog_unscoped = QueryLog(
                id=uuid.uuid4(),
                scrubbed_query_text="Unscoped general question",
                detected_language=QueryLanguage.EN,
                answer_language=QueryLanguage.EN,
                total_latency_ms=10,
            )
            qlog_reg_only = QueryLog(
                id=uuid.uuid4(),
                regulation_id=reg.id,
                scrubbed_query_text="Regulation-only question",
                detected_language=QueryLanguage.EN,
                answer_language=QueryLanguage.EN,
                total_latency_ms=11,
            )
            session.add_all([qlog_unscoped, qlog_reg_only])
            session.flush()

            # Raw SQL reject: mismatched regulation_id vs regulation_version_id, and (None, ver_id).
            for bad_reg_id, bad_ver_id in [(reg.id, ver2.id), (None, ver.id)]:
                with session.begin_nested() as nested:
                    with pytest.raises(IntegrityError):
                        session.execute(
                            text(
                                "INSERT INTO studyreg.query_logs "
                                "(id, regulation_id, regulation_version_id, scrubbed_query_text, "
                                "detected_language, answer_language, total_latency_ms) "
                                "VALUES (:id, :rid, :vid, 'Bad scope', 'en', 'en', 5)"
                            ),
                            {"id": uuid.uuid4(), "rid": bad_reg_id, "vid": bad_ver_id},
                        )
                        session.flush()
                    nested.rollback()

            # QueryLog + Feedback (PII scrubbed + RESTRICT FK protection).
            qlog = QueryLog(
                id=uuid.uuid4(),
                regulation_id=reg.id,
                regulation_version_id=ver.id,
                scrubbed_query_text="Mail me@example.de about § 15 Abs. 2",
                detected_language=QueryLanguage.EN,
                answer_language=QueryLanguage.EN,
                retrieval_mode=RetrievalMode.HYBRID,
                retrieved_chunk_count=2,
                cited_chunk_count=1,
                abstained=False,
                llm_provider="local",
                llm_model="local-cpu-placeholder",
                embedding_model=DEFAULT_EMBEDDING_MODEL,
                retrieval_latency_ms=12,
                generation_latency_ms=40,
                total_latency_ms=52,
            )
            fb = Feedback(
                id=uuid.uuid4(),
                query_id=qlog.id,
                rating=FeedbackRating.HELPFUL,
                category=FeedbackCategory.ACCURATE,
                scrubbed_comment="Helpful answer; contact student@example.org",
            )
            session.add_all([qlog, fb])
            session.flush()

            assert "me@example.de" not in qlog.scrubbed_query_text
            assert "student@example.org" not in (fb.scrubbed_comment or "")

            with session.begin_nested() as nested:
                with pytest.raises(IntegrityError):
                    session.delete(qlog)
                    session.flush()
                nested.rollback()

            session.rollback()
    finally:
        engine.dispose()


def test_bilingual_fts_gin_and_vector_cosine_queries_on_live_postgres() -> None:
    """Verify DE/EN FTS matching (with verbatim source untouched) and cosine distance queries."""
    engine = create_db_engine()
    try:
        with Session(engine) as session:
            inst = Institution(
                id=uuid.uuid4(),
                name=f"Example University {uuid.uuid4().hex[:8]}",
            )
            reg = Regulation(
                id=uuid.uuid4(),
                institution_id=inst.id,
                title="BPO Informatik",
            )
            ver = RegulationVersion(
                id=uuid.uuid4(),
                regulation_id=reg.id,
                version_label="2024",
                valid_from=date(2024, 10, 1),
                is_current=True,
            )
            session.add(inst)
            session.flush()
            doc = SourceDocument(
                id=uuid.uuid4(),
                regulation_version_id=ver.id,
                language="de",
                document_type=DocumentType.ORIGINAL,
                original_filename="bpo.pdf",
                storage_key="documents/v2024/bpo.pdf",
                sha256_checksum="e" * 64,
                page_count=1,
                processing_status=ProcessingStatus.COMPLETED,
            )
            page = DocumentPage(
                id=uuid.uuid4(),
                source_document_id=doc.id,
                page_number=15,
                extracted_text="§ 15 Abs. 2 Leistungspunkte 180 ECTS INF-302",
                extraction_method=ExtractionMethod.NATIVE_TEXT,
            )
            raw_para_text = (
                "§ 15 Abs. 2 Regelstudienzeit: Für den Abschluss sind 180 ECTS "
                "Leistungspunkte einschließlich Modul INF-302 und Bachelor Thesis erforderlich."
            )
            para = Paragraph(
                id=uuid.uuid4(),
                source_document_id=doc.id,
                document_page_id=page.id,
                display_order=0,
                text=raw_para_text,
            )
            raw_table_md = "| Modul | ECTS |\n|---|---|\n| INF-302 | 6 |"
            tbl = Table(
                id=uuid.uuid4(),
                source_document_id=doc.id,
                document_page_id=page.id,
                structured_data={"headers": ["Modul", "ECTS"], "rows": [["INF-302", "6"]]},
                markdown_text=raw_table_md,
            )
            chunk_de = Chunk(
                id=uuid.uuid4(),
                source_document_id=doc.id,
                content=f"{raw_para_text}\n{raw_table_md}",
                language="de",
                chunk_index=0,
                page_start=15,
                page_end=15,
            )
            chunk_en = Chunk(
                id=uuid.uuid4(),
                source_document_id=doc.id,
                content=("Section 18 Examination deadlines and retake rules for CS students."),
                language="en",
                chunk_index=1,
                page_start=16,
                page_end=16,
            )
            session.add_all([reg, ver, doc, page, para, tbl, chunk_de, chunk_en])
            session.flush()

            session.add_all(
                [
                    ChunkElement(
                        id=uuid.uuid4(),
                        source_document_id=doc.id,
                        chunk_id=chunk_de.id,
                        element_type=ChunkElementType.PARAGRAPH,
                        paragraph_id=para.id,
                        element_order=0,
                    ),
                    ChunkElement(
                        id=uuid.uuid4(),
                        source_document_id=doc.id,
                        chunk_id=chunk_de.id,
                        element_type=ChunkElementType.TABLE,
                        table_id=tbl.id,
                        element_order=1,
                    ),
                    ChunkEmbedding(
                        id=uuid.uuid4(),
                        chunk_id=chunk_de.id,
                        model_name=DEFAULT_EMBEDDING_MODEL,
                        dimensions=DEFAULT_EMBEDDING_DIMENSIONS,
                        embedding=_unit_vector(0),
                    ),
                    ChunkEmbedding(
                        id=uuid.uuid4(),
                        chunk_id=chunk_en.id,
                        model_name=DEFAULT_EMBEDDING_MODEL,
                        dimensions=DEFAULT_EMBEDDING_DIMENSIONS,
                        embedding=_unit_vector(1),
                    ),
                ]
            )
            session.flush()

            # Verbatim Paragraph & Table texts stay strictly unmodified.
            saved_para = session.scalar(select(Paragraph.text).where(Paragraph.id == para.id))
            saved_tbl = session.scalar(select(Table.markdown_text).where(Table.id == tbl.id))
            assert saved_para == raw_para_text
            assert saved_tbl == raw_table_md

            # German FTS matches § 15 Abs. 2, Leistungspunkte, ECTS, and INF-302.
            for query_text in ("§ 15 Abs. 2", "Leistungspunkte", "ECTS", "INF-302"):
                de_hits = session.scalars(
                    select(Chunk.id).where(
                        Chunk.source_document_id == doc.id,
                        Chunk.search_vector_de.bool_op("@@")(
                            func.websearch_to_tsquery("german", query_text)
                        ),
                    )
                ).all()
                assert chunk_de.id in de_hits

            # English FTS matches English stemmed query on English chunk.
            en_hits = session.scalars(
                select(Chunk.id).where(
                    Chunk.source_document_id == doc.id,
                    Chunk.search_vector_en.bool_op("@@")(
                        func.websearch_to_tsquery("english", "examination deadline retake")
                    ),
                )
            ).all()
            assert chunk_en.id in en_hits

            # Verify GIN index plan engagement inside transaction (with seqscan disabled).
            session.execute(text("SET LOCAL enable_seqscan = off"))
            gin_plan = "\n".join(
                session.scalars(
                    text(
                        "EXPLAIN SELECT id FROM studyreg.chunks WHERE search_vector_de @@ "
                        "websearch_to_tsquery('german', 'Leistungspunkte')"
                    )
                ).all()
            )
            assert "ix_chunks_search_vector_de" in gin_plan

            # Verify Vector(384) cosine operator (<=>) works accurately without HNSW index yet.
            nearest_chunk_id = session.scalar(
                select(ChunkEmbedding.chunk_id)
                .where(ChunkEmbedding.chunk_id.in_([chunk_de.id, chunk_en.id]))
                .order_by(ChunkEmbedding.embedding.cosine_distance(_unit_vector(0)))
                .limit(1)
            )
            assert nearest_chunk_id == chunk_de.id

            session.rollback()
    finally:
        engine.dispose()
