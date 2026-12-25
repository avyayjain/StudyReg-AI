# StudyReg AI — Program-Aware Retrieval, Semantic Cache & RAG Pipeline Design

- **Document Status:** Revised v2.1 (Phase 1C Multi-Program, Mandatory Hybrid BM25 + Vector + RRF + Reranker & Semantic Cache Revision)
- **Implementation Status:** `EmbeddingProvider`, `LLMClient`, `OutboundLLMRequest`, and `Chunk`/`ChunkEmbedding` schemas exist. Phase 1E-D implements scoped application BM25, pgvector cosine retrieval, and reciprocal rank fusion behind existing ports. Cross-encoder reranking and `src/studyreg/providers/cache/` remain deferred.
- **Related ADR:** [ADR-0006](./adr/0006-hybrid-bm25-vector-retrieval-and-reranking.md)

---

## 1. End-to-End Program-Aware RAG & Semantic Cache Flow

```mermaid
flowchart TD
    Q["1. Request: POST /api/v1/query (question, study_program_id, optional version, language)"] --> AuthN["2. AuthN: IdentityProvider verifies OIDC/JWT Principal"]
    AuthN --> AuthZ["3. AuthZ: AuthorizationPolicy checks UserProgramMembership & allowed visibilities"]
    AuthZ -- "Denied" --> E403["Return 403 Forbidden + Audit Log"]
    AuthZ -- "Allowed" --> Scope["4. Compute effective_corpus_scope & corpus_fingerprint + permission_scope_hash"]
    Scope --> Sensitivity["5. Detect Language (DE/EN), Scrub Telemetry Copy, Evaluate Cache Eligibility (is_cacheable)"]
    Sensitivity --> Embed["6. Single Query Embedding: EmbeddingProvider.embed_query() -> 384-dim vector"]
    Embed --> CacheCheck{"7. SemanticCacheProvider.lookup(vector, scope_filters) if is_cacheable"}
    CacheCheck -- "Redis Hit & Re-Validated" --> MetricsHit["Emit cache_hit metric + Log anonymized QueryLog"] --> Resp["Return Verified QueryResponse (<= 250 ms)"]
    CacheCheck -- "Miss / Bypass / Redis Error (Fail-Open)" --> Hybrid["8. Program-Scoped Hybrid Retrieval (Pre-Filtered)"]
    Hybrid --> BM25["8a. LexicalBM25RetrieverProvider (True BM25, DE/EN, Top K_bm25)"]
    Hybrid --> VEC["8b. VectorRetrieverProvider (E5 + pgvector Cosine, Top K_vec)"]
    BM25 --> RRF["9. Reciprocal Rank Fusion (RRF k=60, Rank-Only Combine)"]
    VEC --> RRF
    RRF --> Rerank{"10. RerankerProvider (Multilingual Cross-Encoder)"}
    Rerank -- "Available" --> Select["11. Top FINAL_CONTEXT_TOP_K Evidence Selection (Immutable Provenance)"]
    Rerank -- "Unavailable / Timeout (Logged Warning)" --> FallbackRRF["Fallback to RRF Fused Rankings (Never Vector-Only)"] --> Select
    Select --> PreGate{"12. Pre-Generation Evidence Gate"}
    PreGate -- "Insufficient Evidence" --> Abstain["Safe Abstention Payload"] --> CacheMaybe
    PreGate -- "Grounded Context" --> Outbound["13. LLMClient.generate() (OutboundLLMRequest PII scrub if external)"]
    Outbound --> Verify["14. Deterministic [Cx] Citation & Visibility Verification"]
    Verify --> CacheMaybe{"15. is_cacheable & Verification Passed?"}
    CacheMaybe -- "Yes" --> CacheStore["SemanticCacheProvider.store(vector, scope_metadata, validated_payload)"]
    CacheMaybe -- "No" --> Log["16. Persist PII-Scrubbed QueryLog -> Return Response"]
    CacheStore --> Log
```

---

## 2. Program-Aware SQL Retrieval Scope (Requirement 4)

Hardcoded program assumptions (e.g., MPMD-only defaults) are strictly forbidden. For any requested `study_program_id` and verified caller:

1. **Resolve Program & Institution Records:** Load active `StudyProgram` (`study_programs.id = :program_id AND is_active = TRUE`) joined to its active `Institution` (`institutions.id = study_programs.institution_id AND is_active = TRUE`).
2. **Determine Applicable Regulations, Cardinality Rules & Versions:** Join `chunks c` → `source_documents sd` → `regulation_versions rv` → `regulations r` and enforce **all four predicates** (relying on the domain/DB applicability semantics: `program_specific` has `== 1` explicit link; `shared` has `>= 2` explicit links; `institution_wide` has `0` join links and applies across active programs in the same `institution_id`):
   - **Document Eligibility (Preserving Degraded Corpus Policy):**
     ```sql
     (sd.processing_status IN ('completed', 'partial'))
     OR (sd.processing_status = 'degraded' AND sd.active_ingestion_job_id IS NOT NULL)
     ```
   - **Version Scoping:** Filter `rv.id = :explicit_version_id` if a historical/cohort version is explicitly requested (within permitted access), else `rv.is_current = TRUE`.
   - **Program Applicability (Same-Institution Three-Way Scope):**
     ```sql
     (
         (r.applicability_scope IN ('program_specific', 'shared')
          AND EXISTS (
              SELECT 1
              FROM studyreg.program_regulation_applicability pra
              WHERE pra.regulation_id = r.id
                AND pra.study_program_id = :program_id
                AND pra.institution_id = :program_institution_id
                AND (pra.effective_from IS NULL OR pra.effective_from <= CURRENT_DATE)
                AND (pra.effective_to IS NULL OR pra.effective_to >= CURRENT_DATE)
          ))
         OR
         (r.applicability_scope = 'institution_wide'
          AND r.institution_id = :program_institution_id)
     )
     ```
   - **Visibility Authorization:** `r.visibility IN (:caller_permitted_visibilities)` (computed deterministically by `AuthorizationPolicy` from user role + membership status in `:program_id`, obeying `AUTH_ALLOW_ANONYMOUS_PUBLIC=False` pilot default).
3. **Strict Exclusion Guarantee:** Any `program_specific` regulation for another program (e.g., `MBS` when querying `MPMD`) or unlinked `shared` handbook never enters **BM25 lexical search**, **`pgvector` similarity search**, **RRF fusion**, **cross-encoder reranking**, or **LLM context**. All retrieval paths enforce these SQL/scope predicates **before** returning candidates.

---

## 3. Single-Embed RedisVL Semantic Cache Architecture (Requirement 2)

### 3.1 Port Contract (`SemanticCacheProvider`)
- Defined in `src/studyreg/providers/cache/base.py`:
  - `lookup(query_vector: tuple[float, ...], scope: CacheScopeKey) -> CacheLookupResult`
  - `store(query_vector: tuple[float, ...], scope: CacheScopeKey, payload: CachedAnswerPayload, ttl_seconds: int) -> None`
  - `invalidate_program_scope(program_id: UUID) -> int`
  - `health_check() -> ComponentHealth`
- **Adapters:**
  - `NoOpSemanticCache`: Default when `REDIS_ENABLED=False` (always returns `miss`, zero dependencies).
  - `RedisSemanticCacheAdapter`: Wraps `redisvl.extensions.cache.llm.SemanticCache` against Redis Stack (RediSearch `HNSW` + `COSINE` distance).

### 3.2 Zero Duplicate Embeddings
`EmbeddingProvider.embed_query()` (`intfloat/multilingual-e5-small`, `384`-dim) executes **once** per query inside `QueryUseCase`. Its output vector is passed directly to `SemanticCacheProvider.lookup(query_vector=...)` and—on miss—reused directly for `RetrieverProvider.search(query_vector=...)` (`pgvector`), eliminating duplicate model inference and duplicate RAM/VRAM overhead.

### 3.3 Mandatory Scope Filter Dimensions (`CacheScopeKey`)
Every RedisVL vector search applies **exact pre-filters** (`Tag` / exact fields) before cosine distance matching:
1. `program_id`: Target `StudyProgram.id` (or normalized sorted IDs if cross-program advisor view is later added).
2. `effective_scope_hash`: Hash of applicable `(regulation_id, regulation_version_id)` tuples resolved for `(program_id, requested_version)`.
3. `permission_scope_hash`: Hash of the caller's permitted `visibility` set (e.g., `public` vs. `public,program_members` vs. `public,program_members,staff_only`)—guaranteeing privileged answers never leak to lower-privilege roles.
4. `language`: Normalized answer language (`de` | `en`).
5. `corpus_fingerprint`: Effective lowercase 64-hex SHA-256 computed deterministically from PostgreSQL-committed fingerprints (`sha256(f"program:{study_program.corpus_fingerprint}|institution:{institution.corpus_fingerprint}".encode("utf-8")).hexdigest()`, Section 3.5).
6. `embedding_model` + `embedding_model_revision` + `embedding_dimensions`.
7. `llm_model` + `llm_model_revision` + `prompt_version`.

### 3.4 Strict Cache Exclusions (`is_cacheable = False`)
- Queries containing PII/personal identifiers detected prior to scrubbing (`scrub_pii(question) != question` or student-specific context markers).
- Multi-turn queries with non-empty `conversation_history` (conversational context depends on prior turns rather than standalone canonical Q&A).
- Explicit `bypass_cache=True` requests or queries touching `admin_only` / `draft` documents.
- Responses that fail deterministic `[Cx]` citation verification.

### 3.5 Invalidation Consistency Model, Thresholding & Fail-Open Safety
- **PostgreSQL-Committed Fingerprints + Async Best-Effort Redis Cleanup (No Atomic PG/Redis 2PC):**
  1. Stored fingerprints live strictly on `institutions.corpus_fingerprint` (`institution_wide` changes) and `study_programs.corpus_fingerprint` (`program_specific` / `shared` changes)—never on `regulations`.
  2. Update affected `study_programs.corpus_fingerprint` and/or `institutions.corpus_fingerprint` **inside PostgreSQL within the same successful corpus-changing transaction** (Transaction C on Flow A/B commit, `RegulationVersion` activation/archiving, or `ProgramRegulationApplicability` edits).
  3. Commit the corpus/link changes and updated fingerprints **together in one ACID PostgreSQL transaction**—never claiming atomic cross-system PostgreSQL/Redis two-phase commits.
  4. Online RAG requests read both committed fingerprints from PostgreSQL, derive the canonical `effective_corpus_fingerprint` (`sha256(f"program:{program_fp}|institution:{institution_fp}")`), and include it in `CacheScopeKey` filters during `SemanticCacheProvider.lookup()`.
  5. All prior cache entries tagged with superseded fingerprints become **immediately unreachable** right after PostgreSQL commits.
  6. Active Redis deletion (`invalidate_program_scope`) runs **asynchronously as best-effort cleanup** after commit alongside TTL expiration (`86400s`) and `maxmemory` `volatile-ttl` eviction.
  7. **Redis outage never blocks PostgreSQL RAG** (`fail-open`).
- **Similarity Threshold:** Default cosine distance threshold **`0.08`** (much stricter than `0.20` generic defaults), validated on an evaluation suite containing legal near-misses (e.g., *"1. Wiederholung"* vs. *"2. Wiederholung"*, *"Bachelor"* vs. *"Master"*).
- **Security Re-Check on Hit:** A cache hit returns stored citation `(chunk_id, document_id)` IDs; `QueryUseCase` verifies `AuthorizationPolicy` for the active principal and checks preview availability flags before returning—never bypassing auth or citation safety.
- **Fail-Open Resilience:** Redis timeouts (`<= 100 ms`), connection drops, or RediSearch index errors are caught inside `RedisSemanticCacheAdapter`, increment `cache_error_total`, log a sanitized warning, and fall through seamlessly to PostgreSQL hybrid retrieval.

### 3.6 Cache Metrics
Emit counters and histograms (`studyreg_cache_requests_total{outcome=hit|miss|bypass|error}`, `studyreg_cache_lookup_latency_ms`, `studyreg_cache_invalidations_total`, and hit-rate tracking per program) cleanly via observability hooks.

---

## 4. Mandatory Hybrid Retrieval, Reranking, Outbound PII Boundary & Verification

### 4.1 Five-Stage Hybrid Retrieval Architecture (`ADR-0006`)

StudyReg AI uses **hybrid BM25 + multilingual vector search + RRF + multilingual cross-encoder reranking** as its standard retrieval strategy inside the PostgreSQL + `pgvector` modular monolith:

1. **Independent BM25 Lexical Retrieval (`LexicalBM25RetrieverProvider`):**
   - Executes true Okapi BM25 lexical scoring across German and English queries and regulation chunks behind a replaceable protocol.
   - Must **never** be confused with PostgreSQL `ts_rank` / `ts_rank_cd` (which use heuristic FTS formulas rather than BM25 TF saturation and document-length/IDF normalization).
2. **Independent Multilingual Vector Retrieval (`VectorRetrieverProvider`):**
   - Reuses the single `EmbeddingProvider.embed_query()` vector (`intfloat/multilingual-e5-small`, `384` dims) to query `chunk_embeddings.embedding` (`Vector(384)`) using `pgvector` cosine distance.
3. **Reciprocal Rank Fusion (`RRF`) via `HybridRetriever` (`RetrieverProvider`):**
   - Combines independent BM25 and Vector rankings using reciprocal rank fusion:
     $$\text{RRF}(d) = \sum_{r \in \{\text{BM25}, \text{Vector}\}} \frac{1}{\text{RRF\_K} + \text{rank}_r(d)}$$
   - Combines **ranks only**, never naively adding raw BM25 and cosine similarity scores on incompatible scales.
4. **Multilingual Cross-Encoder Reranking (`RerankerProvider`):**
   - Replaceable protocol scoring the top `RERANK_CANDIDATE_LIMIT` fused candidates jointly across German and English `(query, chunk_text)` pairs (CPU-budgeted multilingual cross-encoder validated to fit `16 GB RAM`, `2 GB VRAM` CPU-first, and `10 GB` AI storage limits).
   - **Immutability Guarantee:** Reranking may update relevance scores and ordering only. It must **never** alter `Chunk.content`, verbatim `Paragraph.text`, `DocumentTable.markdown_text`, `regulation_id`, `regulation_version_id`, `source_document_id`, `page_start`/`page_end`, `section_id`/`section_path`, `ChunkElement` provenance mappings, or `page_preview_available`.
   - **Mandatory Non-Silent Fallback Policy:** If `RerankerProvider` is unavailable, disabled, or exceeds its timeout budget, retrieval emits a sanitized warning, sets explicit rerank-fallback telemetry, and falls back strictly to the **RRF-fused rankings**. Silent fallback to vector-only retrieval is prohibited.
5. **Strongest Evidence Selection & Context Expansion:**
   - Selects top `FINAL_CONTEXT_TOP_K` chunks (optionally enriched with same-`section_id` adjacent siblings preserving source order and provenance) for `<regulation_context>`.

### 4.2 Configurable Retrieval Parameters

| Setting | Default Target | Responsibility |
| :--- | :--- | :--- |
| `BM25_TOP_K` | `30` (tunable via eval) | Maximum pre-filtered candidates returned by `LexicalBM25RetrieverProvider` |
| `VECTOR_TOP_K` | `30` (tunable via eval) | Maximum pre-filtered candidates returned by `VectorRetrieverProvider` (`pgvector`) |
| `RRF_K` | `60` | Reciprocal Rank Fusion rank-smoothing denominator |
| `RERANK_CANDIDATE_LIMIT` | `25` (max `40`) | Cap on fused candidates evaluated by `RerankerProvider` within CPU latency budget |
| `FINAL_CONTEXT_TOP_K` | `6` (tunable `5..10`) | Maximum verified evidence chunks passed to `<regulation_context>` / LLM prompt |
| `RERANKER_TIMEOUT_SECONDS` | `2.0` | Timeout guard triggering clean fallback to RRF-fused rankings |

### 4.3 BM25 Implementation Evaluation & Decision

Evaluated against **PostgreSQL 15 compatibility**, **Windows 11 local development support**, **German/English tokenization**, **licensing**, **resource usage (16 GB RAM / 10 GB disk)**, and **retrieval quality**:

- **PostgreSQL `tsvector` + GIN (`ts_rank` / `ts_rank_cd`):** Not true BM25 (excluded from BM25 labeling; usable only as a non-BM25 lexical comparison baseline in evaluation).
- **ParadeDB `pg_search` (Tantivy-in-PostgreSQL):** Compatible with PostgreSQL 15 on Linux/macOS containers, ACID MVCC pushdown pre-filters (`study_program_id`, `visibility`, `language`), and Tantivy `unicode_words` + German/English Snowball stemmers; **however**, `pg_search` (`pgrx`) has **no native Windows build** (requiring Linux Docker `paradedb/paradedb` instead of native Windows PostgreSQL 15) and uses the **AGPL-3.0** license (network-service source disclosure obligations requiring legal sign-off unless Commercial Enterprise).
- **Selected Cross-Platform Baseline — `ScopedPythonBM25Retriever` (Behind `LexicalBM25RetrieverProvider`):** True Okapi BM25 ($k_1, b$, scoped corpus IDF) evaluated over PostgreSQL program-, version-, and visibility-pre-filtered chunks partitioned by `(study_program_id, institution_id, version_scope, language, effective_corpus_fingerprint)` and invalidated on committed PostgreSQL `corpus_fingerprint` updates. Fully compatible with **native Windows 11 + PostgreSQL 15**, Linux containers, permissive **MIT/Apache-2.0** licensing, German/English tokenization + exact `§` / module code preservation, and bounded memory at university corpus scale (`<= 250k` chunks).
- **Containerized PostgreSQL-Native Alternative:** `ParadeDB pg_search` (Linux Docker PostgreSQL 15) remains benchmarkable behind the same `LexicalBM25RetrieverProvider` port in Phase 1E if institutional governance approves AGPL-3.0 and standardized Docker DB workflows.

### 4.4 Required Retrieval Evaluation Protocol (Phase 2C Harness Implemented)

Before locking production retrieval parameters or adapters, the reproducible Phase 2C evaluation CLI (`python -m studyreg.eval`) benchmarks all four strategies on a curated bilingual German/English university regulation dataset:

1. **BM25 only** (`bm25_only`)
2. **Vector only** (`vector_only` — `intfloat/multilingual-e5-small` + `pgvector`)
3. **Hybrid RRF** (`hybrid_rrf` — `BM25 + Vector`, `RRF_K = 60`)
4. **Hybrid RRF + Multilingual Cross-Encoder Reranker** (`hybrid_rrf_rerank`)

Measured metrics across exact-identifier (`§`, module code), German, English, and cross-lingual (`EN -> DE`) queries: **Recall@1/3/5**, **Precision@5**, **MRR**, **nDCG@5**, **p50/p95 query latency**, **fallback rate**, **cross-program leakage rate**, and **peak RSS / VRAM / disk consumption**. Real-world acceptance gates (`Recall@5 >= 0.88`, `Citation Match >= 0.92`, `Faithfulness >= 0.95`, `Safe Abstention >= 0.95`, `Cross-Program Leakage == 0.00`) remain `NOT_RUN` until a representative annotated dataset and local model inference weights are active.

### 4.5 Pre- & Post-Generation Abstention, Outbound PII & Degraded Preview Awareness

1. **Pre- & Post-Generation Abstention Gates (Implemented in Phase 1E-F):** `QuestionAnsweringService` and `EvidenceContextBuilder` (`src/studyreg/qa/`) enforce pre-generation abstention on empty/insufficient or conflicting evidence (`detect_evidence_conflict`) and retrieval failures, treat retrieved chunks as untrusted data (`neutralize_untrusted_chunk`), and downgrade zero-citation, malformed, or invented-citation outputs to safe abstention (`abstained=True`, `citations=[]`) behind `POST /api/v1/programs/{program_id}/qa`.
2. **Outbound Boundary:** External `LLMClient` adapters (`eu_api`) transform `LLMGenerationRequest` through `prepare_outbound_llm_request()`, scrubbing student `user` turns while preserving official `<regulation_context>` verbatim.
3. **Degraded Preview Awareness:** Committed `'degraded'` documents remain searchable (`active_ingestion_job_id IS NOT NULL`), while citations accurately report `page_preview_available = false` if PNG verification fails.
4. **Phase 2B LangGraph Upgrade:** Multi-hop cross-reference resolution across `institution_wide` APO + `program_specific` FPO + *Änderungssatzungen* swaps cleanly behind the orchestration boundary without changing cache scope keys or API contracts.
