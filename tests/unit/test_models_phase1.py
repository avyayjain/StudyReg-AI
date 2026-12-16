"""Unit tests for Phase 1 ORM extensions (leases, upload_intents, FTS, HNSW, logs, feedback)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import ForeignKeyConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from studyreg.models import (
    DEFAULT_EMBEDDING_DIMENSIONS,
    HNSW_BENCHMARK_CANDIDATE,
    LEASED_UPLOAD_INTENT_STATUSES,
    UNLEASED_UPLOAD_INTENT_STATUSES,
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
    Regulation,
    RegulationVersion,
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


def test_upload_intent_validation_lease_rules_and_pre_registration_decoupling() -> None:
    """UploadIntent enforces per-status lease rules and keeps SourceDocument decoupled."""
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

    # Transition to released/terminal unleased states clears worker_id & lease_expires_at cleanly.
    for unleased_status in sorted(UNLEASED_UPLOAD_INTENT_STATUSES):
        unleased_intent = UploadIntent(
            regulation_version_id=ver_id,
            source_document_id=uuid.uuid4(),
            target_storage_key=f"documents/{ver_id}/{unleased_status}.pdf",
            expected_sha256=VALID_SHA256,
            status=unleased_status,
            worker_id=None,
            lease_expires_at=None,
        )
        assert unleased_intent.status == unleased_status

    for leased_status in sorted(LEASED_UPLOAD_INTENT_STATUSES):
        leased_intent = UploadIntent(
            regulation_version_id=ver_id,
            source_document_id=uuid.uuid4(),
            target_storage_key=f"documents/{ver_id}/{leased_status}.pdf",
            expected_sha256=VALID_SHA256,
            status=leased_status,
            worker_id="worker-active-1",
            lease_expires_at=expires,
        )
        assert leased_intent.status == leased_status

    # Active leased states must reject missing worker_id, missing lease, or both.
    for active_status in sorted(LEASED_UPLOAD_INTENT_STATUSES):
        for bad_worker, bad_lease in [(None, expires), ("worker-1", None), (None, None)]:
            with pytest.raises(ValueError):
                UploadIntent(
                    regulation_version_id=ver_id,
                    source_document_id=doc_id,
                    target_storage_key="documents/ok.pdf",
                    expected_sha256=VALID_SHA256,
                    status=active_status,
                    worker_id=bad_worker,
                    lease_expires_at=bad_lease,
                )

    # Terminal/released states must reject any attached worker_id or lease_expires_at.
    for terminal_status in sorted(UNLEASED_UPLOAD_INTENT_STATUSES):
        for bad_worker, bad_lease in [("worker-1", expires), (None, expires), ("worker-1", None)]:
            with pytest.raises(ValueError):
                UploadIntent(
                    regulation_version_id=ver_id,
                    source_document_id=doc_id,
                    target_storage_key="documents/ok.pdf",
                    expected_sha256=VALID_SHA256,
                    status=terminal_status,
                    worker_id=bad_worker,
                    lease_expires_at=bad_lease,
                )

    # source_document_id omits an FK to source_documents so Step 5 commits before Transaction A.
    fk_targets = {fk.target_fullname for fk in UploadIntent.__table__.foreign_keys}
    assert fk_targets == {"studyreg.regulation_versions.id"}

    with pytest.raises(ValueError):
        UploadIntent(
            regulation_version_id=ver_id,
            source_document_id=doc_id,
            target_storage_key="../escape.pdf",
            expected_sha256=VALID_SHA256,
            worker_id="worker-1",
            lease_expires_at=expires,
        )

    with pytest.raises(ValueError):
        UploadIntent(
            regulation_version_id=ver_id,
            source_document_id=doc_id,
            target_storage_key=r"C:\abs\doc.pdf",
            expected_sha256=VALID_SHA256,
            worker_id="worker-1",
            lease_expires_at=expires,
        )

    with pytest.raises(ValueError):
        UploadIntent(
            regulation_version_id=ver_id,
            source_document_id=doc_id,
            target_storage_key="documents/ok.pdf",
            expected_sha256="not-a-sha256",
            worker_id="worker-1",
            lease_expires_at=expires,
        )

    with pytest.raises(ValueError):
        UploadIntent(
            regulation_version_id=ver_id,
            source_document_id=doc_id,
            target_storage_key="documents/ok.pdf",
            expected_sha256=VALID_SHA256,
            status="bogus",
            worker_id="worker-1",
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


def test_query_log_regulation_version_consistency_rules() -> None:
    """QueryLog allows (None, None)/(reg, None)/matching pair and rejects mismatches."""
    institution_id = uuid.uuid4()
    reg1 = Regulation(id=uuid.uuid4(), institution_id=institution_id, title="Reg 1")
    reg2 = Regulation(id=uuid.uuid4(), institution_id=institution_id, title="Reg 2")
    ver1 = RegulationVersion(
        id=uuid.uuid4(),
        regulation_id=reg1.id,
        version_label="2024",
        valid_from=date(2024, 1, 1),
    )
    ver2 = RegulationVersion(
        id=uuid.uuid4(),
        regulation_id=reg2.id,
        version_label="2024",
        valid_from=date(2024, 1, 1),
    )

    unscoped = QueryLog(
        scrubbed_query_text="General question",
        detected_language="en",
        answer_language="en",
        total_latency_ms=10,
    )
    assert unscoped.regulation_id is None
    assert unscoped.regulation_version_id is None

    reg_only = QueryLog(
        regulation_id=reg1.id,
        scrubbed_query_text="Scoped to regulation",
        detected_language="en",
        answer_language="en",
        total_latency_ms=10,
    )
    assert reg_only.regulation_id == reg1.id
    assert reg_only.regulation_version_id is None

    auto_filled = QueryLog(
        regulation_version=ver1,
        scrubbed_query_text="Scoped via version relationship",
        detected_language="en",
        answer_language="en",
        total_latency_ms=10,
    )
    assert auto_filled.regulation_id == reg1.id

    with pytest.raises(ValueError, match="regulation_id is required"):
        QueryLog(
            regulation_version_id=ver1.id,
            scrubbed_query_text="Missing regulation_id with raw version_id",
            detected_language="en",
            answer_language="en",
            total_latency_ms=10,
        )

    with pytest.raises(ValueError, match="same regulation"):
        QueryLog(
            regulation_id=reg1.id,
            regulation_version=ver2,
            scrubbed_query_text="Mismatched regulation vs version",
            detected_language="en",
            answer_language="en",
            total_latency_ms=10,
        )

    fk_names = {
        c.name for c in QueryLog.__table__.constraints if isinstance(c, ForeignKeyConstraint)
    }
    assert "fk_query_logs_version_same_regulation" in fk_names


def test_chunks_fts_gin_and_chunk_embedding_benchmark_candidate_ddl() -> None:
    """Chunk emits bilingual TSVECTOR+GIN DDL; ChunkEmbedding defers HNSW index."""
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

    emb_ddl = str(CreateTable(ChunkEmbedding.__table__).compile(dialect=dialect))
    assert f"VECTOR({DEFAULT_EMBEDDING_DIMENSIONS})" in emb_ddl
    for idx in ChunkEmbedding.__table__.indexes:
        assert idx.dialect_options.get("postgresql", {}).get("using") not in {"hnsw", "ivfflat"}

    assert HNSW_BENCHMARK_CANDIDATE["method"] == "hnsw"
    assert HNSW_BENCHMARK_CANDIDATE["opclass"] == "vector_cosine_ops"
    assert HNSW_BENCHMARK_CANDIDATE["with"] == {"m": 16, "ef_construction": 64}
