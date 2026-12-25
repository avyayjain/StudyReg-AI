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
    P1E --> P1F["Phase 1F: Backend API Readiness"]
    P1F --> P1G["Phase 1G: React + TypeScript + Vite Foundation"]
    P1G --> P1H["Phase 1H: Student-Facing MVP"]
    P1H --> P1I["Phase 1I: Integration & Release Validation"]
    P1I --> P2A["Phase 2A: RedisVL Semantic Cache & Cache Paraphrase Eval Gate"]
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

### Phase 1E implementation status

- **Phase 1E-B/C implemented:** normalized parser contracts, deterministic mock parser, extraction outcomes/provenance validation, structure reconstruction, chunking, derived-content repositories, mock embeddings, and Transaction C persistence hooks.
- **Phase 1E-D implemented:** scoped Okapi BM25 + pgvector retrieval, Reciprocal Rank Fusion (`RRF_K=60`), deterministic ordering, and pre-ranking program/institution/version/visibility/source eligibility filters.
- **Phase 1E-E implemented:** multilingual cross-encoder reranking protocol, local-only lazy adapter, bounded candidate/context configuration, provenance-preserving output validation, and explicit RRF fallback with warning telemetry.
- **Phase 1E-F implemented:** protected program-scoped cited Q&A API, untrusted evidence framing, bounded evidence context, verified citations, and safe abstention.
- **Runtime gates still open:** production PDF parser licensing/dependency decision; real E5, cross-encoder, and LLM inference benchmarks; golden-dataset retrieval/faithfulness evaluation. No model or binary downloads are authorized by this roadmap update.
- **Semantic response caching remains deferred** to Phase 2A.

1. **Docling Feasibility Gate & `DocumentParserProvider`:**
   - Reproducibly benchmark Docling vs. **PyMuPDF (`fitz`) + Tesseract (`deu+eng`)** fallback (peak RAM inside 16 GB, disk footprint inside 10 GB, 80-page runtime `<= 180s`, *Studienverlaufsplan* table accuracy).
   - Implement `DocumentParserProvider`, section/table/chunk builders, derived-content repositories (`DocumentPage`..`ChunkEmbedding`), and CPU-first `LocalE5EmbeddingProvider` (`intfloat/multilingual-e5-small`) + concrete `LLMClient` adapters (`local` / `eu_api`).
  - *Note:* Phase 1D-B completes program and applicability repositories/services independently without adding retrieval code, migrations, or dependencies.

2. **Program-Aware Hybrid BM25 + Vector Retrieval, Reranking & Benchmark Gate ([ADR-0006](./adr/0006-hybrid-bm25-vector-retrieval-and-reranking.md)):**
   - Implement independent `LexicalBM25RetrieverProvider`, `VectorRetrieverProvider` (`pgvector`), RRF `HybridRetriever` (`RetrieverProvider`), `RerankerProvider` (multilingual cross-encoder with explicit fallback to fused RRF rankings—never silent vector-only fallback—preserving immutable source text & citation metadata), and **`SemanticCacheProvider` with `NoOpSemanticCache`** default.
   - Enforce pre-filtering on all paths (`study_program_id`, `institution_id`, `regulation_version_id` / `is_current`, caller visibility, `degraded` valid-corpus handling) and configurable candidate/context limits (`BM25_TOP_K`, `VECTOR_TOP_K`, `RRF_K`, `RERANK_CANDIDATE_LIMIT`, `FINAL_CONTEXT_TOP_K`).
   - Run the reproducible 4-system bilingual DE/EN retrieval evaluation (**BM25 only** vs. **Vector only** vs. **Hybrid RRF** vs. **Hybrid RRF + Multilingual Cross-Encoder Reranker**) measuring **Recall@K**, **Precision@K**, **MRR**, **nDCG@K**, **latency**, and **RAM/VRAM/disk resource consumption**, alongside `pgvector` HNSW tuning and Scoped BM25 vs. Dockerized ParadeDB `pg_search` verification; verify **100% cross-program isolation**.
3. **Q&A, Citations & Controlled Preview Endpoints:**
   - The protected cited Q&A route `POST /api/v1/programs/{program_id}/qa` is implemented in Phase 1E-F. Remaining work includes `GET /api/v1/versions/{id}/documents`, controlled page previews, `GET /api/v1/citations/{chunk_id}`, `POST /api/v1/feedback`, and admin job diagnostics routes with strict authorization checks.
4. **Exit Criteria:** Golden Dataset and 4-system retrieval evaluation gates pass (Faithfulness ≥ 95%, Citation Match ≥ 92%, Recall@5 ≥ 88%, measurable Precision@K / MRR / nDCG@K and resource targets met by Hybrid RRF + Cross-Encoder Reranker, Safe Abstention ≥ 95%, Cross-Program Leakage = 0%, reranker-unavailable RRF fallback verified).

---

## 5. Phase 1F — Backend API Readiness

**Dependencies:** Requires Phase 1D authorization and Phase 1E ingestion/retrieval/Q&A contracts.

- Expose a program-scoped regulation catalog using the existing applicability service and SQL-side caller-visibility filtering.
- Expose sanitized document-processing status, scoped by active program, same-institution applicability, and regulation visibility.
- Keep the existing coordinator/platform-admin upload authorization unchanged; do not expose storage keys, original filenames, worker IDs, lease data, or internal exception text.
- **Exit Criteria:** Unit and PostgreSQL tests cover `401`/`403`/`404`, role/visibility filtering, cross-program and cross-institution isolation, and safe response fields. API contracts are documented and OpenAPI routes are registered.

## 6. Phase 1G — React + TypeScript + Vite Foundation

**Dependencies:** Requires Phase 1F API contracts.

- Establish React + TypeScript + Vite with Tailwind CSS, typed API client, environment configuration, test setup (Vitest + React Testing Library), and authentication-aware routing.
- Preserve the existing Python 3.11 environment; frontend npm dependencies are managed separately.
- **Exit Criteria:** Reproducible frontend install/build/test commands, API connectivity configuration, and a minimal authenticated application shell.

## 7. Phase 1H — Student-Facing MVP

- Build the membership-scoped program selector, regulation catalog, bilingual German/English Q&A workspace, verified citations, safe abstention/error states, and upload/processing status surfaces for authorized coordinators.
- Keep page-preview rendering and admin-management UI within the already defined authorization boundaries.
- **Exit Criteria:** Core student and coordinator journeys work against the protected backend APIs with no cross-program or visibility leakage.

## 8. Phase 1I — Integration & Release Validation

- Validate API/frontend integration, authentication and authorization boundaries, responsive layouts, keyboard accessibility, production build, and deployment configuration.
- Run end-to-end flows for sign-in, program selection, regulation browsing, Q&A/citations, and document status polling.
- **Exit Criteria:** Full test suite and production build pass in the existing supported environment; release and rollback instructions are documented.

## 9. Phase 2A — Production Document Ingestion, Real RAG Activation & Optional RedisVL Semantic Cache

- **Production Document Ingestion & Real RAG Activation (Implemented):**
  - Implemented `PdfPlumberTesseractParser` (`pdfplumber` + `pypdfium2` + `pytesseract` `deu+eng`) behind `DocumentParserProvider` (`PARSER_PROVIDER=pdfplumber_tesseract|pdfplumber|mock`, `OCR_MODE=auto|never|always`, `TESSERACT_CMD`).
  - Implemented `IngestionDocumentProcessor` and `create_ingestion_processor(settings)` wiring real PDF parsing, OCR, reconstruction, chunking, embeddings, and 150 DPI PNG preview promotion into `SingleJobExecutor` / `IngestionWorker` (with `session.flush()` before derived-content persistence in Transaction C).
  - Connected `ProgramsPage` frontend document status inspection with live polling while `pending`/`processing`.

**Semantic Cache Sub-Stage (Planned — Optional RedisVL Semantic Cache):** Requires Phase 1E `SemanticCacheProvider` port + Phase 1F Golden Q&A baseline.

- Add `RedisSemanticCacheAdapter` using `redisvl.extensions.cache.llm.SemanticCache` + Redis Stack Docker service (`maxmemory`, `volatile-ttl`), reusing the single `EmbeddingProvider` vector without loading a second vectorizer model.
- Enforce metadata filter tags (`program_id`, `effective_scope_hash`, `permission_scope_hash`, `language`, `corpus_fingerprint`, model/prompt versions), PII/sensitive exclusions, instant `corpus_fingerprint` invalidation on ingestion/version changes, and fail-open degradation.
- **Exit Criteria:** Paraphrase false-hit rate `< 1%`, cache hit p95 ≤ 250 ms, zero cross-program/stale-version cache leaks, fail-open verified with Redis offline.

---

## 10. Phase 2B — Bounded Multi-Regulation Reasoning, Cross-Reference Intelligence & Visual Citations

**Status:** Implemented and committed (`1c3a4e96f85759bcb22db8fa9ef07f9c9b4e70d4`); Alembic migration `2b01a1b2c3d4` is verified applied (`head`) in the local PostgreSQL database.

- **Cross-Reference Intelligence (`src/studyreg/crossref/`, `RegulationCrossReference`):** Deterministic German/English extraction (`§`, `Artikel`, `Anlage`, `Section`, `Article`, `Appendix`, `AMENDS`/`SUPERSEDES`/`REPEALS`/`TRANSITIONAL_RULE_FOR`), same-institution target resolution, and typed graph persistence (`CrossReferenceRepository`, `CrossReferenceService`).
- **Bounded Multi-Regulation Reasoning (`CrossReferenceOrchestrator`):** Pure-Python deterministic state-machine traversal (`max_hops=2`, `max_references_per_hop=5`, `max_graph_nodes=15`), cycle detection, mandatory per-hop authorization/applicability/effective-date enforcement, and conflict/amendment detection integrated into `QuestionAnsweringService`.
- **Visual Citations (`GET /api/v1/citations/{chunk_id}`, `GET .../pages/{page_number}/preview`, `VisualCitationViewer`):** Persisted `PDF_POINTS_TOP_LEFT` bounding boxes for paragraphs and tables (`Chunk.chunk_metadata["visual_regions"]`) and page dimensions/rotation (`DocumentPage.extraction_metadata`), served via protected endpoints and rendered with responsive SVG overlays in React.

---

## 11. Phase 2C — RAG Evaluation, Golden Dataset & Runtime Readiness

**Status:** Harness implemented and tested; real-world quality gates remain `NOT_RUN` pending a representative annotated regulation dataset and local ML model artifacts/dependencies.

- **Golden Dataset (`src/studyreg/eval/dataset.py`, `eval/schema/golden_dataset.schema.json`, `eval/examples/synthetic_golden_dataset.json`):** Versioned DE/EN schema with SHA-256 fingerprinting, duplicate-ID checks, provenance fields, and synthetic-only example template.
- **4-Mode Retrieval & Q&A Evaluation (`src/studyreg/eval/retrieval_runner.py`, `qa_runner.py`, `metrics.py`, `resources.py`):** Evaluates `bm25_only`, `vector_only`, `hybrid_rrf`, and `hybrid_rrf_rerank` using production `build_retrieval_scope()` and `QuestionAnsweringService`, measuring Recall@1/3/5, Precision@5, MRR, nDCG@5, p50/p95 latency, fallback rate, RSS/VRAM/disk footprint, citation match, deterministic faithfulness, safe abstention, and cross-program leakage.
- **Runtime Readiness & Reproducible CLI (`src/studyreg/eval/readiness.py`, `reporting.py`, `__main__.py`):** `python -m studyreg.eval <validate-dataset|runtime-readiness|run-retrieval|run-qa|report>` generating `report.json` and `report.md` under `eval/outputs/<run_id>/` (gitignored) with explicit `PASS | FAIL | NOT_RUN` gates.

---

## 12. Phase 2D — Corpus Development & Real-World Evaluation

**Status:** Governance, validation, subgroup reporting, and documentation implemented; official PDF acquisition, 40–60 human-verified gold annotations, real-model evaluation, and evidence-based remediation remain blocked pending external official documents, redistribution review, human annotation, and approved ML runtime installation.

- **2D-A Corpus Governance (`src/studyreg/eval/corpus.py`, `eval/corpus/`, `docs/CORPUS_GOVERNANCE.md`, `docs/ANNOTATION_HANDBOOK.md`):** Versioned source registry schema, offline SHA-256 & path-safety validator, `validate-corpus` CLI command, `.gitignore` rules for `eval/corpus/{raw,processed,annotations}/`, and `CorpusSourceMapping` DB UUID binding helper.
- **2D-B / 2D-C Official Corpus & Gold Dataset (Blocked on External Inputs):** Target 6–10 verified official regulation PDFs (2+ institutions, 3+ programmes) and 40–60 human-verified gold cases using existing `GoldenEvaluationCase`. Zero synthetic cases or fabricated provenance are mixed into real gold datasets.
- **2D-D Evaluation Reporting Extensions (`src/studyreg/eval/reporting.py`):** Added `corpus_version`, `execution_disclosure` (synthetic vs official; mock vs local inference), and `subgroup_breakdowns` (`language`, `institution_id`, `study_program_id`, `answerability`, `case_type`).
- **2D-E Evidence-Based Remediation (Pending Real Evaluation Failures):** No speculative architectural changes made; remediation waits for actual official-corpus evaluation failures.

---

## 13. Phase 2E — Official Corpus Acquisition & Gold Dataset Preparation

**Status:** Authoritative source discovery registry (7 entries across HTW Berlin & TU Berlin), manual acquisition checklist, offline PDF inspection/import helper (`inspect-pdf`), and readiness/leakage-free split auditor (`audit-dataset`) implemented. Raw PDF download, PostgreSQL ingestion, and 40–60 two-reviewer gold annotations remain blocked pending manual PDF download (outbound HTTP is blocked in sandbox) and human reviewers.

---

## 14. Scalability Stage 2 & Stage 3 (Horizontal Scaling, Shared S3 Storage & VLM Polish)

| Scalability Stage | Trigger Condition | Key Architecture Deliverables |
| :--- | :--- | :--- |
| **Stage 2 — Departmental Multi-Replica** | Multiple API replicas needed for availability/RPS, or dedicated worker nodes needed for OCR load isolation | `S3DocumentStorage` (MinIO / EU S3) implementing `DocumentStorage` for PDFs & `generations/{job_id}/` previews; PgBouncer transaction pooling (`prepare_threshold=None`); Redis distributed API rate limiting; worker CPU/RAM cgroups + provider `asyncio.Semaphore` concurrency caps; OpenTelemetry metrics/tracing; automated load tests (`k6`/`Locust`) |
| **Stage 3 — Institution-Wide HA & Multimodal VLM** | High read concurrency across all university faculties, multi-tenant SLA, or complex flowchart demand | PostgreSQL read replicas for retrieval queries (primary handles jobs/writes); partitioned/archived `query_logs` & `security_audit_logs`; HNSW index retuning; optional VLM diagram/flowchart enrichment; automated encrypted backups (`pg_basebackup`/WAL + S3 versioning/replication) & institutional DPIA sign-off |
