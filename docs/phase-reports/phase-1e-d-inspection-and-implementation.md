# Phase 1E-D Inspection and Implementation Report

## Status

Phase 1E-D implements scoped application BM25 (with an in-process scoped BM25 index LRU cache), pgvector cosine retrieval and reciprocal rank fusion. It does not implement cross-encoder reranking or the deferred semantic response cache.

## Implemented decisions

- `LexicalBM25RetrieverProvider` is a typed port implemented by `ScopedPythonBM25Retriever`.
- BM25 uses deterministic cross-platform tokenization and Okapi BM25 $k_1=1.5$, $b=0.75$.
- BM25 indexes are partitioned by the retrieval scope key, including program, institution, version, visibility and effective corpus fingerprint.
- `VectorRetrieverProvider` is implemented by `PgvectorRetriever` over `ChunkEmbedding.embedding Vector(384)`.
- Vector retrieval reuses the existing `EmbeddingProvider` contract and requires exact 384-dimensional finite query vectors.
- Reciprocal rank fusion uses `RRF_K=60` and rank-only scoring.
- Scope construction reuses `AuthorizationPolicy`, active membership and active institution/program checks.
- SQL pre-filters enforce applicability, visibility, current or explicit versions and source-document eligibility before ranking.

## Blocks and deferred work

- A real multilingual E5 model is not locally available, so real vector embeddings remain blocked.
- The parser and real PDF adapter remain licensing/runtime blocked.
- Cross-encoder reranking remains deferred.
- Semantic response cache (`SemanticCacheProvider` / Redis semantic cache) remains deferred; only the in-process scoped BM25 index cache is implemented.
- No migration or HNSW index is introduced.

## Review Corrections Applied

- Included `effective_on` in `RetrievalScope.cache_scope_key()` so BM25 cache keys partition by applicability date.
- Added chunk-tuple verification (`index.chunks != current_chunks`) and deterministic `Chunk.id` ordering in `ScopedPythonBM25Retriever.search()` so cached indexes are never reused across changed applicability dates or modified corpus contents.
- Enforced the fixed ADR 0006 value `60` in both `Settings.RRF_K` (`ge=60, le=60`) and `reciprocal_rank_fusion()` (`rrf_k` must be integer `60`, rejecting `0`, `1`, `59`, `61`, floats, and booleans).
- Normalized whitespace between `§` and numeric section identifiers (`§\s+(\d+)` -> `§\1`) and word-abbreviation-digit boundaries (`([A-Za-zÀ-ÖØ-öø-ÿ]+)\.(\d+)` -> `\1. \2`) in `ScopedPythonBM25Retriever` (`tokenize()`) while keeping ordinary text tokenization and BM25 scoring unchanged.
- Added unit tests for `§14`, `§ 14`, `§ 14 Abs. 2`, and `§14 Abs.2` cross-format normalization and retrieval, a negative test ensuring section `14` does not match section `140`, `RetrievalScope.cache_scope_key()`, BM25 cache invalidation across effective dates and corpus changes, and `RRF_K` validation.
- Strengthened PostgreSQL integration tests in `tests/integration/test_retrieval_postgres.py` to cover two programs within the same institution, `institution_wide` vs `program_specific` scope, `public` vs `staff_only` visibility, current vs explicitly selected historical versions, `effective_from`/`effective_to` applicability dates, ineligible source documents (`failed`, `degraded` without active job vs `degraded` with active job and `partial`), and missing or mismatched-model embeddings.

## Verification

- Focused retrieval unit tests (`tests/unit/test_retrieval.py`): `18 passed`
- Full unit tests (`tests/unit`): `482 passed`
- Focused PostgreSQL integration tests (`tests/integration/test_retrieval_postgres.py`): `2 passed`
- Full PostgreSQL integration tests (`tests/integration`): `54 passed`
- Ruff lint (`ruff check src tests`): passed (`All checks passed!`)
- Ruff format (`ruff format --check src tests`): passed (`191 files already formatted`)
- Dependency check (`pip check`): passed (`No broken requirements found.`)
- Alembic (`alembic heads`, `alembic current`, `alembic check`): at `1055a820011e (head)`, `No new upgrade operations detected.`
- Git whitespace check (`git diff --check`): passed with exit code `0`.

```powershell
& ".\.venv\Scripts\python.exe" -m pytest -q tests/unit/test_retrieval.py tests/unit/test_config.py
& ".\.venv\Scripts\python.exe" -m pytest -q tests/unit
& ".\.venv\Scripts\python.exe" -m pytest -q tests/integration/test_retrieval_postgres.py
& ".\.venv\Scripts\python.exe" -m pytest -q tests/integration
& ".\.venv\Scripts\python.exe" -m ruff check src tests
& ".\.venv\Scripts\python.exe" -m ruff format --check src tests
& ".\.venv\Scripts\python.exe" -m pip check
& ".\.venv\Scripts\python.exe" -m alembic check
git diff --check
```
