# StudyReg AI — Technology Stack & Engineering Decisions

**Document Status:** Revised v2.0 (Phase 1C Multi-Program, Cache & Scalability Revision)

**Guiding Rule:** Retain a disciplined Python 3.11 + PostgreSQL 15 core while keeping Redis semantic caching, S3-compatible object storage, OIDC auth, and PgBouncer cleanly behind ports/adapters and staged Compose profiles.

---

## 1. Stack Summary Matrix

| Layer | Selected Technology | Phase / Stage | Primary Responsibility |
| :--- | :--- | :--- | :--- |
| **Backend Language & Runtime** | **Python 3.11** (`>=3.11,<3.13`) | Phase 0 (Implemented) | Modular monolith (Clean Architecture / Ports & Adapters), FastAPI, PDF pipelines, workers |
| **Backend API** | **FastAPI + Pydantic v2 + Uvicorn** | Phase 0 (`/health/*`, `/upload`), Phase 1+ (Full REST) | Stateless HTTP controllers, DI composition, OpenAPI schemas, streaming responses |
| **Frontend UI** | **React + TypeScript + Vite + Tailwind CSS** | Phase 1 UI | Standalone SPA consuming FastAPI REST (program selector, Q&A, citation & PNG preview inspector, coordinator/admin portals) |
| **Database & Vector Store** | **PostgreSQL 15 + `pgvector` 1.0.0** | Phase 0 (Implemented) | Authoritative ACID store for programs, applicability, regulations, chunks, `Vector(384)`, `ingestion_jobs`, auth/memberships, audit/query logs |
| **Hybrid Search, BM25 & Reranking** | **True BM25 (`LexicalBM25RetrieverProvider`) + `pgvector` + RRF (`k=60`) + Multilingual Cross-Encoder (`RerankerProvider`)** | Phase 1E (Benchmark-Gated) | Independent BM25 + dense retrieval, rank fusion (RRF), CPU-budgeted DE/EN cross-encoder reranking with fused-RRF fallback ([ADR-0006](./adr/0006-hybrid-bm25-vector-retrieval-and-reranking.md)) |
| **Semantic Cache (Optional)** | **Redis Stack (7.2+ / 8+ with RediSearch) + `redisvl` (`SemanticCache`)** | Phase 2A / Scalability Stage 2 (`NoOpSemanticCache` in dev) | Ephemeral metadata-filtered semantic answer cache + distributed API rate limiting; fail-open to PostgreSQL RAG |
| **Connection Pooling** | **PgBouncer** (transaction pooling) | Scalability Stage 2 | Protects PostgreSQL `max_connections` when scaling stateless FastAPI + worker replicas |
| **Object & File Storage** | **`LocalDocumentStorage`** (dev) / **S3-compatible adapter (MinIO / EU S3)** | Stage 1 Implemented (Local) / Stage 2 (S3) | Immutable source PDFs (`documents/...`) & attempt-scoped PNG previews (`pages/.../generations/{job_id}/`) behind `DocumentStorage` |
| **Identity & Auth** | **Configurable OIDC / OAuth2 (`PyJWT` / JWKS)** behind `IdentityProvider` | Phase 1D | Token verification without IdP vendor lock-in; local dev verifier for offline tests |
| **PDF Inspection & Parsing** | **`PdfPlumberTesseractParser` (`pdfplumber` MIT + `pypdfium2` Apache-2.0 + `pytesseract` Apache-2.0) behind `DocumentParserProvider`** | Phase 2A Implemented | Page-level triage, German/English native text & table extraction, 300 DPI Tesseract (`deu+eng`) OCR, and 150 DPI PNG preview rendering |
| **Embeddings & LLM** | **`intfloat/multilingual-e5-small` (`384`-dim) / `mock` / lazy `local` / `eu_api`** | Mock and local adapter structure implemented / real model blocked | Multilingual German/English dense embeddings (`"query:"` / `"passage:"`); the local adapter uses only local files and fails explicitly if unavailable |
| **Agentic Orchestration** | **LangChain + LangGraph** | Phase 2B | Stateful multi-hop cross-reference resolution (`APO + FPO + Änderungssatzung`) behind orchestration port |
| **Observability** | **Structured JSON logs (`PIISafeLoggingFilter`) + OpenTelemetry + Prometheus metrics** | Stage 1 Logging Implemented / Stage 2 Tracing & Metrics | Request/job correlation, cache hit/miss/latency metrics, DB/provider telemetry |

---

## 2. Detailed Engineering & Compatibility Evaluations

### 2.1 Redis & RedisVL SemanticCache Evaluation (Python 3.11)
We explicitly evaluated `redisvl` (`SemanticCache`) against our Python 3.11, PostgreSQL 15, and 16 GB RAM workstation constraints:
- **Python 3.11 Compatibility:** `redisvl` supports **Python 3.11+**, built on `redis-py`, `pydantic`, and `numpy`, all with native Windows/Linux Python 3.11 wheels.
- **Redis Server Requirement (RediSearch):** Standard Redis OSS 7.x without modules **cannot** run `SemanticCache`; `redisvl` requires the **RediSearch** module (`FT.CREATE`, `FT.INFO`, `FT.SEARCH` with vector similarity), provided by **Redis Stack** (`redis/redis-stack-server`) or **Redis 8+**.
- **Index Initialization & Permissions:** By default, `SemanticCache` verifies/creates the vector index via `FT.INFO`/`FT.CREATE` (`create_index=True`). Production deployments running least-privilege Redis ACLs should pre-provision the schema or pass `create_index=False`.
- **Avoiding Duplicate Model Loads (`EmbeddingProvider` Reuse):** RedisVL's built-in `HFTextVectorizer` loads its own SentenceTransformers/HuggingFace model instance in memory. Under our 16 GB RAM / 2 GB VRAM constraint, loading a second model inside RedisVL is **prohibited**. Instead, StudyReg AI computes `query_vector` **once** through `EmbeddingProvider.embed_query()` and passes the precomputed `384`-dim float vector directly to `SemanticCache.check(vector=..., filter_expression=...)` and `SemanticCache.store(vector=..., ...)`, reusing the exact same vector for `pgvector` fallback on miss.
- **Distance Metric & Conservative Thresholding:** `SemanticCache` uses **Cosine Distance** (`COSINE`). Generic chatbot defaults (`0.20`) are too permissive for legal rules (e.g., *"1. Wiederholung"* vs. *"2. Wiederholung"* or *"Bachelorarbeit"* vs. *"Masterarbeit"*). StudyReg AI defaults to a conservative cosine distance ceiling (`<= 0.08`, tuned on a Golden Paraphrase Eval Set) combined with strict metadata tag filters.
- **Authoritative Boundary:** Redis is **strictly non-authoritative**. PostgreSQL remains the sole source of truth for regulations, applicability, RBAC memberships, and `ingestion_jobs` (Celery/Redis queues remain excluded).

### 2.2 Storage Adapters (`LocalDocumentStorage` vs. S3-Compatible Object Storage)
- **Stage 1 (Implemented):** `LocalDocumentStorage` (`src/studyreg/storage/local.py`, `staging.py`, `permanent.py`, `job_scratch.py`, `preview_generations.py`) runs cleanly on single-host Windows 11 / Linux Docker volumes using kernel advisory locks (`SentinelFileLock`) for single-host exclusion.
- **Stage 2 (Planned Shared Object Storage):** Adding an S3-compatible adapter (MinIO for self-hosted EU/on-prem Docker/VM clusters or institutional S3) behind `DocumentStorage` enables stateless multi-replica FastAPI APIs and decoupled OCR workers across nodes. Worker-local `TEMP_STORAGE_DIR/jobs/{job_id}/` remains fast ephemeral disk while promoted PDFs and `generations/{job_id}/` PNGs live in shared object storage using PostgreSQL lease fencing and conditional puts (`If-None-Match: *`) rather than cross-host POSIX file locks.

### 2.3 Connection Pooling & PgBouncer (Scalability Stage 2)
- Current per-process engine settings enforce `DB_POOL_SIZE + DB_MAX_OVERFLOW <= 10` (`src/studyreg/config/settings.py`) on `psycopg` 3.
- Scaling to 6 FastAPI instances + 4 ingestion workers at 10 connections each = 100 PostgreSQL backend connections, risking memory pressure and lock contention.
- **Stage 2 Solution:** Introduce **PgBouncer in transaction pooling mode** in front of PostgreSQL 15, keeping PostgreSQL server backends small (e.g., 25–40 connections) while setting `prepare_threshold=None` on `psycopg` 3 when PgBouncer transaction pooling is active to prevent prepared-statement collisions across pooled server connections.

### 2.4 Python Packaging, Auth & Dependencies Policy
- Runtime dependencies in `pyproject.toml` remain minimal until each stage implements its adapter:
  - *Already installed:* FastAPI, `python-multipart`, Uvicorn, Pydantic v2, Pydantic Settings, SQLAlchemy 2.x, `psycopg[binary]` 3, `pgvector`, Alembic, HTTPX.
  - *Stage additions as each capability lands:* PyMuPDF + `pytesseract` (+ gated `docling`) during extraction stage; `sentence-transformers` (CPU) or EU API client during embedding/LLM stage; `PyJWT[crypto]` during Phase 1D OIDC auth; benchmark-selected true BM25 + multilingual cross-encoder packages during Phase 1E; `redisvl` (optional extra `studyreg-ai[cache]`) during Phase 2A; `boto3` / S3 client (optional extra `studyreg-ai[s3]`) during Stage 2; `langchain` / `langgraph` during Phase 2B.
- This ensures zero unused packages bloat development laptops inside the 10 GB storage budget.

### 2.5 BM25 Lexical Engine & Cross-Encoder Reranker Evaluation (`ADR-0006`)
- **Explicit Distinction From PostgreSQL FTS:** Standard PostgreSQL `ts_rank` and `ts_rank_cd` over `tsvector` + GIN indexes compute heuristic TF/proximity weights rather than Okapi BM25 TF saturation ($k_1$), length normalization ($b$), or true IDF. Documentation and code never describe `ts_rank` / `ts_rank_cd` as BM25.
- **ParadeDB `pg_search` Evaluation:** Supports PostgreSQL 15+, Tantivy `USING paradedb` / `paradedb.score()` BM25, German/English Snowball tokenization, and MVCC SQL pushdown filters. **However:**
  - *Windows 11 Development:* `pg_search` (`pgrx` Rust extension) has **no native Windows build**, requiring Linux Docker (`paradedb/paradedb`) instead of native Windows PostgreSQL 15.
  - *Licensing:* Community Edition uses **AGPL-3.0** (network-service source disclosure obligations requiring institutional legal review unless commercially licensed).
- **Cross-Platform Selected Baseline vs. Benchmark Candidate:** Keep lexical retrieval behind `LexicalBM25RetrieverProvider` using **Scoped Application BM25** (e.g., MIT/Apache-2.0 `bm25s` over PostgreSQL program/visibility pre-filtered chunks keyed by committed `effective_corpus_fingerprint`) as the permissive, Windows 11 + PostgreSQL 15 baseline, and benchmark **Dockerized ParadeDB `pg_search`** alongside it during the Phase 1E retrieval gate before finalizing production packaging.
- **Multilingual Cross-Encoder Reranker:** Benchmark CPU-friendly multilingual cross-encoders (e.g., quantized/ONNX `BAAI/bge-reranker-v2-m3` vs lightweight multilingual MiniLM/DeBERTa candidates) on German/English regulations within the 16 GB RAM / 2 GB VRAM / 10 GB AI disk budget, with explicit fallback to RRF-fused rankings if unavailable.

---

## 3. Technologies Intentionally Excluded

| Excluded Technology | Rationale |
| :--- | :--- |
| **Dedicated Vector DB (Qdrant/Pinecone/Milvus)** | Unnecessary at institutional corpus scale (`<= 250k` chunks); `pgvector` provides ACID relational + applicability + visibility SQL joins in one transaction. Redis RediSearch caches *answers*, not raw document chunks. |
| **Elasticsearch / OpenSearch** | Unnecessary JVM cluster footprint under the 16 GB RAM budget; program-scoped true BM25 (`LexicalBM25RetrieverProvider`) + `pgvector` keeps PostgreSQL 15 as the single source of truth ([ADR-0006](./adr/0006-hybrid-bm25-vector-retrieval-and-reranking.md)). |
| **Celery + RabbitMQ / Redis Job Broker** | Replaced cleanly by PostgreSQL `ingestion_jobs` + lease fencing + keyset polling; survives restarts and simplifies reconciliation without distributed queue state drift. |
| **Kubernetes / Service Mesh / Kafka** | Deferred unless multi-region/high-RPS fleet orchestration is empirically justified; Docker Compose + reverse proxy handles Stage 1–2 cleanly. |
| **Dynamic Plugin Frameworks (`stevedore` / `entry_points`)** | Unnecessary indirection; typed Python `Protocol` ports + Pydantic-validated factories (`providers/factory.py`) keep DI explicit and statically checkable. |

---

## 4. Provider Configuration & Readiness Matrix

Existing contracts in `src/studyreg/providers/` (`EmbeddingProvider`, `LLMClient`, `OutboundLLMRequest`, `create_embedding_provider`, `create_llm_client`) are preserved and extended by adding corresponding settings groups (`CACHE_PROVIDER`: `none | redis`, `REDIS_URL`, `CACHE_SIMILARITY_THRESHOLD`, `CACHE_TTL_SECONDS`, `AUTH_PROVIDER`: `dev | oidc`, `OIDC_ISSUER_URL`, `OIDC_AUDIENCE`, `STORAGE_PROVIDER`: `local | s3`, `PARSER_PROVIDER`: `pymupdf | docling`, `BM25_PROVIDER`: `scoped_python | paradedb`, `BM25_TOP_K`, `VECTOR_TOP_K`, `RRF_K`, `RERANK_CANDIDATE_LIMIT`, `FINAL_CONTEXT_TOP_K`, `RERANKER_PROVIDER`, `RERANKER_TIMEOUT_SECONDS`), maintaining strict fail-closed validation and zero production fallbacks to `mock` or `dev` test doubles (while reranker failures fall back strictly to fused RRF rankings).
