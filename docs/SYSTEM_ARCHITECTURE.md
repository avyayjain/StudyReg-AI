# StudyReg AI — System Architecture & Platform Blueprint

- **Document Status:** Revised v2.0 (Phase 1C Modular Multi-Program Architecture)
- **Architecture Style:** Standalone React SPA + FastAPI Modular Monolith (Clean Architecture / Ports & Adapters) + PostgreSQL 15 / `pgvector` 1.0.0 + Optional Redis Stack (`SemanticCache`) + Pluggable Storage (`Local` / S3)
- **Related ADRs:** [ADR-0001](./adr/0001-modular-architecture-and-provider-abstractions.md), [ADR-0002](./adr/0002-redis-semantic-caching.md), [ADR-0003](./adr/0003-program-scoped-data-and-retrieval.md), [ADR-0004](./adr/0004-authentication-and-authorization.md), [ADR-0005](./adr/0005-horizontal-scalability-and-shared-storage.md)

---

## 1. Architectural Vision & Evolution Principles

StudyReg AI is evolving from a single-program regulation assistant into a **modular, horizontally scalable, multi-program university platform**:

1. **Zero Hardcoded Programs (`StudyProgram` First-Class):** Academic programs such as **MPMD**, **MBS**, and future programs exist strictly as database records linked via M:N applicability (`program_specific`, `shared`, `institution_wide`)—never hardcoded in application conditionals.
2. **Clean Architecture / Ports & Adapters Inside a Modular Monolith:** Domain rules and application use cases depend only on Python `Protocol` ports (`EmbeddingProvider`, `LLMClient`, `SemanticCacheProvider`, `DocumentParserProvider`, `RetrieverProvider`, `RerankerProvider`, `IdentityProvider`, `DocumentStorage`). No complex external plugin framework (`entry_points`) is introduced.
3. **PostgreSQL as Single Source of Truth + Fail-Open Optional Redis Cache:** PostgreSQL 15 (`pgvector` 1.0.0 + `tsvector`) remains the authoritative ACID store for programs, applicability, regulations, chunks, RBAC memberships, `ingestion_jobs`, and audit logs. Redis Stack (`redisvl` `SemanticCache`) is an optional, strictly scoped, fail-open cache adapter defaulting to `NoOpSemanticCache` in lightweight deployments.
4. **Phased Scalability Without Premature Microservices:** Retain a stateless FastAPI modular monolith + decoupled worker processes with clear upgrade paths to PgBouncer, S3-compatible object storage, and read replicas.

---

## 2. Current Codebase Inventory vs. Planned Phase 1C–2 Extensions

| Layer / Package | Implemented Baseline (Phase 0 – Stage 2C-C3) | Planned Extensions (Phase 1D–2 & Stage 2+) |
| :--- | :--- | :--- |
| **Config** (`src/studyreg/config/`) | `Settings` (`settings.py`), DB pool safety (`<= 10`), `EU_API_BASE_URL` strict checks, worker/reconciliation settings | Add `CACHE_*`, `AUTH_*` (`OIDC_*`), `STORAGE_PROVIDER`, `S3_*`, `PARSER_PROVIDER`, provider concurrency limits |
| **Database & Migrations** (`db/`, `alembic/`) | `f942459f5664` head: 14+ tables, composite FKs, `upload_intents`, lease-fenced `ingestion_jobs`, `source_documents` corpus/preview pointers, `query_logs`, `feedback` | Next migration (Phase 1D): `study_programs`, `program_regulation_applicability`, `users`, `user_program_memberships`, `security_audit_logs`, `corpus_fingerprints`, `regulations.applicability_scope`/`visibility`, `query_logs.study_program_id` |
| **Domain** (`src/studyreg/domain/`) | Pure helpers partially inside services/validators | Dedicated pure-Python rules: applicability resolution, RBAC membership evaluation, `[Cx]` verification, cache-scope key builder |
| **Providers** (`src/studyreg/providers/`) | `EmbeddingProvider`, `LLMClient`, mocks, `factory.py`, sanitized `ProviderError` hierarchy, `OutboundLLMRequest` | `LocalE5EmbeddingProvider`, `LocalLLMClient` / `EUAPILLMClient`, **`SemanticCacheProvider`** (`NoOpSemanticCache`, `RedisSemanticCacheAdapter`), provider `health_check()` & retry/semaphore wrappers |
| **Security & Auth** (`src/studyreg/security/`) | `scrub_pii`, `is_valid_iban`, `PIISafeLoggingFilter`, `require_admin` (`ADMIN_API_TOKEN` bootstrap on upload) | **`IdentityProvider`** (OIDC/JWKS + dev adapter), **`AuthorizationPolicy`** (RBAC + multi-program checks), worker service-to-service auth, audit logger |
| **Storage** (`src/studyreg/storage/`) | `DocumentStorage` + `LocalDocumentStorage` (upload staging, immutable PDFs, job scratch, immutable `generations/{job_id}/`, sentinel locks, bounded resumable scanners) | Stage 2: `S3DocumentStorage` implementing `DocumentStorage` for PDFs & page PNGs across multiple hosts |
| **Ingestion & Worker** (`ingestion/`, `worker/`) | Complete worker loop (`IngestionWorker`), `SingleJobExecutor` (Flows A/B/C), `RetryAllocationService`, `ReconciliationService`, `scripts/reconcile_storage.py` | **`DocumentParserProvider`** (benchmark-gated Docling + PyMuPDF/Tesseract fallback), section/table/chunk builders, derived repositories, cache fingerprint bump on Tx C |
| **Retrieval & RAG** (`retrieval/`) | Empty placeholder | **`RetrieverProvider`**, **`RerankerProvider`**, program-aware hybrid search, single-embed cache-first orchestration, LangGraph Phase 2B hopper |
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
| **`DocumentParserProvider`** *(New Port)* | `ingestion/parsers/base.py` | `PyMuPDFTesseractParser` *(baseline fallback)*, `DoclingParserAdapter` *(benchmark-gated)* | Page-level triage (`native_text`/`ocr`/`mixed`), structured JSONB tables, zero active JS execution, per-page OCR scratch purge |
| **`RetrieverProvider`** *(New Port)* | `retrieval/base.py` | `PostgresHybridRetriever` *(Phase 1E)* | Program-aware applicability + visibility + degraded-doc SQL filtering (`pgvector` + DE/EN `tsvector` + RRF); no raw commit ownership |
| **`RerankerProvider`** *(New Port)* | `retrieval/rerank/base.py` | `HeuristicLegalReranker` *(default CPU)*, `CPUCrossEncoderReranker` *(optional)* | Deterministic score boosts for exact `§`/module hits; strict CPU latency cap |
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

### Key New / Extended Tables (Planned Phase 1D-A Migration)
1. **`studyreg.study_programs`**: `id`, `institution`, `program_code` (unique per institution, e.g., `MPMD`, `MBS`), `title`, `degree_type`, `faculty`, `default_language`, `corpus_fingerprint` (updated in-transaction on corpus/link/version changes), `is_active`, timestamps.
2. **`studyreg.program_regulation_applicability`**: `(study_program_id, regulation_id)` PK/unique, `regulation_applicability_scope` (composite FK referencing `regulations(id, applicability_scope)` with `CHECK (regulation_applicability_scope IN ('program_specific', 'shared'))` plus partial unique index `uq_pra_single_program_specific` enforcing max `1` link for `'program_specific'`), `is_primary`, `effective_from`, `effective_to`, `notes`, `created_at` (`ON DELETE RESTRICT`). Replaces any 1:1 program assumption while enforcing:
   - `program_specific`: exact explicit link (`== 1` program),
   - `shared`: explicit multi-program links (`>= 2` programs, validated in service/domain/trigger before publishing),
   - `institution_wide`: `0` rows in `program_regulation_applicability` (DB-blocked via `CHECK` + composite FK), applying across active programs of that `institution`.
3. **`studyreg.regulations` additions**:
   - `applicability_scope`: `'program_specific' | 'shared' | 'institution_wide'` (plus `UniqueConstraint("id", "applicability_scope")` supporting the composite FK above)
   - `visibility`: `'public' | 'program_members' | 'staff_only' | 'admin_only'` (under login-required pilot default `AUTH_ALLOW_ANONYMOUS_PUBLIC=False`, `'public'` alone never grants unauthenticated anonymous access)
   - `institution_corpus_version` / fingerprint tracking.
4. **`studyreg.users` & `studyreg.user_program_memberships`**:
   - `users`: `id`, `issuer`, `external_subject`, `unique(issuer, external_subject)`, `global_role` (`student | faculty | program_coordinator | platform_admin`), `is_active`, minimal GDPR metadata.
   - `user_program_memberships`: `(user_id, study_program_id)` unique, `program_role` (`student | faculty | program_coordinator`), `granted_by_user_id`, `expires_at`, timestamps.
5. **`studyreg.security_audit_logs`**: append-only (`actor_user_id`, `actor_type`, `action`, `target_type`, `target_id`, `study_program_id`, `outcome`, `sanitized_details` JSONB, `created_at`).
6. **`studyreg.query_logs` addition**: nullable `study_program_id` FK (`ON DELETE RESTRICT`) + `cache_hit` (`boolean`, default `false`) + `cache_scope_hash`.

---

## 6. Three-Stage Phased Scalability Plan

| Dimension | Stage 1: Single-Host Pilot (Current Target) | Stage 2: Multi-Instance Departmental | Stage 3: Institution-Wide HA |
| :--- | :--- | :--- | :--- |
| **API Tier** | 1 modular monolith FastAPI process (`Uvicorn`) | N stateless FastAPI replicas behind reverse proxy (`Nginx`/`Traefik`) | Auto-scaled stateless FastAPI fleet |
| **Worker Tier** | 1 worker loop (`MAX_WORKERS=2`, `CPU_THREAD_LIMIT=4`) | Dedicated OCR/Docling worker replicas isolated with CPU/RAM cgroups | Autoscaled worker pool by `ingestion_jobs` queue depth |
| **Database & Pooling** | PostgreSQL 15 + `pgvector` (`DB_POOL_SIZE+OVERFLOW <= 10`) | PgBouncer (transaction pooling; `psycopg` `prepare_threshold=None`) | Primary PostgreSQL (writes/jobs) + streaming Read Replica(s) for retrieval + partitioned `query_logs` / `security_audit_logs` |
| **Vector & FTS Indexing** | Exact/benchmark-validated HNSW + DE/EN GIN `tsvector` | HNSW `ef_search` tuning + `pg_stat_statements` slow-query monitoring | Partitioned/per-visibility partial indexes + iterative HNSW recall benchmarking |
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
