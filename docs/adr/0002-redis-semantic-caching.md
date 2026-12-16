# ADR-0002: Redis Semantic Caching Behind `SemanticCacheProvider`

- **Status:** Accepted (Phase 1C Revision — Supersedes prior "No Redis" MVP exclusion for answer caching)
- **Date:** 2026-12-16
- **Related Deliverables:** [RAG_PIPELINE_DESIGN.md](../RAG_PIPELINE_DESIGN.md), [TECH_STACK.md](../TECH_STACK.md), [SECURITY_DESIGN.md](../SECURITY_DESIGN.md)

---

## 1. Context

Earlier Phase 0–1B architecture docs excluded Redis entirely to avoid running Celery/Redis brokers for infrequent document ingestion jobs. While PostgreSQL `ingestion_jobs` remains the durable job store (and Celery/RabbitMQ remain excluded), repeated university regulation queries across cohorts (e.g., thesis registration prerequisites, retake limits, illness deadlines) trigger expensive `LLMClient` generation calls and database hybrid queries.

As StudyReg AI scales to multiple academic programs and concurrent users, an optional semantic answer cache can reduce p95 query latency and external LLM API costs—provided cache hits never leak cross-program/restricted documents, stale regulation versions, or student PII.

---

## 2. Decision

Introduce an optional **Redis Semantic Answer Cache** behind a `SemanticCacheProvider` port, with **no-op fallback (`NoOpSemanticCache`)** as the default for lightweight development without Redis:

1. **Redis Stack / RedisVL Compatibility (Python 3.11):**
   - Use **RedisVL (`redisvl`)** (`SemanticCache`) backed by **Redis Stack / Redis 7.2+ / Redis 8+** with the **RediSearch** module enabled (`HNSW` / `COSINE` vector index).
   - `redisvl` natively supports Python 3.11+ (`redis-py`, `pydantic`, `numpy`). Because `SemanticCache` calls `FT.INFO` / `FT.CREATE` on startup by default, configure explicit `create_index` behavior so least-privilege production Redis users can rely on pre-provisioned indexes (`create_index=False`).
   - Do **not** replace PostgreSQL as the authoritative database or `ingestion_jobs` store; Redis holds ephemeral derived answer cache entries only.
2. **Reuse Existing `EmbeddingProvider` (Zero Duplicate Model RAM):**
   - Do **not** let RedisVL instantiate a separate `HFTextVectorizer` model instance (which would consume duplicate RAM/VRAM inside the 16 GB RAM budget and run embedding inference twice).
   - Instead, execute `EmbeddingProvider.embed_query()` **once** per query (`intfloat/multilingual-e5-small`, `384` dims) and pass the resulting precomputed vector to `SemanticCacheProvider.lookup(query_vector, scope)` and—on cache miss—directly to `pgvector` hybrid retrieval.
3. **Mandatory Scope & Metadata Pre-Filtering:**
   Every semantic lookup **must** apply exact metadata pre-filters alongside cosine similarity:
   - `program_id` (and `effective_scope_hash` covering program + shared + institution-wide applicability)
   - `permission_scope_hash` (role visibility tier / entitlements—never mixing public student answers with `staff_only` or `program_members` answers)
   - `language` (`de` | `en`)
   - `corpus_fingerprint` (effective 64-hex SHA-256 derived deterministically over `program:{study_programs.corpus_fingerprint}|institution:{institutions.corpus_fingerprint}`, where both underlying PostgreSQL columns update inside the same ACID transaction as corpus, version, or applicability commits; PostgreSQL and Redis do **not** share an atomic cross-system transaction)
   - `embedding_model` + `embedding_model_revision`
   - `llm_model` + `llm_model_revision`
   - `prompt_version`
4. **Payload, Abstention & PII Rules:**
   - Store complete validated `CachedAnswerPayload`s (answer text, verified citation records, abstention status, language, model/prompt tags).
   - **Never cache** unverified answers, personalized multi-turn follow-ups referencing student-specific records (`conversation_history` non-empty or flagged sensitive/PII-containing queries), or responses targeting `admin_only`/draft regulations.
   - Cache hits still flow through API authorization, visibility re-validation, and live page-preview availability rules—cache hits **never** bypass authentication, authorization, or safety policies.
5. **Conservative Similarity Threshold, TTL & Fail-Open Degradation:**
   - Because regulatory wording changes meaning on subtle qualifiers (*"in der Regel"* vs. *"zwingend"*, *1. Wiederholung* vs. *2. Wiederholung*), default cosine distance threshold must stay strict (e.g. `<= 0.08`, tuned empirically on Golden Dataset paraphrase pairs—much stricter than typical `0.20` chat defaults), paired with configurable TTL (e.g., 24h) and Redis `maxmemory` + `volatile-ttl` / `allkeys-lru` eviction.
   - Any Redis connection error, timeout, or index failure fails **open**: log a sanitized warning, record a cache-error metric, and fall back seamlessly to PostgreSQL RAG without returning `500`/`503`.
6. **Consistency & Async Cleanup Model:**
   - Update `institutions.corpus_fingerprint` (for `institution_wide` changes) and affected `study_programs.corpus_fingerprint` (for `program_specific`/`shared` changes) inside the **same PostgreSQL transaction** that commits corpus/applicability/version mutations so both commit atomically in PostgreSQL.
   - Online requests compute the deterministic effective fingerprint over both committed PostgreSQL fingerprints (`sha256(f"program:{program_fp}|institution:{inst_fp}")`) and pass it inside the mandatory `CacheScopeKey` filter, making entries from prior corpus states **immediately unreachable** upon PostgreSQL commit.
   - Active Redis key/tag deletion (`invalidate_program_scope`) executes **asynchronously as best-effort cleanup** after commit (never inside the DB transaction and never claiming atomic PostgreSQL/Redis 2PC).
7. **Observability:** Emit structured hit, miss, bypass, error, invalidation count, and lookup latency metrics.

---

## 3. Why Needed, Trade-offs & Timing

- **Why needed:** Cuts repetitive FAQ latency from multi-second LLM calls to sub-50 ms hits while bounding external LLM token costs as student concurrency increases.
- **Trade-offs:**
  - *Pros:* Dramatic speedup on recurring regulatory questions; zero impact on dev workflows via `NoOpSemanticCache`; non-authoritative ephemeral store simplifies backups.
  - *Cons:* Adds optional Redis Stack operational container; semantic similarity carries false-positive risk if cosine threshold is too loose or scope metadata is incomplete (mitigated via strict threshold + paraphrase benchmark gate + exact metadata pre-filters).
- **Timing:**
  - *Immediate (Phase 1C):* Define `SemanticCacheProvider` port, scope key rules, `NoOpSemanticCache` contract, and invalidation design.
  - *Deferred (Phase 2A / Scalability Stage 2):* Implement `NoOpSemanticCache` first alongside `QueryUseCase`, then implement and benchmark `RedisSemanticCache` + Redis Stack container once core RAG + citation verification gates pass.
