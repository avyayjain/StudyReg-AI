# Phase 1E-E Inspection and Implementation Report

## Status

Phase 1E-E implements multilingual cross-encoder reranking and five-stage hybrid retrieval orchestration (`HybridRetriever`) over the completed Phase 1E-D BM25, pgvector, `RetrievalScope`, and RRF (`RRF_K=60`) primitives.

## Implemented Decisions

- **Typed Protocols & Immutable Schemas (`src/studyreg/retrieval/base.py`, `src/studyreg/retrieval/schemas.py`):**
  - Added `@runtime_checkable` `CrossEncoderRerankerProvider` and `RetrieverProvider` protocols.
  - Added frozen `RerankedCandidate` and `HybridRetrievalResult` schemas with explicit `reranked`, `fallback_reason`, `reranker_provider`, `reranker_model`, and stage candidate count telemetry.
- **Provenance & Output Validation (`src/studyreg/retrieval/rerank/base.py`):**
  - `validate_and_reconstruct_reranked()` validates output type, length (`<= min(top_k, len(candidates))`), `chunk_id` membership, duplicate rejection, and finite numeric `rerank_score` values, and reconstructs every returned `RerankedCandidate` strictly from the original `HybridCandidate` object.
- **Adapters (`src/studyreg/retrieval/rerank/`):**
  - `MockCrossEncoderReranker`: Deterministic offline bilingual scoring adapter with fault/timeout/malformed-output simulation hooks for testing without model downloads.
  - `LocalCrossEncoderReranker`: Lazy, CPU-first (`device="cpu"`), strictly local (`local_files_only=True`) `CrossEncoder` adapter (`BAAI/bge-reranker-v2-m3`) using `importlib.import_module("sentence_transformers")`. Uses a single-worker `ThreadPoolExecutor` + non-blocking `Semaphore` gate.
- **Timeout Semantics & Bounded Work:**
  - `Future.result(timeout=...)` bounds how long the calling thread waits for reranker inference and does **not** forcibly terminate an already-running C++/PyTorch inference call. Non-blocking semaphore gates (`_inflight_gate` / `_rerank_gate`) fail fast when a prior timed-out call is still occupying the worker slot, preventing unbounded background inference work.
- **Hybrid Orchestration & Deterministic RRF Fallback (`src/studyreg/retrieval/hybrid.py`):**
  - `HybridRetriever` runs BM25 (`BM25_TOP_K=30`), pgvector (`VECTOR_TOP_K=30`), RRF (`RRF_K=60`), slices top `RERANK_CANDIDATE_LIMIT=25` candidates, invokes `CrossEncoderRerankerProvider`, and returns top `FINAL_CONTEXT_TOP_K=6`.
  - On disabled reranker, missing runtime/model, exception, timeout, or malformed output, emits sanitized `WARNING` telemetry and returns deterministic RRF rankings (`reranked=False`, `rerank_score=None`).
- **Configuration (`src/studyreg/config/settings.py`, `src/studyreg/retrieval/factory.py`):**
  - Added `RERANKER_PROVIDER` (`local`/`mock`/`disabled`; `mock` prohibited in `production`), `RERANKER_MODEL` (`BAAI/bge-reranker-v2-m3`), `RERANKER_DEVICE` (`cpu`), `RERANK_CANDIDATE_LIMIT` (`25`, max `40`), `FINAL_CONTEXT_TOP_K` (`6`, max `20`), `RERANKER_TIMEOUT_SECONDS` (`2.0`), and `RERANKER_BATCH_SIZE` (`8`, max `32`), while preserving `RRF_K=60`.

## Remaining Limitations

- `torch`, `transformers`, `sentence_transformers`, `onnxruntime`, and `numpy` are not installed in the existing `.venv`, and no local `BAAI/bge-reranker-v2-m3` weights are downloaded; live local cross-encoder inference remains unbenchmarked until the ML runtime and local weights are provisioned.
- Semantic response cache (`SemanticCacheProvider` / Redis) and HNSW vector indexing remain deferred.

## Verification

- Focused reranker, retrieval, and configuration unit tests (`tests/unit/test_reranker_and_hybrid.py`, `tests/unit/test_retrieval.py`, `tests/unit/test_config.py`): `96 passed`
- Full unit tests (`tests/unit`): `511 passed`
- Focused PostgreSQL integration tests (`tests/integration/test_retrieval_postgres.py`): `2 passed`
- Full PostgreSQL integration tests (`tests/integration`): `54 passed`
- Ruff lint (`ruff check src tests`): `All checks passed!`
- Ruff format (`ruff format --check src tests`): `197 files already formatted`
- Dependency check (`pip check`): `No broken requirements found.`
- Alembic (`alembic check`): `No new upgrade operations detected.`
- Git whitespace check (`git diff --check`): exit code `0`.
