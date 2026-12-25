# StudyReg AI — Functional, Non-Functional & Security Requirements

**Document Status:** Revised v2.0 (Phase 1C Multi-Program Platform Revision)

**Scope:** Core RAG Foundation, Multi-Program Governance, RBAC, Semantic Caching, and Scalability Stages

---

## 1. Functional Requirements

### 1.1 Document Ingestion & Multimodal Extraction (`FR-ING`)

| ID | Requirement | Target Stage | Priority | Acceptance / Verification Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **FR-ING-01** | **PDF Upload & Metadata Registration:** Authorized coordinators/admins can upload PDFs targeting a `RegulationVersion` (and applicable programs) with `language`, `document_type`, and validated `original_filename`. | Implemented (`upload` route) / Extended (RBAC scope) | Must | Endpoint enforces authz, size cap, `%PDF-` magic header, SHA-256 deduplication per `RegulationVersion`, durable `upload_intents`, and Transaction A registration (`202 Accepted`). |
| **FR-ING-02** | **Page-Level Extraction Routing:** Every page is inspected individually (`native_text`, `ocr`, `mixed`) without assuming uniform text extractability. | Phase 1 Extraction | Must | 100% of image-only pages trigger OCR; clean digital pages avoid unnecessary OCR degradation. |
| **FR-ING-03** | **German/English OCR Processing:** Scanned/low-text pages rasterize at ≥ 300 DPI inside job scratch (`ocr_scratch/` deleted per page), preprocess, and run Tesseract `deu+eng` preserving `ä, ö, ü, ß` and `§`. | Phase 1 Extraction | Must | Clean 300 DPI German regulatory scans achieve ≤ 5% CER with `§` and umlauts intact. |
| **FR-ING-04** | **Layout-Aware Prose & Legal Hierarchy Parsing:** Preserve multi-column reading order, strip headers/footers, and build nested `Section` trees (`Teil`, `§ X`, `Abs. Y`, `Anlage Z`) + verbatim `Paragraph` rows. | Phase 1 Extraction | Must | Chunks carry accurate `section_path`; composite FKs enforce same-document consistency. |
| **FR-ING-05** | **Structured Table Extraction:** Detect curriculum/module tables (`document_tables`) and serialize structured JSONB cells (`headers`, `rows`, `merged_cells`) + Markdown, splitting oversized tables along row boundaries with repeated headers. | Phase 1 Extraction | Must | Table queries return intact row/column associations without scrambled merged cells. |
| **FR-ING-06** | **Diagram & Embedded Figure Indexing:** Capture figure captions, surrounding text, and embedded raster OCR text paired with 150 DPI page preview PNGs. | Phase 1 (VLM enrichment Phase 3) | Must (P1) / Should (P3 VLM) | Figure/diagram queries retrieve caption/OCR context and valid page previews. |
| **FR-ING-07** | **Immutable Preview Generations & Storage Abstraction:** Stage 150 DPI page PNGs and promote into attempt-specific generations (`DATA_DIR/pages/{doc_id}/generations/{job_id}/` or S3 prefix) via `DocumentStorage`. | Implemented (Local) / Stage 2 (S3) | Must | Workers never overwrite active prior generations; post-commit checks mark missing PNGs `degraded` and trigger Flow C `preview_repair`. |
| **FR-ING-08** | **Pluggable `DocumentParserProvider`:** Extraction sits behind a clean parser port supporting benchmark-gated Docling and a complete PyMuPDF + Tesseract fallback. | Phase 1 Extraction | Must | Swapping parser adapter requires zero changes to chunking schema, worker loop, or retrieval services. |
| **FR-ING-09** | **Ingestion Quality Report & Re-Ingestion:** Expose job diagnostics (page counts by extraction method, OCR confidence `< 70%` warnings, table/chunk counts) and support Flow B `reingestion` with cache invalidation. | Implemented (Worker) / Pending (Read API) | Must | Flow B replaces derived rows atomically in reverse FK order on commit, preserves prior corpus on failure, and bumps `corpus_fingerprint`. |

---

### 1.2 Multi-Program Modeling & Program-Scoped Retrieval (`FR-PRG` & `FR-RET`)

| ID | Requirement | Target Stage | Priority | Acceptance / Verification Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **FR-PRG-01** | **First-Class `Institution` & `StudyProgram` Entities:** Support authoritative `Institution` (`name`, `is_active`, `corpus_fingerprint`, no `institution_code`) and `StudyProgram` (`institution_id`, `program_code` unique within institution, `title`, `degree_type`, `faculty`, `default_language`, `corpus_fingerprint`, `is_active`) via data administration without code changes. | Multi-Program Foundation (Phase 1D-A/B) | Must | Adding a new program (e.g., `MBS` alongside `MPMD`) requires zero code modifications or service restarts; hardcoded program/institution identifiers fail code review. |
| **FR-PRG-02** | **Many-to-Many Applicability (`ProgramRegulationApplicability`):** Link same-institution `StudyProgram` and `Regulation` via M:N applicability records enforcing strict semantics: `program_specific` (`== 1` explicit link), `shared` (`>= 2` explicit links), and `institution_wide` (`0` links, applying across active eligible programs sharing `institution_id`). | Multi-Program Foundation (Phase 1D-A/B) | Must | Composite FKs enforce same `institution_id` and block `institution_wide` links; partial unique index blocks `program_specific > 1`; service row lock (`FOR UPDATE`) enforces minimum cardinality before publishing. |
| **FR-PRG-03** | **Program Document Visibility & Version Preservation:** Enforce `visibility` (`public`, `program_members`, `staff_only`, `admin_only`) on `Regulation` and preserve all historical `RegulationVersion` rows with `ON DELETE RESTRICT`. | Multi-Program Foundation (Phase 1D) | Must | Historical versions remain inspectable when explicit version scopes are requested; restricted drafts are invisible to unauthorized roles. |
| **FR-RET-01** | **Program-Aware SQL Candidate Filtering:** Every retrieval path (BM25 lexical and dense vector) scoped to `study_program_id` includes **only**: (1) `program_specific` regulations linked to that program, (2) `shared` regulations linked to that program, and (3) `institution_wide` regulations sharing `institution_id`—pre-filtered before candidate return by caller visibility, authorization, active/selected version, and eligible `SourceDocument` status (`completed`/`partial` or `degraded` with valid `active_ingestion_job_id`). | Multi-Program Retrieval | Must | Integration tests prove zero chunks from unrelated programs, unlinked `shared` handbooks, or other institutions ever enter BM25, `pgvector`, RRF fusion, reranking, or final responses (**100% isolation**). |
| **FR-RET-02** | **Hybrid BM25 + Multilingual Vector Retrieval & RRF (`ADR-0006`):** Execute independent, replaceable **BM25 lexical retrieval** (`LexicalBM25RetrieverProvider`; never labeling `ts_rank`/`ts_rank_cd` as BM25) and **multilingual vector search** (`VectorRetrieverProvider` via `EmbeddingProvider` + `pgvector`), fusing rankings cleanly via Reciprocal Rank Fusion (`RRF`, `k=60`) with configurable `BM25_TOP_K`, `VECTOR_TOP_K`, and `FINAL_CONTEXT_TOP_K`. | Phase 1E (Benchmark-Gated) | Must | Exact DE/EN legal terms (`§ 14 Abs. 2`, module codes) and cross-lingual `EN↔DE` queries retrieve target chunks in Top-5; swapping BM25/vector adapters requires no orchestration rewrite; raw BM25 and cosine scores are never naively summed. |
| **FR-RET-03** | **Multilingual Cross-Encoder Reranking & Provenance Preservation:** Re-rank top `RERANK_CANDIDATE_LIMIT` fused candidates with a replaceable **multilingual cross-encoder** (`RerankerProvider`) before selecting `FINAL_CONTEXT_TOP_K` evidence chunks, preserving immutable document/version/page/section/paragraph/table provenance and falling back strictly to **RRF-fused rankings** (never silent vector-only) if reranking is unavailable or times out. | Phase 1E (Benchmark-Gated) | Must | Unit/integration tests confirm zero mutation of original text/citation metadata, verifiable fallback to RRF rankings on reranker error/timeout, and superior MRR/nDCG@K over unfused baselines inside CPU/RAM limits. |
| **FR-RET-04** | **Multi-Hop Cross-Reference & Amendment Reasoning:** Use LangGraph for multi-hop reference following (`§` / `APO`) and amendment (*Änderungssatzung*) precedence across applicable program + institution-wide documents. | Phase 2 | Must (P2) | Cross-document APO + FPO + amendment test suite achieves ≥ 90% answer accuracy and preserves both citations. |

---

### 1.3 Grounded Generation, Citations & Semantic Caching (`FR-GEN`, `FR-CIT`, `FR-CAC`)

| ID | Requirement | Target Stage | Priority | Acceptance / Verification Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **FR-GEN-01** | **Strict Grounding & Safe Abstention:** Synthesize answers exclusively from `<regulation_context>` via `LLMClient` (applying `OutboundLLMRequest` PII scrubbing on `eu_api`), abstaining whenever pre- or post-generation evidence thresholds fail. | Phase 1 RAG | Must | ≥ 95% of out-of-scope or unsupported queries trigger explicit abstention; swapping `LLMClient` adapter requires zero orchestration changes. |
| **FR-GEN-02** | **Bilingual Query & Presentation:** Accept German or English questions, answer in the caller's language, and preserve original verbatim regulatory excerpts (`§` / Markdown tables). | Phase 1 / Phase 3 | Must | International students querying in English receive English explanations alongside verifiable German legal quotes. |
| **FR-CIT-01** | **Deterministic `[Cx]` Citation & Preview Integrity:** Validate every `[C1..Cn]` tag against retrieved `chunk_id`s, strip unmapped claims, downgrade zero-citation substantive claims to abstention, and verify caller authorization on `/citations/{chunk_id}` and `/pages/{p}/preview`. | Phase 1 RAG | Must | **0%** fabricated chunk IDs/pages reach clients; unauthorized cross-program citation/preview fetches return `403`/`404`. |
| **FR-CAC-01** | **Pluggable `SemanticCacheProvider` & `NoOpSemanticCache`:** Wrap semantic response caching behind a `SemanticCacheProvider` protocol with a zero-dependency `NoOpSemanticCache` adapter for dev/environments without Redis. | Port in Phase 1 / RedisVL in Phase 2A | Must | Application runs identically with `REDIS_ENABLED=False` using `NoOpSemanticCache`; enabling Redis requires no RAG orchestration rewrite. |
| **FR-CAC-02** | **Strictly Scoped Cache Lookups & Reuse of Query Embedding:** Reuse the single `EmbeddingProvider.embed_query()` vector (`384`-dim) and enforce metadata pre-filters on `program_id`, `effective_scope_hash`, `permission_scope_hash`, `language`, `corpus_fingerprint`, `embedding_model` (+ revision), `llm_model` (+ revision), and `prompt_version`. | Phase 2A | Must | Adversarial tests prove identical questions asked under Program A, Program B, different permission tiers, or stale corpus versions **never** share cache hits. |
| **FR-CAC-03** | **Cache Exclusions & Fail-Open Safety:** Cache only complete citation-verified answers (never raw PII/sensitive prompts, personalized turns, `admin_only`/draft queries, or failed verifications); degrade transparently to full RAG on Redis errors/timeouts. | Phase 2A | Must | Simulated Redis disconnect/timeout causes 0 failed `/query` HTTP requests and increments `cache_error_total` metric cleanly. |
| **FR-CAC-04** | **Corpus Change Cache Invalidation:** Update `corpus_fingerprint` inside the **same PostgreSQL transaction** as corpus, applicability, or version commits (rendering old entries immediately unreachable) and run active Redis deletion asynchronously as best-effort cleanup without claiming atomic PG/Redis 2PC. | Phase 2A | Must | Newly ingested or amended regulations become immediately unreachable for old fingerprints on PostgreSQL commit; Redis outage never blocks RAG. |

---

### 1.4 Authentication, Authorization, Auditing & UI (`FR-AUTH`, `FR-AUD`, `FR-UI`)

| ID | Requirement | Target Stage | Priority | Acceptance / Verification Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **FR-AUTH-01** | **Configurable OIDC/OAuth2 `IdentityProvider` & Login-Required Pilot Default:** Require authentication by default (`AUTH_ALLOW_ANONYMOUS_PUBLIC=False`; `visibility == 'public'` alone never grants anonymous access; anonymous access requires explicit opt-in). Verify bearer JWTs (`iss`, `aud`, `exp`/`nbf`, signature) without assuming HTW SSO. | Multi-Program Auth (Phase 1D-C) | Must | Unauthenticated queries return `401` under default config; invalid/expired JWTs fail closed; explicit opt-in unlocks `public` guest slice cleanly. |
| **FR-AUTH-02** | **Separated Global Admin vs. Multi-Program Memberships:** Support global `platform_admin` (`users.global_role`, nullable) separately from `user_program_memberships` (`role`: `student | faculty | program_coordinator`, `status`: `active | suspended | revoked`, `expires_at > granted_at`) across multiple programs. | Multi-Program Auth (Phase 1D-C) | Must | Program Coordinator for `MPMD` gets `403 Forbidden` when uploading/modifying `MBS` or `institution_wide` regulations; DB enforces unique `(issuer, external_subject)` and `(user_id, study_program_id)`. |
| **FR-AUTH-03** | **Identity Separation (Human vs. Worker vs. DB Role vs. `ADMIN_API_TOKEN`):** Never use PostgreSQL `studyreg_app` as a worker or user identity; authenticate worker machine calls via restricted service-to-service credentials (`actor_type="worker_service"`), and isolate `ADMIN_API_TOKEN` solely to bootstrap/break-glass recovery. | Phase 1D-C/D | Must | Worker machine tokens lack human admin rights; `studyreg_app` acts solely as DB connection role; human admin routes trace `actor_user_id` in `security_audit_logs`. |
| **FR-AUD-01** | **Security Audit Logging (`security_audit_logs`):** Record append-only audit events (`occurred_at`, `actor_type`, `actor_user_id` FK `RESTRICT` or `actor_identifier`, `action`, `resource_type`, `resource_id`, `institution_id`, `study_program_id`, `outcome`, `request_id`, `metadata`) without tokens, secrets, or unnecessary PII. | Phase 1D-D | Must | DB CHECK enforces mutually exclusive human vs. non-human actor fields; membership edits, uploads, version activations, and denials appear in audit queries cleanly. |
| **FR-UI-01** | **Program-Aware React SPA:** Standalone React + TypeScript + Vite + Tailwind CSS SPA communicating solely via FastAPI REST, featuring authorized program selector, Q&A workspace, citation & PDF preview inspector, persistent disclaimer, feedback, and coordinator/admin portals. | Phase 1 MVP / Phase 1D Auth Views | Must | Zero DB drivers, provider keys, or hardcoded program lists exist in the React bundle. |

---

## 2. Non-Functional Requirements (`NFR`)

| ID | Category | Requirement & Measurable Target |
| :--- | :--- | :--- |
| **NFR-ACC-01** | **Accuracy & Grounding** | Faithfulness ≥ 95% (MVP) / ≥ 97% (Phase 2), Citation Page+Section Match ≥ 92%, Safe Abstention ≥ 95%, **0% fabricated citation IDs**. |
| **NFR-CACHE-01** | **Semantic Cache Precision** | Cosine threshold calibrated on Golden Paraphrase Set so false-positive cache hits on legally distinct modifier pairs remain **< 1%**; cache lookup overhead ≤ 25 ms p95. |
| **NFR-PERF-01** | **Query Latency** | Uncached RAG: p50 ≤ 3.0s, p95 ≤ 6.0s (first token ≤ 1.8s when streaming); Semantic cache hit: p95 ≤ 250 ms; Redis error failover adds ≤ 100 ms. |
| **NFR-PERF-02** | **Ingestion Throughput** | Async workers ingest an 80-page mixed PDF (prose + 10 tables + 15 OCR pages) in ≤ 180s within `MAX_WORKERS=2`, `CPU_THREAD_LIMIT=4` without blocking online `/query` traffic. |
| **NFR-SCAL-01** | **Concurrency & Scaling** | Stage 1 single host handles ≥ 20 concurrent queries & ≥ 50 PDFs; Stage 2 stateless API + PgBouncer + S3 + Redis scales horizontally across multiple API and OCR worker instances cleanly. |
| **NFR-RES-01** | **Workstation Resource Ceiling** | Stage 1 dev/pilot stack fits within **16 GB RAM**, **2 GB VRAM (CPU-first)**, and **10 GB AI storage**; `NoOpSemanticCache` requires 0 extra services; no duplicate embedding model loads. |
| **NFR-REL-01** | **Availability & Resilience** | Redis failure fails open to PostgreSQL RAG; reranker unavailability/timeout emits sanitized warnings and falls back explicitly to **RRF-fused rankings** (never silent vector-only); LLM/Embedding HTTP timeouts/429/5xx apply bounded jittered retries + concurrency semaphores and return sanitized `503`/`504`. |
| **NFR-MAINT-01** | **Ports & Adapters Cleanliness** | All capability boundaries (`EmbeddingProvider`, `LLMClient`, `SemanticCacheProvider`, `DocumentParserProvider`, `LexicalBM25RetrieverProvider`, `VectorRetrieverProvider`, `RetrieverProvider`, `RerankerProvider`, `IdentityProvider`, `AuthorizationPolicy`, `DocumentStorage`) isolate domain logic from vendors; every external adapter passes shared **contract tests** and exposes standardized timeouts, error normalization, and `health_check()`. |
| **NFR-OBS-01** | **Observability & Telemetry** | Structured JSON logs (`PIISafeLoggingFilter`, `request_id`), OpenTelemetry traces/metrics hooks (cache hit/miss/error/invalidation, retrieval/LLM latencies, DB pool saturation), and anonymized `query_logs` (`study_program_id` scoped). |
| **NFR-PORT-01** | **Storage & Deployment Portability** | Seamless switch between `LocalDocumentStorage` (dev) and S3-compatible object storage (multi-instance) without changing API or ingestion domain code; Docker Compose profiles for minimal vs. cached multi-instance setups. |

---

## 3. Security, Privacy & Compliance Considerations (GDPR / DSGVO)

1. **Data Minimization:** Store only `(issuer, external_subject)` + `global_role` + `user_program_memberships` needed for institutional authorization—no user email, display name, *Matrikelnummern*, or conversational history tables in this phase.
2. **PII Scrubbing Before Logs, Telemetry & External LLM Egress:** `scrub_pii()` masks emails, phone numbers, strict MOD-97 IBANs, and contextual student IDs before `query_logs`, structured logs (`PIISafeLoggingFilter`), and `OutboundLLMRequest` (`eu_api`), while preserving official regulation context untouched.
3. **Cache Poisoning & Cross-Tenant/Program Safety:** Cache storage strictly excludes PII-flagged or multi-turn personalized requests (`conversation_history` / sensitive markers), partitions every vector query by mandatory metadata filters (`program_id`, `permission_scope_hash`, `corpus_fingerprint`), and re-verifies caller permissions on `/query`, `/citations`, and `/preview`.
4. **Data Residency & Sovereignty:** `EU_API_BASE_URL` enforces strict HTTPS/ASCII host validation with DPA-covered EU endpoints; self-hosted local adapters (`local`) support zero external egress.
5. **Audit & Immutability:** `ON DELETE RESTRICT` preserves regulatory audit trails, historical versions, `ingestion_jobs`, `ingestion_events`, and `security_audit_logs`.

---

## 4. Measurable Acceptance Criteria (Release Gates)

1. **Multi-Program Isolation Gate:** Automated integration suite with at least 2 seeded programs (e.g., `MPMD`, `MBS`), 1 `shared` regulation, and 1 `institution_wide` regulation verifies:
   - Zero cross-program chunk leakage in SQL retrieval or semantic cache hits.
   - Adding a 3rd program via admin API makes its ingested corpus queryable with zero code edits.
2. **Authorization & RBAC Gate:** Automated API tests cover all 4 roles across authorized vs. unauthorized programs, verifying `401`/`403` enforcement on uploads, version activations, `institution_wide` edits, restricted citations, and page previews, plus audit log emission.
3. **Semantic Cache Gate (Phase 2A):**
   - Paraphrase suite verifies expected hit precision and `< 1%` false-hit rate on legally distinct queries (e.g., 1st vs. 2nd retake, different deadline modifiers, different programs).
   - Invalidation test proves activating a new `RegulationVersion` or committing Flow B re-ingestion prevents serving stale cached answers.
   - Chaos test with stopped/unreachable Redis proves `/api/v1/query` fails open cleanly and serves verified PostgreSQL RAG answers (`200 OK`).
4. **Adapter Contract Gate:** Shared pytest contract suites pass identically for `Mock*`, `Local*`, and `EUAPI*` provider adapters, `NoOpSemanticCache` vs. `RedisSemanticCache`, and `LocalDocumentStorage` vs. S3-compatible storage mocks/emulators.
5. **Retrieval Evaluation & Quality Gates (Phase 2C Harness Implemented; Real-Data Gates `NOT_RUN`):** Four-way bilingual retrieval evaluation (`python -m studyreg.eval`) comparing **BM25 only**, **Vector only**, **Hybrid RRF**, and **Hybrid RRF + Multilingual Cross-Encoder Reranker** measuring **Recall@1/3/5**, **Precision@5**, **MRR**, **nDCG@5**, **latency**, and **RAM/VRAM/disk resource consumption** alongside Golden Dataset Benchmark (Faithfulness ≥ 95%, Citation Match ≥ 92%, Recall@5 ≥ 88%, Safe Abstention ≥ 95%, Cross-Program Leakage = 0%), Mixed-PDF Ingestion Gate, and PII Scrubber Security Gate. Real-world quality gates remain explicitly `NOT_RUN` until representative annotated regulation data and local ML model artifacts are available.
