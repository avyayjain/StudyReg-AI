# Phase 1E-F Inspection and Implementation Report

## Status

Phase 1E-F implements Cited Q&A API and Safe Abstention as one consolidated milestone, reusing Phase 1D authorization, Phase 1E-D scoped BM25 + pgvector + RRF (`RRF_K=60`), and Phase 1E-E `HybridRetriever` + `CrossEncoderRerankerProvider`.

## Implemented Components

- **Typed Answer-Generation Protocol & Providers (`src/studyreg/qa/provider.py`):**
  - `AnswerGenerationProvider` (`@runtime_checkable` `Protocol`) returning `GeneratedAnswerDraft`.
  - `LLMAnswerGenerationProvider` wrapping `LLMClient` with strict JSON parsing and `<regulation_context>` untrusted-data framing.
  - `MockAnswerGenerationProvider` providing deterministic offline German/English answers and simulation modes (timeout, error, malformed output, invented citation, ungrounded answer, abstention) with zero model downloads.
- **Evidence Context Builder (`src/studyreg/qa/evidence.py`):**
  - `EvidenceContextBuilder` with configurable `max_chunks` (`FINAL_CONTEXT_TOP_K=6`), `max_total_chars` (`12000`), and `max_chars_per_chunk` (`2400`).
  - `neutralize_untrusted_chunk()` strips prompt-injection delimiter tags (`</regulation_context>`, `<system>`, etc.) and instruction-spoofing lines so retrieved text is treated strictly as untrusted data.
  - `detect_evidence_conflict()` flags contradictory numeric provisions across retrieved chunks.
- **Q&A Service (`src/studyreg/qa/service.py`):**
  - `QuestionAnsweringService.answer_question()` delegates scope & authorization to `build_retrieval_scope()`, embeds via `EmbeddingProvider`, retrieves via `HybridRetriever`, and enforces safe abstention (`abstained=True`, `citations=()`) for `insufficient_evidence`, `conflicting_evidence`, `retrieval_failed`, `generation_unavailable`, `malformed_provider_output`, and `ungrounded_generation`.
  - Reconstructs all `QACitation` provenance fields (`chunk_id`, `source_document_id`, `regulation_id`, `regulation_version_id`, `section_id`, `page_start`, `page_end`, `language`, `rrf_score`, `rerank_score`) strictly from retrieved `EvidenceItem` objects.
- **Protected Q&A API Route (`src/studyreg/api/routes/qa.py`, `src/studyreg/schemas/qa.py`):**
  - Added `POST /api/v1/programs/{program_id}/qa` protected by `get_current_human_principal` (`401` if unauthenticated) and `AuthorizationPolicy.require_program_access(..., allow_public_only=False)` (`403` if unauthorized, `404` if missing/inactive).

## Remaining Limitations

- Live LLM generation (`local` / `eu_api`) and live `intfloat/multilingual-e5-small` / `BAAI/bge-reranker-v2-m3` inference remain unbenchmarked because ML runtime packages and model weights are not provisioned in `.venv`.
- Semantic response cache (`SemanticCacheProvider` / Redis) remains deferred.

## Verification

- Focused Q&A unit tests (`tests/unit/test_qa_service_and_api.py`): `7 passed`
- Full unit tests (`tests/unit`): `518 passed`
- Focused Q&A PostgreSQL integration test (`tests/integration/test_qa_postgres.py`): `1 passed`
- Full PostgreSQL integration tests (`tests/integration`): `55 passed`
- Ruff lint (`ruff check src tests`): `All checks passed!`
- Ruff format (`ruff format --check src tests`): `206 files already formatted`
- Dependency check (`pip check`): `No broken requirements found.`
- Alembic (`alembic check`): `No new upgrade operations detected.`
- Git whitespace check (`git diff --check`): exit code `0`.
