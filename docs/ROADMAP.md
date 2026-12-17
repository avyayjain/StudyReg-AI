# StudyReg AI — Phased Development & Scalability Roadmap

**Document Status:** Revised v2.0 (Phase 1C Platform & Scalability Roadmap)

**Delivery Strategy:** Incremental, evaluation-gated milestones preserving existing Phase 0–1B foundations without premature distributed bloat.

---

## 1. Roadmap Overview

```mermaid
flowchart LR
    P0["Phase 0-1B: DB, Storage, Upload, Worker Loop & Reconciler (Done)"] --> P1C["Phase 1C: Platform Architecture & ADRs (Current Doc Revision)"]
    P1C --> P1D["Phase 1D: StudyProgram Data Model, RBAC/OIDC Auth & Audit"]
    P1D --> P1E["Phase 1E: PDF Extractors (Docling Gate), Hybrid Search & Grounded Q&A API"]
    P1E --> P1F["Phase 1F: React Multi-Program UI & MVP E2E Gate"]
    P1F --> P2A["Phase 2A: RedisVL Semantic Cache & Cache Paraphrase Eval Gate"]
    P2A --> P2B["Phase 2B: LangGraph Multi-Hop Amendments & BBox Citations"]
    P2B --> S2["Scalability Stage 2-3: S3 Storage, PgBouncer, Read Replicas & VLM"]
```

---

## 2. Completed Baseline (Phase 0 through Phase 1B Stage 2C-C3)

- **Phase 0 & 1B Schema Foundation (`f942459f5664` head):** 14+ tables including `regulations`, `regulation_versions`, `source_documents`, `document_pages`, `sections`, `paragraphs`, `document_tables`, `chunks`, `chunk_elements`, `chunk_embeddings` (`Vector(384)`), `ingestion_jobs`, `ingestion_events`, `upload_intents`, `query_logs`, `feedback`.
- **Security & Provider Contracts:** `Settings` validation, `EmbeddingProvider` / `LLMClient` protocols + mocks + `OutboundLLMRequest`, `scrub_pii`, `PIISafeLoggingFilter`, least-privilege `studyreg_app` vs. `studyreg_migrator`.
- **Upload & Worker Control Loop (`Stage 2A–2C-C3`):** `LocalDocumentStorage` (upload staging, immutable PDFs, job scratch, attempt-scoped `generations/{job_id}/`, sentinel locking), `UploadOrchestrationService`, fail-closed `POST /api/v1/admin/documents/upload`, lease-fenced `IngestionWorker`, `SingleJobExecutor` (Flows A/B/C), `RetryAllocationService`, and bounded resumable `ReconciliationService` + `scripts/reconcile_storage.py`.

---

## 3. Proposed Next Implementation Stage: Phase 1D — Multi-Program Domain, RBAC & Audit Foundation

**Why Next (Dependencies):** Multi-program applicability (`StudyProgram`), user/program memberships, and OIDC/RBAC permissions alter SQL retrieval filters, cache scope keys, and API authorization dependencies. Splitting Phase 1D into four sequential, test-gated sub-stages ensures schema integrity, applicability invariants, auth isolation, and auditability land cleanly before Phase 1E retrieval and Q&A endpoints.

```mermaid
flowchart LR
    D1A["1D-A: Domain & DB Design"] --> D1B["1D-B: Program & Applicability Services"]
    D1A --> D1C["1D-C: AuthN, AuthZ & Worker Identity"]
    D1B --> D1C
    D1B --> D1D["1D-D: Audit Logging & Protected APIs"]
    D1C --> D1D
```

### Stage 1D-A — Domain and Database Design
- **Dependencies:** Existing Phase 1B schema head (`f942459f5664`).
- **Scope:**
  - Pure-Python domain rules (`src/studyreg/domain/`): 3-way applicability validation distinguishing draft/inactive vs. activated/published records (`program_specific == 1`, `shared >= 2`, `institution_wide == 0`), typed validation errors, and deterministic canonical effective `corpus_fingerprint` calculation (`sha256(f"program:{program_fp}|institution:{inst_fp}")`).
  - One Alembic migration upgrading cleanly from `f942459f5664` (plus ORM models):
    - Create `institutions` (`id`, `name` UNIQUE, `is_active`, `corpus_fingerprint` `VARCHAR(64)` SHA-256(b""), timestamps; no `institution_code`), backfill one row per distinct existing `regulations.institution`, populate `regulations.institution_id` (`NOT NULL`), verify zero NULLs, and drop legacy `regulations.institution` string column (downgrade restores `regulations.institution` first).
    - Create `study_programs` (`institution_id` FK `RESTRICT`, `program_code` unique within institution, `(id, institution_id)` candidate key, `corpus_fingerprint` `VARCHAR(64)` SHA-256(b"")).
    - Extend `regulations` (`applicability_scope`, `visibility`, `(id, institution_id, applicability_scope)` candidate key; zero `corpus_fingerprint` column on `regulations`).
    - Create `program_regulation_applicability` (same-institution + scope composite FKs, `CHECK (regulation_applicability_scope IN ('program_specific', 'shared'))`, partial unique index `uq_pra_single_program_specific`).
    - Create `users` (`issuer`, `external_subject`, unique `(issuer, external_subject)`, `global_role` nullable `'platform_admin'` only, no email/display name), `user_program_memberships` (`role`, `status`, `granted_by_user_id` `SET NULL`, `granted_at`, `expires_at > granted_at`, unique `(user_id, study_program_id)`), `security_audit_logs` (with human vs. non-human actor CHECK and audit indexes), and nullable `query_logs.study_program_id`.
- **Acceptance Criteria:** Upgrade/downgrade verified on live PostgreSQL 15 preserving historical rows; live SQL tests verify cross-institution rejection, `institution_wide` zero-link enforcement, `uq_pra_single_program_specific`, unique constraints, and pure-Python domain unit coverage.

### Stage 1D-B — Program / Applicability Repositories and Services
- **Dependencies:** Stage 1D-A schema & domain models.
- **Scope:**
  - Repositories (`InstitutionRepository`, `StudyProgramRepository`, `ProgramApplicabilityRepository`) and `ProgramAdminService` serializing applicability/publication updates by locking the parent `regulations` row (`FOR UPDATE`) inside the transaction, enforcing `shared >= 2` / `program_specific == 1` at activation/publication.
  - Atomic in-transaction updates to affected `study_programs.corpus_fingerprint` (`program_specific`/`shared`) or `institutions.corpus_fingerprint` (`institution_wide`) on applicability, version activation, or Transaction C commits (post-commit Redis invalidation remains async best-effort).
- **Acceptance Criteria:** Integration tests onboard `MPMD`, `MBS`, and an arbitrary 3rd program purely via service calls with zero code edits; cross-institution links and invalid cardinalities fail cleanly; concurrent applicability updates serialize safely.

### Stage 1D-C — Authentication and Authorization
- **Dependencies:** Stage 1D-A & Stage 1D-B.
- **Scope:**
  - `IdentityProvider` protocol (`OIDCJWKSIdentityProvider` with asymmetric allowlist & cached remote JWKS + non-prod `DevTokenIdentityProvider` selected via canonical `AUTH_PROVIDER` and blocked in production), strict `exp`/`nbf`/`iss`/`aud`/`sub` validation with `<= 60s` clock skew, and login-required default (`AUTH_ALLOW_ANONYMOUS_PUBLIC=False`; `visibility == 'public'` alone never unlocks anonymous access).
  - Database-authoritative `UserRepository` (atomic PostgreSQL `ON CONFLICT` first-login provisioning with `global_role=None`; initial `platform_admin` requires trusted operator bootstrap), read-only `UserProgramMembershipRepository`, and `IdentityResolutionService` rejecting inactive DB users and ignoring untrusted IdP role claims.
  - Pure `AuthorizationPolicy` across `platform_admin`, `program_coordinator`, `faculty`, `student`, explicit `AnonymousPrincipal`, and `WorkerServicePrincipal` (`admin_only` stays `platform_admin`-only; coordinator draft access deferred).
  - `WorkerIdentityProvider` (`OIDCWorkerIdentityProvider` validating dedicated `WORKER_OIDC_AUDIENCE`, client allowlist, and narrow scopes, strictly separate from `studyreg_app` DB role, lease-fencing `worker_id`, and bootstrap `ADMIN_API_TOKEN`) + reusable FastAPI auth dependencies (`require_admin` preserved unchanged until Stage 1D-D).
- **Acceptance Criteria:** Contract, unit, and PostgreSQL integration tests verify OIDC/JWKS key rotation & failures (`401`/`503`), atomic concurrent first-login resolution, all 4 human roles + membership expiry/status isolation, `worker_service` separation, anonymous opt-in guards, and unchanged `/api/v1/admin/documents/upload` bootstrap auth.

### Stage 1D-D — Audit Logging and Protected APIs *(Completed)*
- **Dependencies:** Stage 1D-B & Stage 1D-C.
- **Scope:**
  - `SecurityAuditLogRepository` & `SecurityAuditService` writing append-only events (`actor_type`: `human_user | worker_service | reconciler_job | break_glass_token`) into `security_audit_logs`, plus PostgreSQL-enforced append-only privileges (`SELECT, INSERT` for `studyreg_app`; `UPDATE, DELETE, TRUNCATE` revoked from `studyreg_app` and `PUBLIC`).
  - `MembershipAdministrationService` & Platform Administrator endpoints (`GET/POST /api/v1/admin/users/{user_id}/memberships`, `PATCH /api/v1/admin/users/{user_id}/memberships/{membership_id}`) executing membership mutations and `membership.*` audits atomically in single PostgreSQL transactions.
  - Protected REST routes: `/api/v1/me`, `/api/v1/programs*`, `/api/v1/admin/institutions`, `/api/v1/admin/programs` (GET/POST), `/api/v1/admin/audit-logs`, and upgrading `POST /api/v1/admin/documents/upload` to authorize `platform_admin` / assigned `program_coordinator` principals with `document.uploaded` audit capture (keeping `ADMIN_API_TOKEN` dormant and rejected on ordinary endpoints).
- **Acceptance Criteria:** End-to-end PostgreSQL FastAPI tests verify RBAC enforcement across all endpoints, unauthenticated `401` default, runtime PostgreSQL `UPDATE`/`DELETE`/`TRUNCATE` denial on `security_audit_logs`, atomic rollback when audit writes fail, zero tokens/secrets/unnecessary PII in `security_audit_logs`, and full audit trail capture for uploads, program creation, and membership changes.

---

## 4. Phase 1E — Multimodal Ingestion Extractors, Hybrid Retrieval & Core Q&A API

**Dependencies:** Requires Phase 1D (`StudyProgram` applicability + visibility SQL scopes) + Phase 1E benchmark gates.

### Phase 1E-B/C implementation status

- **Phase 1E-B implemented:** normalized parser contracts, deterministic mock parser, extraction outcomes and provenance validation.
- **Phase 1E-C mock-driven ingestion implemented:** deterministic section/paragraph/table reconstruction, structure-aware chunking, derived-content repositories, mock embeddings, and Transaction C persistence hooks are implemented and covered by unit/PostgreSQL tests.
- **Production parser adapter blocked:** PyMuPDF/Docling dependencies are not installed and licensing approval is unresolved.
- **Real multilingual E5 adapter blocked:** `sentence-transformers`/model weights are unavailable locally; the local adapter fails explicitly without downloading and the mock provider remains test-only.
- **Hybrid retrieval and Q&A remain deferred:** RRF, reranking, semantic cache and question answering are not part of this implementation.

1. **Docling Feasibility Gate & `DocumentParserProvider`:**
   - Reproducibly benchmark Docling vs. **PyMuPDF (`fitz`) + Tesseract (`deu+eng`)** fallback (peak RAM inside 16 GB, disk footprint inside 10 GB, 80-page runtime `<= 180s`, *Studienverlaufsplan* table accuracy).
   - Implement `DocumentParserProvider`, section/table/chunk builders, derived-content repositories (`DocumentPage`..`ChunkEmbedding`), and CPU-first `LocalE5EmbeddingProvider` (`intfloat/multilingual-e5-small`) + concrete `LLMClient` adapters (`local` / `eu_api`).
  - *Note:* Phase 1D-B completes program and applicability repositories/services independently without adding retrieval code, migrations, or dependencies.

2. **Program-Aware Hybrid BM25 + Vector Retrieval, Reranking & Benchmark Gate ([ADR-0006](./adr/0006-hybrid-bm25-vector-retrieval-and-reranking.md)):**
   - Implement independent `LexicalBM25RetrieverProvider`, `VectorRetrieverProvider` (`pgvector`), RRF `HybridRetriever` (`RetrieverProvider`), `RerankerProvider` (multilingual cross-encoder with explicit fallback to fused RRF rankings—never silent vector-only fallback—preserving immutable source text & citation metadata), and **`SemanticCacheProvider` with `NoOpSemanticCache`** default.
   - Enforce pre-filtering on all paths (`study_program_id`, `institution_id`, `regulation_version_id` / `is_current`, caller visibility, `degraded` valid-corpus handling) and configurable candidate/context limits (`BM25_TOP_K`, `VECTOR_TOP_K`, `RRF_K`, `RERANK_CANDIDATE_LIMIT`, `FINAL_CONTEXT_TOP_K`).
   - Run the reproducible 4-system bilingual DE/EN retrieval evaluation (**BM25 only** vs. **Vector only** vs. **Hybrid RRF** vs. **Hybrid RRF + Multilingual Cross-Encoder Reranker**) measuring **Recall@K**, **Precision@K**, **MRR**, **nDCG@K**, **latency**, and **RAM/VRAM/disk resource consumption**, alongside `pgvector` HNSW tuning and Scoped BM25 vs. Dockerized ParadeDB `pg_search` verification; verify **100% cross-program isolation**.
3. **Q&A, Citations & Controlled Preview Endpoints:**
   - Implement `GET /api/v1/versions/{id}/documents`, `GET /api/v1/documents/{id}/pages/{page}/preview`, `POST /api/v1/query`, `GET /api/v1/citations/{chunk_id}`, `POST /api/v1/feedback`, and admin job diagnostics routes with strict authorization checks.
4. **Exit Criteria:** Golden Dataset and 4-system retrieval evaluation gates pass (Faithfulness ≥ 95%, Citation Match ≥ 92%, Recall@5 ≥ 88%, measurable Precision@K / MRR / nDCG@K and resource targets met by Hybrid RRF + Cross-Encoder Reranker, Safe Abstention ≥ 95%, Cross-Program Leakage = 0%, reranker-unavailable RRF fallback verified).

---

## 5. Phase 1F — React Multi-Program Frontend & MVP Pilot Gate

**Dependencies:** Requires Phase 1E typed OpenAPI endpoints.

- Build standalone **React + TypeScript + Vite + Tailwind CSS** SPA: OIDC sign-in flow, membership-scoped program selector, Q&A workspace, side-by-side citation & rendered PNG preview inspector, legal disclaimer, feedback capture, and Coordinator/Platform Admin management views.
- Verify frontend unit tests + Playwright/REST integration flows + p95 latency ≤ 6.0s at 10 concurrent users.

---

## 6. Phase 2A — Optional RedisVL Semantic Cache & Observability Hardening

**Dependencies:** Requires Phase 1E `SemanticCacheProvider` port + Phase 1F Golden Q&A baseline.

- Add `RedisSemanticCacheAdapter` using `redisvl.extensions.cache.llm.SemanticCache` + Redis Stack Docker service (`maxmemory`, `volatile-ttl`), reusing the single `EmbeddingProvider` vector without loading a second vectorizer model.
- Enforce metadata filter tags (`program_id`, `effective_scope_hash`, `permission_scope_hash`, `language`, `corpus_fingerprint`, model/prompt versions), PII/sensitive exclusions, instant `corpus_fingerprint` invalidation on ingestion/version changes, and fail-open degradation.
- **Exit Criteria:** Paraphrase false-hit rate `< 1%`, cache hit p95 ≤ 250 ms, zero cross-program/stale-version cache leaks, fail-open verified with Redis offline.

---

## 7. Phase 2B — LangGraph Multi-Regulation Reasoning & Visual Citations

**Dependencies:** Requires Phase 1E/2A stable baseline.

- Introduce **LangChain + LangGraph** behind the orchestration boundary for multi-hop cross-reference resolution across `institution_wide` APO + `program_specific` FPO + *Änderungssatzungen* (*Übergangsbestimmungen*).
- Add bounding-box (`bbox`) coordinate storage for cited PDF page highlights and admin evaluation/cache-analytics views in React.

---

## 8. Scalability Stage 2 & Stage 3 (Horizontal Scaling, Shared S3 Storage & VLM Polish)

| Scalability Stage | Trigger Condition | Key Architecture Deliverables |
| :--- | :--- | :--- |
| **Stage 2 — Departmental Multi-Replica** | Multiple API replicas needed for availability/RPS, or dedicated worker nodes needed for OCR load isolation | `S3DocumentStorage` (MinIO / EU S3) implementing `DocumentStorage` for PDFs & `generations/{job_id}/` previews; PgBouncer transaction pooling (`prepare_threshold=None`); Redis distributed API rate limiting; worker CPU/RAM cgroups + provider `asyncio.Semaphore` concurrency caps; OpenTelemetry metrics/tracing; automated load tests (`k6`/`Locust`) |
| **Stage 3 — Institution-Wide HA & Multimodal VLM** | High read concurrency across all university faculties, multi-tenant SLA, or complex flowchart demand | PostgreSQL read replicas for retrieval queries (primary handles jobs/writes); partitioned/archived `query_logs` & `security_audit_logs`; HNSW index retuning; optional VLM diagram/flowchart enrichment; automated encrypted backups (`pg_basebackup`/WAL + S3 versioning/replication) & institutional DPIA sign-off |
