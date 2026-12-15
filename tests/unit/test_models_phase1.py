"""Unit tests for Phase 1 ORM extensions (leases, upload_intents, FTS, HNSW, logs, feedback)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from studyreg.models import (
    Chunk,
    ChunkEmbedding,
    Feedback,
    FeedbackCategory,
    FeedbackRating,
    IngestionEvent,
    IngestionEventStatus,
    IngestionEventType,
    IngestionJob,
    ProcessingStatus,
    QueryLanguage,
    QueryLog,
    RetrievalMode,
    SourceDocument,
    UploadIntent,
    UploadIntentStatus,
)

pytestmark = pytest.mark.unit

VALID_SHA256 = "b" * 64


def test_phase1_enum_extensions_on_source_document_and_ingestion_event() -> None:
    """SourceDocument accepts 'degraded' and IngestionEvent accepts repair/reconciliation."""
    doc = SourceDocument(
        regulation_version_id=uuid.uuid4(),
        language="de",
        document_type="original",
        original_filename="PO_2022.pdf",
        storage_key="documents/v1/doc.pdf",
        sha256_checksum=VALID_SHA256,
        processing_status=ProcessingStatus.DEGRADED,
    )
    assert doc.processing_status == "degraded"

    reconciliation_evt = IngestionEvent(
        ingestion_job_id=uuid.uuid4(),
        event_type=IngestionEventType.RECONCILIATION,
        event_status=IngestionEventStatus.WARNING,
        message="Preview checksum mismatch detected.",
    )
    repair_evt = IngestionEvent(
        ingestion_job_id=uuid.uuid4(),
        event_type=IngestionEventType.PREVIEW_REPAIR,
        event_status=IngestionEventStatus.SUCCEEDED,
        message="Regenerated missing page previews.",
    )
    assert reconciliation_evt.event_type == "reconciliation"
    assert repair_evt.event_type == "preview_repair"


def test_ingestion_job_worker_lease_fields_and_validation() -> None:
    """IngestionJob supports nullable worker lease columns and validates worker_id."""
    legacy_job = IngestionJob(source_document_id=uuid.uuid4())
    assert legacy_job.worker_id is None
    assert legacy_job.heartbeat_at is None
    assert legacy_job.lease_expires_at is None

    now = datetime.now(UTC)
    leased_job = IngestionJob(
        source_document_id=uuid.uuid4(),
        status="processing",
        started_at=now,
        worker_id=" worker-node-01 ",
        heartbeat_at=now,
        lease_expires_at=now + timedelta(minutes=15),
    )
    assert leased_job.worker_id == "worker-node-01"
    assert "ix_ingestion_jobs_status_lease_expires" in {
        idx.name for idx in IngestionJob.__table__.indexes
    }

    with pytest.raises(ValueError, match="worker_id"):
        IngestionJob(source_document_id=uuid.uuid4(), worker_id="   ")

    with pytest.raises(ValueError, match="worker_id"):
        IngestionJob(source_document_id=uuid.uuid4(), worker_id="w" * 129)


def test_upload_intent_validation_and_pre_registration_decoupling() -> None:
    """UploadIntent validates keys/checksums/statuses and decouples from SourceDocument."""
    ver_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    expires = datetime.now(UTC) + timedelta(minutes=10)

    intent = UploadIntent(
        regulation_version_id=ver_id,
        source_document_id=doc_id,
        target_storage_key=f"documents/{ver_id}/{doc_id}.pdf",
        expected_sha256="A" * 64,
        worker_id="api-worker-1",
        lease_expires_at=expires,
    )
    assert intent.status == UploadIntentStatus.PROMOTING.value
    assert intent.expected_sha256 == "a" * 64
    assert intent.source_document_id == doc_id

    # source_document_id omits an FK to source_documents so Step 5 commits before Transaction A.
    fk_targets = {fk.target_fullname for fk in UploadIntent.__table__.foreign_keys}
    assert fk_targets == {"studyreg.regulation_versions.id"}

    with pytest.raises(ValueError):
        UploadIntent(
            regulation_version_id=ver_id,
            source_document_id=doc_id,
            target_storage_key="../escape.pdf",
            expected_sha256=VALID_SHA256,
            lease_expires_at=expires,
        )

    with pytest.raises(ValueError):
        UploadIntent(
            regulation_version_id=ver_id,
            source_document_id=doc_id,
            target_storage_key=r"C:\abs\doc.pdf",
            expected_sha256=VALID_SHA256,
            lease_expires_at=expires,
        )

    with pytest.raises(ValueError):
        UploadIntent(
            regulation_version_id=ver_id,
            source_document_id=doc_id,
            target_storage_key="documents/ok.pdf",
            expected_sha256="not-a-sha256",
            lease_expires_at=expires,
        )

    with pytest.raises(ValueError):
        UploadIntent(
            regulation_version_id=ver_id,
            source_document_id=doc_id,
            target_storage_key="documents/ok.pdf",
            expected_sha256=VALID_SHA256,
            status="bogus",
            lease_expires_at=expires,
        )


def test_query_log_scrubs_pii_and_enforces_telemetry_boundaries() -> None:
    """QueryLog deterministically scrubs PII and forbids raw prompts or document dumps."""
    raw_question = (
        "My email is max.mustermann@uni-example.de, Matrikelnummer: 1234567, "
        "phone +49 170 1234567. What does § 15 say?"
    )
    qlog = QueryLog(
        id=uuid.uuid4(),
        regulation_id=uuid.uuid4(),
        regulation_version_id=uuid.uuid4(),
        scrubbed_query_text=raw_question,
        detected_language=QueryLanguage.EN,
        answer_language=QueryLanguage.EN,
        retrieval_mode=RetrievalMode.HYBRID,
        retrieved_chunk_count=4,
        cited_chunk_count=2,
        retrieval_metadata={
            "top_chunk_ids": [str(uuid.uuid4())],
            "rrf_top_score": 0.032,
            "note": "Contact user@example.org",
        },
        abstained=False,
        llm_provider="local",
        llm_model="local-cpu-placeholder",
        embedding_model="intfloat/multilingual-e5-small",
        retrieval_latency_ms=45,
        generation_latency_ms=120,
        total_latency_ms=165,
    )

    assert "max.mustermann@uni-example.de" not in qlog.scrubbed_query_text
    assert "1234567" not in qlog.scrubbed_query_text
    assert "[REDACTED_EMAIL]" in qlog.scrubbed_query_text
    assert "[REDACTED_PHONE]" in qlog.scrubbed_query_text
    assert "[REDACTED_STUDENT_ID]" in qlog.scrubbed_query_text
    assert "§ 15" in qlog.scrubbed_query_text
    assert "user@example.org" not in str(qlog.retrieval_metadata)
    assert "scrubbed_query_text" not in repr(qlog)
    assert "[REDACTED_EMAIL]" not in repr(qlog)

    with pytest.raises(ValueError, match="abstention_reason"):
        QueryLog(
            scrubbed_query_text="When do I register?",
            detected_language="en",
            answer_language="en",
            abstained=True,
            total_latency_ms=20,
        )

    with pytest.raises(ValueError, match="disallowed raw key"):
        QueryLog(
            scrubbed_query_text="When do I register?",
            detected_language="en",
            answer_language="en",
            retrieval_metadata={"prompt": "full hidden system prompt"},
            total_latency_ms=20,
        )

    with pytest.raises(ValueError, match="total_latency_ms"):
        QueryLog(
            scrubbed_query_text="When do I register?",
            detected_language="en",
            answer_language="en",
            total_latency_ms=-1,
        )


def test_feedback_scrubs_pii_and_enforces_bounds() -> None:
    """Feedback scrubs PII from optional comments, bounds length <= 1000, and validates enums."""
    fb = Feedback(
        id=uuid.uuid4(),
        query_id=uuid.uuid4(),
        rating=FeedbackRating.UNHELPFUL,
        category=FeedbackCategory.WRONG_CITATION,
        scrubbed_comment="Please reply to anna@example.org or IBAN DE89370400440532013000.",
    )
    assert fb.rating == "unhelpful"
    assert fb.category == "wrong_citation"
    assert fb.scrubbed_comment is not None
    assert "anna@example.org" not in fb.scrubbed_comment
    assert "DE89370400440532013000" not in fb.scrubbed_comment
    assert "[REDACTED_EMAIL]" in fb.scrubbed_comment
    assert "[REDACTED_IBAN]" in fb.scrubbed_comment
    assert "[REDACTED_EMAIL]" not in repr(fb)

    blank_fb = Feedback(
        query_id=uuid.uuid4(),
        rating=FeedbackRating.HELPFUL,
        category=FeedbackCategory.ACCURATE,
        scrubbed_comment="   ",
    )
    assert blank_fb.scrubbed_comment is None

    near_limit_comment = ("a" * 990) + " x@y.de"
    bounded_fb = Feedback(
        query_id=uuid.uuid4(),
        rating=FeedbackRating.HELPFUL,
        category=FeedbackCategory.OTHER,
        scrubbed_comment=near_limit_comment,
    )
    assert bounded_fb.scrubbed_comment is not None
    assert len(bounded_fb.scrubbed_comment) <= 1000
    assert "x@y.de" not in bounded_fb.scrubbed_comment

    with pytest.raises(ValueError, match="maximum length"):
        Feedback(
            query_id=uuid.uuid4(),
            rating="helpful",
            category="accurate",
            scrubbed_comment="x" * 1001,
        )

    with pytest.raises(ValueError):
        Feedback(
            query_id=uuid.uuid4(),
            rating="invalid",
            category="accurate",
        )


def test_chunks_and_chunk_embeddings_compile_fts_gin_and_hnsw_ddl() -> None:
    """Chunk emits bilingual generated TSVECTOR+GIN DDL; ChunkEmbedding emits HNSW cosine DDL."""
    dialect = postgresql.dialect()

    chunks_ddl = str(CreateTable(Chunk.__table__).compile(dialect=dialect))
    assert "search_vector_de TSVECTOR GENERATED ALWAYS AS" in chunks_ddl
    assert "to_tsvector('german'::regconfig, content)" in chunks_ddl
    assert "search_vector_en TSVECTOR GENERATED ALWAYS AS" in chunks_ddl
    assert "to_tsvector('english'::regconfig, content)" in chunks_ddl

    chunk_idx_ddl = {
        idx.name: str(CreateIndex(idx).compile(dialect=dialect))
        for idx in Chunk.__table__.indexes
        if idx.name
    }
    assert "USING gin (search_vector_de)" in chunk_idx_ddl["ix_chunks_search_vector_de"]
    assert "USING gin (search_vector_en)" in chunk_idx_ddl["ix_chunks_search_vector_en"]

    emb_idx_ddl = {
        idx.name: str(CreateIndex(idx).compile(dialect=dialect))
        for idx in ChunkEmbedding.__table__.indexes
        if idx.name
    }
    hnsw_ddl = emb_idx_ddl["ix_chunk_embeddings_embedding_hnsw_cosine"]
    assert "USING hnsw (embedding vector_cosine_ops)" in hnsw_ddl
    assert "m = 16" in hnsw_ddl
    assert "ef_construction = 64" in hnsw_ddl
