# StudyReg AI — System Architecture & Platform Blueprint

- **Document Status:** Revised v2.0 (Phase 1C Modular Multi-Program Architecture)
- **Architecture Style:** Standalone React SPA + FastAPI Modular Monolith (Clean Architecture / Ports & Adapters) + PostgreSQL 15 / `pgvector` 1.0.0 + Optional Redis Stack (`SemanticCache`) + Pluggable Storage (`Local` / S3)
- **Related ADRs:** [ADR-0001](./adr/0001-modular-architecture-and-provider-abstractions.md), [ADR-0002](./adr/0002-redis-semantic-caching.md), [ADR-0003](./adr/0003-program-scoped-data-and-retrieval.md), [ADR-0004](./adr/0004-authentication-and-authorization.md), [ADR-0005](./adr/0005-horizontal-scalability-and-shared-storage.md), [ADR-0006](./adr/0006-hybrid-bm25-vector-retrieval-and-reranking.md)

---

## 1. Architectural Vision & Evolution Principles

StudyReg AI is evolving from a single-program regulation assistant into a **modular, horizontally scalable, multi-program university platform**:

1. **Zero Hardcoded Programs (`StudyProgram` First-Class):** Academic programs such as **MPMD**, **MBS**, and future programs exist strictly as database records linked via M:N applicability (`program_specific`, `shared`, `institution_wide`)—never hardcoded in application conditionals.
2. **Clean Architecture / Ports & Adapters Inside a Modular Monolith:** Domain rules and application use cases depend only on Python `Protocol` ports (`EmbeddingProvider`, `LLMClient`, `SemanticCacheProvider`, `DocumentParserProvider`, `LexicalBM25RetrieverProvider`, `VectorRetrieverProvider`, `RetrieverProvider`, `RerankerProvider`, `IdentityProvider`, `DocumentStorage`). No complex external plugin framework (`entry_points`) is introduced.
3. **PostgreSQL as Single Source of Truth + Fail-Open Optional Redis Cache:** PostgreSQL 15 (`pgvector` 1.0.0) remains the authoritative ACID store for programs, applicability, regulations, chunks, RBAC memberships, `ingestion_jobs`, and audit logs, feeding independent BM25 and `pgvector` retrieval paths. Redis Stack (`redisvl` `SemanticCache`) is an optional, strictly scoped, fail-open cache adapter defaulting to `NoOpSemanticCache` in lightweight deployments.
4. **Phased Scalability Without Premature Microservices:** Retain a stateless FastAPI modular monolith + decoupled worker processes with clear upgrade paths to PgBouncer, S3-compatible object storage, and read replicas.

---

## 2. Current Codebase Inventory vs. Planned Phase 1C–2 Extensions

| Layer / Package | Implemented Baseline (Phase 0 – Stage 2C-C3) | Planned Extensions (Phase 1D–2 & Stage 2+) |
| :--- | :--- | :--- |
| **Config** (`src/studyreg/config/`) | `Settings` (`settings.py`), DB pool safety (`<= 10`), `EU_API_BASE_URL` strict checks, worker/reconciliation settings | Add `CACHE_*`, `AUTH_*` (`OIDC_*`), `STORAGE_PROVIDER`, `S3_*`, `PARSER_PROVIDER`, provider concurrency limits |
| **Database & Migrations** (`db/`, `alembic/`) | `f942459f5664` head: 14+ tables, composite FKs, `upload_intents`, lease-fenced `ingestion_jobs`, `source_documents` corpus/preview pointers, `query_logs`, `feedback` | Next migration (Phase 1D-A): `institutions`, `study_programs`, `program_regulation_applicability`, `users`, `user_program_memberships`, `security_audit_logs`, `regulations` (`institution_id` replacing `institution` string, `applicability_scope`, `visibility`), `query_logs.study_program_id` |
| **Domain** (`src/studyreg/domain/`) | Pure helpers partially inside services/validators | Dedicated pure-Python rules: applicability resolution, RBAC membership evaluation, `[Cx]` verification, cache-scope key builder |
| **Providers** (`src/studyreg/providers/`) | `EmbeddingProvider`, `LLMClient`, mocks, `factory.py`, sanitized `ProviderError` hierarchy, `OutboundLLMRequest` | `LocalE5EmbeddingProvider`, `LocalLLMClient` / `EUAPILLMClient`, **`SemanticCacheProvider`** (`NoOpSemanticCache`, `RedisSemanticCacheAdapter`), provider `health_check()` & retry/semaphore wrappers |
| **Security & Auth** (`src/studyreg/security/`) | `scrub_pii`, `is_valid_iban`, `PIISafeLoggingFilter`, `require_admin` (`ADMIN_API_TOKEN` bootstrap on upload) | **`IdentityProvider`** (OIDC/JWKS + dev adapter), **`AuthorizationPolicy`** (RBAC + multi-program checks), worker service-to-service auth, audit logger |
| **Storage** (`src/studyreg/storage/`) | `DocumentStorage` + `LocalDocumentStorage` (upload staging, immutable PDFs, job scratch, immutable `generations/{job_id}/`, sentinel locks, bounded resumable scanners) | Stage 2: `S3DocumentStorage` implementing `DocumentStorage` for PDFs & page PNGs across multiple hosts |
| **Ingestion & Worker** (`ingestion/`, `worker/`) | Complete worker loop (`IngestionWorker`), `SingleJobExecutor` (Flows A/B/C), `RetryAllocationService`, `ReconciliationService`, `scripts/reconcile_storage.py` | **`DocumentParserProvider`** (benchmark-gated Docling + PyMuPDF/Tesseract fallback), section/table/chunk builders, derived repositories, cache fingerprint bump on Tx C |
| **Retrieval & RAG** (`retrieval/`) | **`ScopedPythonBM25Retriever`**, **`PgvectorRetriever`**, and deterministic RRF primitives implemented; reranking/cache/deferred | **`LexicalBM25RetrieverProvider`**, **`VectorRetrieverProvider`**, **`RetrieverProvider`** (`HybridRetriever` RRF), **`RerankerProvider`** (future), program-aware cache-first orchestration, LangGraph Phase 2B hopper |
| **API & Frontend** (`api/`, `ui/`) | `/health/live`, `/health/ready`, `POST /api/v1/admin/documents/upload` | Full multi-program REST endpoints (`/programs*`, `/query`, `/citations`, `/preview`, `/admin/*`), React SPA |

---

## 3. Clean Architecture Boundaries & Dependency Flow

```mermaid
flowchart TB
    subgraph External["External Clients & Infrastructure"]
        SPA["React SPA (TypeScript + Vite + Tailwind)"]
        IDP["Configurable OIDC / OAuth2 IdP"]
        PG[("PostgreSQL 15 + pgvector 1.0.0")]
        RED[("Optional Redis Stack (RediSearch)")]
        OBJ[("Document Storage (Local FS / S3 EU)")]
        EXT_AI["Local CPU/GPU Runtime or EU LLM API"]
    end

    subgraph Core["StudyReg AI Modular Monolith (src/studyreg/)"]
        API["1. API Controllers & Schemas (FastAPI + Pydantic v2)"]
        APP["2. Application Use Cases (services/)"]
        DOM["3. Domain Rules & Policies (domain/) — Pure Python"]
        PORTS["4. Ports / Protocols (providers/, storage/, retrieval/, ingestion/, auth/)"]
        REPO["5. SQLAlchemy Repositories (repositories/)"]
        ADAPT["6. Concrete Adapters (E5, LLM, RedisVL/NoOp, PyMuPDF/Docling, OIDC/Dev, S3/Local)"]
    end

    SPA -->|"HTTPS REST + Bearer JWT"| API
    API --> APP
    APP --> DOM
    APP --> PORTS
    APP --> REPO
    ADAPT -.implements.-> PORTS
    REPO --> PG
    ADAPT --> IDP
    ADAPT --> RED
    ADAPT --> OBJ
    ADAPT --> EXT_AI
```

**Unidirectional Dependency Rule:**
- `Domain (domain/)` imports **nothing** from FastAPI, SQLAlchemy sessions, HTTP clients, Redis, or filesystem adapters.
- `Application Services (services/)` depend only on `Domain`, `Repositories`, and `Ports (Protocol)`—never concrete `RedisVL`, `boto3`, `httpx`, `fitz`, or `docling` imports.
- `API Routes (api/)` construct dependencies via FastAPI `Depends()` and factories (`providers/factory.py`, `storage/factory.py`) without SQL or business logic.

---

## 4. Provider Interfaces & Adapter Responsibilities

Every external or swappable subsystem sits behind a Python `@runtime_checkable class ... (Protocol)` with explicit config validation, normalized sanitized exceptions, timeouts, retries, health checks, and contract tests:

| Port / Protocol | Package Location | Concrete Adapters | Cross-Cutting Guarantees |
| :--- | :--- | :--- | :--- |
| **`EmbeddingProvider`** *(Implemented)* | `providers/embeddings/base.py` | `MockEmbeddingProvider` *(done)*, `LocalE5EmbeddingProvider` *(Phase 1E)*, `EUAPIEmbeddingProvider` *(optional)* | Enforces `384`-dim finite float checks, query vs. passage prefix encapsulation, `EMBEDDING_TIMEOUT_SECONDS`, `health_check()` |
| **`LLMClient`** *(Implemented)* | `providers/llm/base.py` | `MockLLMClient` *(done)*, `LocalLLMClient`, `EUAPILLMClient` | Enforces `prepare_outbound_llm_request()` PII scrub on external calls, `LLM_TIMEOUT_SECONDS`, `asyncio.Semaphore` concurrency cap, jittered retries on 429/timeout |
| **`SemanticCacheProvider`** *(New Port)* | `providers/cache/base.py` | `NoOpSemanticCache` *(default dev)*, `RedisSemanticCacheAdapter` *(Phase 2A via `redisvl`)* | Reuses precomputed query vector; strict metadata scope pre-filter; fail-open on Redis errors (`<= 100 ms` timeout); `invalidate_scope()` / TTL; `health_check()` |
| **`DocumentParserProvider`** *(Implemented contract)* | `providers/document_parser/base.py` | `MockDocumentParserProvider` *(implemented test-only)*; real PDF adapters *(not integrated)* | Immutable normalized extraction, top-left PDF-point provenance, explicit partial/failed pages, provider replacement without downstream changes |
| **`LexicalBM25RetrieverProvider`** *(Implemented)* | `retrieval/lexical/base.py` | `ScopedPythonBM25Retriever` *(implemented)*, `ParadeDBBM25Retriever` *(benchmark- & AGPL-gated future option)* | Pre-filtered program/institution/version/visibility scope before true Okapi BM25 scoring; DE/EN tokenization and legal `§`/module-ID fidelity |
| **`VectorRetrieverProvider`** *(Implemented)* | `retrieval/vector/base.py` | `PgvectorRetriever` *(implemented)* | Pre-filtered program/institution/version/visibility SQL + `pgvector` `Vector(384)` cosine search using existing `EmbeddingProvider` vector |
| **`RetrieverProvider`** *(Implemented)* | `retrieval/base.py`, `retrieval/hybrid.py` | `HybridRetriever` *(implemented)* | Orchestrates independent BM25 + Vector paths, combines rankings via Reciprocal Rank Fusion (`RRF_K=60`) only (no raw score addition), coordinates reranking + RRF fallback |
| **`CrossEncoderRerankerProvider`** *(Implemented)* | `retrieval/rerank/base.py` | `MockCrossEncoderReranker`, `LocalCrossEncoderReranker` *(lazy CPU-first)* | Joint DE/EN cross-encoder scoring over top `RERANK_CANDIDATE_LIMIT` (`25`) fused candidates; reconstructs provenance cleanly; never alters source text or citation metadata; unavailable/timeout/malformed falls back to fused RRF rankings only |
| **`AnswerGenerationProvider`** *(Implemented)* | `qa/provider.py` | `MockAnswerGenerationProvider`, `LLMAnswerGenerationProvider` *(wraps `LLMClient`)* | Grounded JSON answer synthesis over `<regulation_context>` untrusted-data blocks; `QuestionAnsweringService` & `POST /api/v1/programs/{program_id}/qa` enforce safe abstention on insufficient/conflicting evidence, provider failures, or ungrounded/invented citations |
| **`IdentityProvider`** *(New Port)* | `security/auth/base.py` | `OIDCJWKSIdentityProvider` *(Phase 1D)*, `DevTokenIdentityProvider` *(non-prod only)* | Verifies JWT signature, `iss`, `aud`, `exp`/`nbf`; returns `AuthenticatedPrincipal`; fails closed (`401`/`503`) |
| **`AuthorizationPolicy`** *(New Domain/Port)* | `domain/authorization.py` | `RBACProgramPolicy` *(Phase 1D)* | Pure-Python evaluation of global role + multi-program `UserProgramMembership` + regulation `visibility` |
| **`DocumentStorage`** *(Implemented)* | `storage/base.py` | `LocalDocumentStorage` *(implemented)*, `S3DocumentStorage` *(Stage 2)* | Server-generated UUID `storage_key` validation, SHA-256 verification, immutable PDF & attempt-scoped `generations/{job_id}/` previews |

### Contract Test & Health Check Discipline
- **Shared Contract Test Suites (`tests/contracts/`):** Every protocol ships with a parameterized test suite that runs against all implementations (`Mock*`, `NoOp*`, `Local*`, container/emulator adapters) verifying identical exception types (`ProviderTimeoutError`, `StoragePathError`, etc.), sanitization (no leaked secrets/paths), boundary validation, and idempotency.
- **Health Checks:** Readiness probes (`GET /health/ready`) check mandatory dependencies (PostgreSQL + `Vector(384)` schema) strictly (`503` on failure) and report optional dependencies (`RedisSemanticCache` status, `DocumentStorage` accessibility) as non-fatal degraded telemetry so a Redis outage never takes down `/health/ready` for RAG traffic.

---

## 5. Updated Database Entity Relationships (Schema `studyreg`)

Phase 1D extends the implemented 14+ tables (`f942459f5664` head) with multi-program governance, user memberships, and audit logging without breaking existing provenance FKs (`ON DELETE RESTRICT` throughout):

```mermaid
erDiagram
    INSTITUTIONS ||--o{ STUDY_PROGRAMS : owns
    INSTITUTIONS ||--o{ REGULATIONS : owns
    INSTITUTIONS ||--o{ SECURITY_AUDIT_LOGS : scopes
    STUDY_PROGRAMS ||--o{ PROGRAM_REGULATION_APPLICABILITY : governs
    REGULATIONS ||--o{ PROGRAM_REGULATION_APPLICABILITY : applies_to
    REGULATIONS ||--o{ REGULATION_VERSIONS : versions
    REGULATION_VERSIONS ||--o{ SOURCE_DOCUMENTS : contains
    SOURCE_DOCUMENTS ||--o{ DOCUMENT_PAGES : pages
    SOURCE_DOCUMENTS ||--o{ SECTIONS : sections
    SOURCE_DOCUMENTS ||--o{ CHUNKS : chunks
    SOURCE_DOCUMENTS ||--o{ INGESTION_JOBS : jobs
    CHUNKS ||--|| CHUNK_EMBEDDINGS : embeds
    CHUNKS ||--o{ CHUNK_ELEMENTS : links

    USERS ||--o{ USER_PROGRAM_MEMBERSHIPS : holds
    STUDY_PROGRAMS ||--o{ USER_PROGRAM_MEMBERSHIPS : scopes
    USERS ||--o{ SECURITY_AUDIT_LOGS : triggers
    STUDY_PROGRAMS ||--o{ QUERY_LOGS : scopes
    REGULATION_VERSIONS ||--o{ QUERY_LOGS : tracks
    QUERY_LOGS ||--o{ FEEDBACK : receives
```

### Authoritative Schema Additions & Extensions (Planned Phase 1D-A Migration)

1. **`studyreg.institutions`** (No `institution_code` column in this phase):
   - `id`: UUID PK
   - `name`: `VARCHAR(255)`, `NOT NULL`, `UNIQUE`
   - `is_active`: `BOOLEAN`, `NOT NULL`, default `TRUE`
   - `corpus_fingerprint`: `VARCHAR(64)`, `NOT NULL`, lowercase SHA-256 hex initialized to `SHA-256(b"")` (`e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`); tracks `institution_wide` regulations for that institution.
   - `created_at`, `updated_at`: `DateTime(timezone=True)`, `NOT NULL`, `func.now()`.

2. **`studyreg.study_programs`**:
   - `id`: UUID PK
   - `institution_id`: UUID `NOT NULL` FK → `institutions.id` (`ON DELETE RESTRICT`)
   - `program_code`: `VARCHAR(100)`, `NOT NULL`; `UniqueConstraint("institution_id", "program_code", name="uq_study_programs_institution_code")`
   - `title`: `VARCHAR(500)`, `NOT NULL`; `degree_type`: `VARCHAR(64)`, `NOT NULL`; `faculty`: `VARCHAR(255)` nullable; `default_language`: `VARCHAR(16)`, `NOT NULL`
   - `corpus_fingerprint`: `VARCHAR(64)`, `NOT NULL`, lowercase SHA-256 hex initialized to `SHA-256(b"")`; tracks `program_specific` and linked `shared` regulations for that program.
   - `is_active`: `BOOLEAN`, `NOT NULL`, default `TRUE`; `created_at`, `updated_at`: `TimestampMixin`
   - Candidate key: `UniqueConstraint("id", "institution_id", name="uq_study_programs_id_institution")` for same-institution composite FKs.

3. **`studyreg.regulations` modifications & `regulations.institution` migration**:
   - **Legacy column migration sequence (single Alembic revision, zero dual truth):**
     1. Create `studyreg.institutions`.
     2. Backfill one `institutions` row per distinct existing `regulations.institution` name.
     3. Add nullable `regulations.institution_id` and populate it by matching `institutions.name = regulations.institution`.
     4. Verify all existing `regulations` rows have a valid non-null `institution_id`.
     5. Set `regulations.institution_id` `NOT NULL` + FK → `institutions.id` (`ON DELETE RESTRICT`).
     6. Drop the legacy `regulations.institution` VARCHAR column in the same upgrade.
     *(Downgrade restores `regulations.institution` `VARCHAR(255)` from `institutions.name` and verifies `NOT NULL` before dropping `institution_id`, child tables, and `institutions`.)*
   - Added columns:
     - `applicability_scope`: `VARCHAR(32)`, `NOT NULL`, `CHECK (applicability_scope IN ('program_specific', 'shared', 'institution_wide'))`
     - `visibility`: `VARCHAR(32)`, `NOT NULL`, `CHECK (visibility IN ('public', 'program_members', 'staff_only', 'admin_only'))` (under login-required pilot default `AUTH_ALLOW_ANONYMOUS_PUBLIC=False`, `'public'` alone never grants unauthenticated anonymous access)
   - Candidate key: `UniqueConstraint("id", "institution_id", "applicability_scope", name="uq_regulations_id_inst_scope")`.
   - **Do NOT add `corpus_fingerprint` to `regulations`.** Effective fingerprint for a selected program is computed deterministically as lowercase 64-char SHA-256 hex over:
     `sha256(f"program:{study_program.corpus_fingerprint}|institution:{institution.corpus_fingerprint}".encode("utf-8")).hexdigest()`.

4. **`studyreg.program_regulation_applicability`**:
   - `id`: UUID PK; `study_program_id`: UUID `NOT NULL`; `regulation_id`: UUID `NOT NULL`; `institution_id`: UUID `NOT NULL`
   - `regulation_applicability_scope`: `VARCHAR(32)`, `NOT NULL`, `CHECK (regulation_applicability_scope IN ('program_specific', 'shared'))`
   - `is_primary`: `BOOLEAN`, `NOT NULL`, default `FALSE`; `effective_from`: `DATE` nullable; `effective_to`: `DATE` nullable (`valid_effective_dates`); `created_at`, `updated_at`
   - Constraints & Indexes:
     - `UniqueConstraint("study_program_id", "regulation_id", name="uq_pra_program_regulation")`
     - `ForeignKeyConstraint(["study_program_id", "institution_id"], ["studyreg.study_programs.id", "studyreg.study_programs.institution_id"], ondelete="RESTRICT", name="fk_pra_program_same_institution")`
     - `ForeignKeyConstraint(["regulation_id", "institution_id", "regulation_applicability_scope"], ["studyreg.regulations.id", "studyreg.regulations.institution_id", "studyreg.regulations.applicability_scope"], ondelete="RESTRICT", name="fk_pra_regulation_same_inst_scope")`
     - Partial unique index `uq_pra_single_program_specific` on `(regulation_id) WHERE regulation_applicability_scope = 'program_specific'` (enforcing max 1 program link in PostgreSQL)
   - Concurrency note: PostgreSQL enforces max link cardinality (`program_specific <= 1`, `institution_wide == 0`) and cross-institution isolation directly; future application services must serialize applicability/publication changes by locking the parent `regulations` row (`FOR UPDATE`) in the same transaction that validates minimum cardinality (`program_specific == 1`, `shared >= 2`) and updates affected `study_programs.corpus_fingerprint` values.

5. **`studyreg.users`** (No email or display name in this phase):
   - `id`: UUID PK; `issuer`: `VARCHAR(512)`, `NOT NULL`; `external_subject`: `VARCHAR(512)`, `NOT NULL`
   - `global_role`: `VARCHAR(32)`, nullable, `CHECK (global_role IS NULL OR global_role = 'platform_admin')` (platform administration is global and strictly separate from program memberships)
   - `is_active`: `BOOLEAN`, `NOT NULL`, default `TRUE`; `created_at`, `updated_at`
   - `UniqueConstraint("issuer", "external_subject", name="uq_users_issuer_subject")`

6. **`studyreg.user_program_memberships`** (Current membership record per `(user_id, study_program_id)`; history in `security_audit_logs`):
   - `id`: UUID PK; `user_id`: `NOT NULL` FK → `users.id` (`ON DELETE RESTRICT`); `study_program_id`: `NOT NULL` FK → `study_programs.id` (`ON DELETE RESTRICT`)
   - `role`: `VARCHAR(32)`, `NOT NULL`, `CHECK (role IN ('student', 'faculty', 'program_coordinator'))`
   - `status`: `VARCHAR(32)`, `NOT NULL`, `CHECK (status IN ('active', 'suspended', 'revoked'))`
   - `granted_by_user_id`: nullable FK → `users.id` (`ON DELETE SET NULL`); `granted_at`: `DateTime(timezone=True)` `NOT NULL`; `expires_at`: `DateTime(timezone=True)` nullable; `created_at`, `updated_at`
   - Constraints: `UniqueConstraint("user_id", "study_program_id", name="uq_user_program_memberships_user_program")`, `CheckConstraint("expires_at IS NULL OR expires_at > granted_at", name="expires_after_granted")`.

7. **`studyreg.security_audit_logs`** (Append-only; never stores credentials/tokens/unnecessary PII):
   - `id`: UUID PK; `occurred_at`: `DateTime(timezone=True)` `NOT NULL` (`server_default=func.now()`)
   - `actor_type`: `VARCHAR(32)`, `NOT NULL`, `CHECK (actor_type IN ('human_user', 'worker_service', 'reconciler_job', 'break_glass_token'))`
   - `actor_user_id`: nullable FK → `users.id` (`ON DELETE RESTRICT`); `actor_identifier`: nullable `VARCHAR(255)`
   - `action`: `VARCHAR(100)` `NOT NULL`; `resource_type`: `VARCHAR(64)` `NOT NULL`; `resource_id`: nullable UUID
   - `institution_id`: nullable FK → `institutions.id` (`ON DELETE RESTRICT`); `study_program_id`: nullable FK → `study_programs.id` (`ON DELETE RESTRICT`)
   - `outcome`: `VARCHAR(16)`, `NOT NULL`, `CHECK (outcome IN ('succeeded', 'denied', 'failed'))`; `request_id`: nullable `VARCHAR(128)`; `metadata`: `JSONB` `NOT NULL`
   - Actor pairing `CHECK`: `human_user` requires `actor_user_id IS NOT NULL AND actor_identifier IS NULL`; non-human actor types require `actor_user_id IS NULL AND actor_identifier IS NOT NULL AND char_length(btrim(actor_identifier)) > 0`.
   - Indexes: `(occurred_at)`, `(actor_type, occurred_at)`, `(actor_user_id, occurred_at)`, `(action, occurred_at)`, `(institution_id, occurred_at)`, `(study_program_id, occurred_at)`.

8. **`studyreg.query_logs` extension**:
   - Nullable `study_program_id` FK → `study_programs.id` (`ON DELETE RESTRICT`) + index `(study_program_id, created_at)`. Preserves historical rows and existing `fk_query_logs_version_same_regulation` constraint; authenticated `/api/v1/query` requires `study_program_id` on new queries.

---

## 6. Three-Stage Phased Scalability Plan

| Dimension | Stage 1: Single-Host Pilot (Current Target) | Stage 2: Multi-Instance Departmental | Stage 3: Institution-Wide HA |
| :--- | :--- | :--- | :--- |
| **API Tier** | 1 modular monolith FastAPI process (`Uvicorn`) | N stateless FastAPI replicas behind reverse proxy (`Nginx`/`Traefik`) | Auto-scaled stateless FastAPI fleet |
| **Worker Tier** | 1 worker loop (`MAX_WORKERS=2`, `CPU_THREAD_LIMIT=4`) | Dedicated OCR/Docling worker replicas isolated with CPU/RAM cgroups | Autoscaled worker pool by `ingestion_jobs` queue depth |
| **Database & Pooling** | PostgreSQL 15 + `pgvector` (`DB_POOL_SIZE+OVERFLOW <= 10`) | PgBouncer (transaction pooling; `psycopg` `prepare_threshold=None`) | Primary PostgreSQL (writes/jobs) + streaming Read Replica(s) for retrieval + partitioned `query_logs` / `security_audit_logs` |
| **Vector & BM25 Indexing** | Exact/benchmark-validated HNSW + independent pre-filtered DE/EN BM25 (`ADR-0006`) | HNSW `ef_search` tuning + `pg_stat_statements` slow-query monitoring | Partitioned/per-visibility partial indexes + iterative HNSW recall benchmarking |
| **Semantic Cache & Rate Limits** | `NoOpSemanticCache` + in-process sliding-window rate limiter | **Redis Stack (`RedisSemanticCacheAdapter`)** + distributed Redis sliding-window rate limits + `maxmemory` / `volatile-ttl` | High-availability Redis Stack sentinel/cluster with strict TTL & memory alerts |
| **Document & Preview Storage** | `LocalDocumentStorage` + `TEMP_STORAGE_DIR` local scratch + OS `.lock` | **`S3DocumentStorage`** (MinIO / EU S3) for PDFs & `generations/{job_id}/` PNGs + ephemeral local worker scratch + DB lease fencing (`If-None-Match: *`) | Versioned S3 bucket replication across institutional availability zones |
| **Provider Concurrency** | Synchronous/async bounded client calls (`timeout <= 300s`) | Per-worker `asyncio.Semaphore` + token-bucket caps + jittered exponential backoff on 429/timeouts | Multi-endpoint failover across EU LLM/embedding providers |
| **Observability** | Structured JSON logs (`PIISafeLoggingFilter`) + `query_logs` | OpenTelemetry metrics & traces (`request_id`, cache hit/miss/latency, DB pool wait, provider latency) + Prometheus/Grafana | Centralized log aggregation, SLO burn-rate alerting (`p95 > 4.5s`, cache errors) |
| **Backups & Load Testing** | Manual local `pg_dump` + backup of `DOCUMENT_STORAGE_DIR` | Scheduled encrypted `pg_dump`/WAL archiving + S3 bucket snapshots; CI `k6`/`Locust` load gate (50 concurrent users) | Automated continuous PITR restore drills + chaos tests (Redis down, DB replica lag, slow LLM) |

---

## 7. Key Architectural Risks & Mitigations

| Risk ID | Risk Description | Severity | Mitigation |
| :--- | :--- | :--- | :--- |
| **RISK-01** | **Cross-Program Document or Cache Leakage** | Critical | Enforce program applicability (`program_specific` + linked `shared` + `institution_wide`) & caller visibility inside PostgreSQL `WHERE` clauses AND embed `program_id` + `permission_scope_hash` + `corpus_fingerprint` into every RedisVL metadata filter. |
| **RISK-02** | **Semantic Cache False Hits on Legal Modifiers** | Critical | Tune strict cosine distance ceiling (`<= 0.08`), bypass cache for personalized/PII/multi-turn prompts, invalidate atomically via `corpus_fingerprint`, and benchmark on paraphrase pairs. |
| **RISK-03** | **Memory Exhaustion From Duplicate Models** | High | Never load a separate RedisVL `HFTextVectorizer`; embed once per query via shared `EmbeddingProvider` and reuse the `384`-dim vector across cache lookup and `pgvector`. |
| **RISK-04** | **Stale Admin Token Abuse / Broken Coordinator Isolation** | High | Separate OIDC `IdentityProvider` from DB `UserProgramMembership`, constrain `ADMIN_API_TOKEN` strictly to bootstrap recovery, scope coordinator writes strictly to assigned programs + disallow `institution_wide` edits, and audit every action. |
| **RISK-05** | **Multi-Host Filesystem Lock Split-Brain** | High | Restrict `SentinelFileLock` strictly to `LocalDocumentStorage`; use DB atomic lease fencing + attempt-scoped S3 generation prefixes (`generations/{job_id}/`) + `If-None-Match: *` under `S3DocumentStorage`. |
