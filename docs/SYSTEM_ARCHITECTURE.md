# StudyReg AI — System Architecture & Backend Blueprint

- **Document Status:** Draft v1.2 (Phase 1 Backend Architecture Design)
- **Architecture Style:** Standalone React SPA (`TypeScript` + `Vite` + `Tailwind CSS`) + FastAPI Modular Monolith Backend + PostgreSQL 15 / `pgvector` 1.0.0 Store

---

## 1. Architectural Philosophy & Development Environment Constraints

StudyReg AI is engineered around four non-negotiable constraints:

1. **Multimodal, Page-Aware Ingestion:** A German *Prüfungsordnung* cannot be treated as flat text. Every PDF page is individually inspected and routed across native layout extraction, structured table serialization, diagram/figure indexing, or German/English OCR.
2. **Traceability-First RAG:** Every stored chunk carries immutable provenance (`source_document_id`, `page_start`, `page_end`, `section_id`, `chunk_index`) linked back via `chunk_elements` to verbatim `paragraphs` and `document_tables` rows. Generation binds citations to ephemeral context IDs (`[C1]..[Cn]`) verified deterministically before delivery.
3. **Pragmatic Modular Monolith (No Premature Distribution):** FastAPI hosts API routing, orchestration, ingestion triggers, and retrieval in a modular monolith (`src/studyreg/`). Microservices, Redis, Celery, Kubernetes, and external vector databases are explicitly excluded under our CPU-first workstation constraints (Windows 11, Python 3.11, 16 GB RAM, NVIDIA MX330 2 GB VRAM, 10 GB storage budget).
4. **Honest Phase Separation:** Only Phase 0 foundation modules are currently implemented; Phase 1 ingestion, retrieval, and domain REST endpoints are designed here as implementation blueprints and are **not** yet active.

---

## 2. Current Implementation Inventory vs. Phase 1 Planned Components

Inspecting `src/studyreg/` directly establishes the exact starting baseline:

| Layer / Module | Current State in `src/studyreg/` | Implementation Status | Planned in Phase 1 |
| :--- | :--- | :--- | :--- |
| **Config** | `config/settings.py` (`Settings`, `get_settings()`, strict validation) | **Implemented** | Add CORS origins, upload size limits, and admin auth settings |
| **Database Core** | `db/base.py`, `db/session.py`, `db/health.py`, Alembic `fc5fc3b6f6dc` | **Implemented** | Add Phase 1 migration for FTS (`tsvector` + GIN), HNSW index, `query_logs`, `feedback` |
| **ORM Models** | 12 models (`regulations`, `regulation_versions`, `source_documents`, `document_pages`, `sections`, `paragraphs`, `document_tables`, `chunks`, `chunk_elements`, `chunk_embeddings`, `ingestion_jobs`, `ingestion_events`) | **Implemented** | Add `QueryLog` and `AnswerFeedback` ORM models; retain existing 12 tables intact |
| **Providers & Boundaries** | `providers/` contracts (`EmbeddingProvider`, `LLMClient`), mocks, `factory.py`, `exceptions.py`, `boundary.py` (`OutboundLLMRequest`) | **Implemented (Mocks & Contracts)** | Implement `LocalE5EmbeddingProvider`, `LocalLLMClient`, and/or `EUAPILLMClient` |
| **Security** | `security/pii.py` (`scrub_pii`, `is_valid_iban`), `security/logging.py` (`PIISafeLoggingFilter`), `models/validators.py` | **Implemented** | Admin token/RBAC dependency, PDF upload validator, lightweight rate limiter, deduplicate regex helpers |
| **API & Schemas** | `api/main.py`, `api/routes/health.py` (`/health/live`, `/health/ready`), `schemas/health.py` | **Implemented (Health Only)** | Domain routes & Pydantic schemas (see [API_DESIGN.md](./API_DESIGN.md)) |
| **Repositories** | *Does not exist yet* | **Missing** | Build `src/studyreg/repositories/` for all persistence & vector/FTS queries |
| **Services** | `services/__init__.py` (empty) | **Empty Placeholder** | Build regulation, ingestion orchestration, RAG QA, evidence, and feedback services |
| **Ingestion** | `ingestion/__init__.py` (empty) | **Empty Placeholder** | Build 12-stage PDF ingestion & rendering pipeline (see [INGESTION_DESIGN.md](./INGESTION_DESIGN.md)) |
| **Retrieval** | `retrieval/__init__.py` (empty) | **Empty Placeholder** | Build bilingual FTS + pgvector hybrid search, fusion, verification, abstention (see [RAG_PIPELINE_DESIGN.md](./RAG_PIPELINE_DESIGN.md)) |

### Identified Architectural Gaps & Cleanup Targets

1. **Missing Telemetry & Feedback Tables:** Earlier product docs referenced `query_logs` and `feedback`, which do not exist in the 12-table Phase 0 schema. Phase 1 must add them via an explicit Alembic migration.
2. **Deferred Search Indexes & Benchmark Gate:** `chunks` currently has no `tsv` (`TSVECTOR`) column or GIN index, and `chunk_embeddings` has `Vector(384)` without an HNSW index (intentionally deferred until Phase 1). Multilingual German/English support requires language-aware FTS configuration rather than German-only stemming, and both FTS and HNSW indexes must be reproducibly benchmarked on the Golden Dataset before Phase 1 retrieval is considered complete.
3. **No Page Preview Storage Path Field:** `document_pages` lacks a dedicated column for rendered PNG keys; deterministic relative keys (`pages/{source_document_id}/page_{n:04d}.png` validated by `validate_storage_key`) or metadata entries in `document_pages.extraction_metadata` are needed alongside a controlled backend file-serving endpoint.
4. **Diagram/Figure Representation:** No separate `figures` ORM table exists; extracted figure captions/OCR can be persisted in `paragraphs` + `chunks` with structured `metadata` markers alongside page PNGs.
5. **Duplicated Sanitization Utilities:** `_BEARER_OR_HEADER_PATTERN` is duplicated in `providers/exceptions.py` and `security/logging.py`, and `sanitize_error_message` lives inside `models/validators.py`. Phase 1 cleanup should centralize text/secret sanitization under `studyreg.security` and keep re-exports in `models/validators.py`.
6. **Authentication & CORS:** FastAPI currently has no authentication dependency, CORS middleware, or query rate limiter.

---

## 3. High-Level System Architecture & Layered Dependencies

### 3.1 Layered Topology

```text
React + TypeScript + Vite + Tailwind CSS
   │
   │ HTTPS / REST API (planned Phase 1+ contracts; only /health/* exists in Phase 0)
   ▼
1. API Routes (thin FastAPI routers, HTTP status/headers, Depends injection)
   │
   ▼
2. API Request / Response Schemas (Pydantic v2 contracts)
   │
   ▼
3. Application Services (transaction ownership, use-case workflows, auth checks)
   ├──► 4. Domain Logic (version precedence rules, legal bounds, citation mapping helpers)
   ├──► 8. Ingestion Pipeline (page classify, PyMuPDF/Docling/Tesseract, chunking)
   └──► 9. Retrieval & RAG Pipeline (hybrid FTS + pgvector, RRF, verification, abstention)
           ├──► 5. Database Repositories (SQLAlchemy 2.x queries, no commit ownership)
           │       └──► 6. ORM Models (12+ tables in schema `studyreg`)
           └──► 7. Provider Adapters (`EmbeddingProvider`, `LLMClient` via factory)

Cross-cutting across layers 1, 3, 7, 8, 9:
10. Security & Observability (`Settings`, `PIISafeLoggingFilter`, `scrub_pii`, `OutboundLLMRequest`)
```

```mermaid
flowchart LR
    subgraph Client["Frontend Application (React + TypeScript + Vite + Tailwind CSS)"]
        UI["Student Chat, Citation & PDF Preview Inspector, Admin View"]
    end

    subgraph API["Backend API Layer (FastAPI Modular Monolith)"]
        GW["API Router & Centralized Auth/Rate Guard"]
        ING_API["Planned Admin Ingestion Endpoints"]
        QRY_API["Planned Query & Citation Endpoints"]
        SEC["Security Layer (scrub_pii, PIISafeLoggingFilter, Outbound Boundary)"]
        SVC["Application Services (Explicit Transaction Boundaries)"]
        RAG["Retrieval & RAG Pipeline (MVP: Deterministic / P2: LangGraph)"]
    end

    subgraph Ingestion["Async Ingestion Pipeline (Worker / Background Loop)"]
        ROUTER["Page Classifier (PyMuPDF Inspector)"]
        DOCLING["Layout & Table Extractor (Docling)"]
        OCR["Image Preprocessor + Tesseract OCR (deu+eng)"]
        CHUNK["Section/Paragraph/Table Chunker"]
        RENDER["Page Image Renderer (PNG Previews)"]
    end

    subgraph Persistence["Repositories, ORM & Storage"]
        REPO["Database Repositories (SQLAlchemy 2.x)"]
        PG[("PostgreSQL 15 + pgvector 1.0.0 (Schema: studyreg)")]
        FS[("Local Storage (Original PDFs & Page PNGs)")]
    end

    subgraph Providers["Provider Adapters (via factory.py)"]
        EMB["EmbeddingProvider (Local E5 / EU API / Mock)"]
        LLM["LLMClient (Local Runtime / EU API / Mock)"]
    end

    UI -->|"HTTPS / REST"| GW
    GW --> ING_API
    GW --> QRY_API
    ING_API --> SVC
    QRY_API --> SVC
    SVC --> SEC
    SVC --> REPO
    SVC -->|"Trigger Job"| ROUTER
    ROUTER --> DOCLING
    ROUTER --> OCR
    ROUTER --> RENDER
    RENDER --> FS
    DOCLING --> CHUNK
    OCR --> CHUNK
    CHUNK --> EMB
    CHUNK --> REPO
    SVC --> RAG
    RAG --> EMB
    RAG <-->|"Hybrid Search: pgvector + tsvector"| REPO
    RAG -->|"PII-Scrubbed Outbound Request"| LLM
    REPO --> PG
```

### 3.2 Backend Layer Responsibilities & Dependency Rules

Strict **unidirectional dependencies** prevent circular imports (`API → Services → Domain / Pipelines → Repositories → ORM Models`; cross-cutting `Config`, `Security`, and `Providers` do not import `API`, `Services`, or `Repositories`):

| Layer | Responsibility | Forbidden Responsibilities |
| :--- | :--- | :--- |
| **1. API Routes** (`api/routes/`) | Parse path/query/body via Pydantic schemas, invoke FastAPI dependencies (`get_db_session`, auth, rate limit), call one application service, return HTTP status/response. | No raw SQL, no `session.commit()`, no chunking/LLM logic, no filesystem path handling. |
| **2. API Schemas** (`schemas/`) | Strict Pydantic v2 validation for HTTP inputs/outputs cleanly decoupled from ORM column internals. | No database access, no business orchestration. |
| **3. Application Services** (`services/`) | Own unit-of-work transaction boundaries (`session.commit()` / rollback), coordinate repositories, ingestion, retrieval, and authorization invariants. | No HTTP `Request`/`Response` objects, no raw FastAPI exceptions leaked with internals. |
| **4. Domain Logic** (`domain/` or pure modules inside services) | Pure Python invariants: German/English section path formatting, regulation version active checks, citation `[Cx]` extraction & verification, abstention rules. | No SQLAlchemy `Session`, no network/file I/O. |
| **5. Database Repositories** (`repositories/`) | Encapsulate all SQLAlchemy 2.x `select()`, `insert()`, `update()`, pgvector distance queries, and PostgreSQL `tsvector` queries; call `session.flush()` when IDs are needed. | Must **never** call `session.commit()`, `session.rollback()`, or instantiate engines. |
| **6. ORM Models** (`models/`) | Table schema mapping, DB constraints, composite same-document FKs, field-level invariant validators in schema `studyreg`. | No service workflows, no API/provider dependencies. |
| **7. Provider Adapters** (`providers/`) | Implement `EmbeddingProvider` and `LLMClient` protocols (`mock`, deferred `local` and `eu_api`); translate vendor timeouts/errors into `ProviderError`. | No direct SQL queries, no bypassing `prepare_outbound_llm_request` on external calls. |
| **8. Ingestion Pipeline** (`ingestion/`) | Stateless stage processors transforming uploaded PDFs into validated pages, sections, paragraphs, tables, chunks, page PNGs, and diagnostics. | Does not manage HTTP auth or invent DB roles. |
| **9. Retrieval & RAG Pipeline** (`retrieval/`) | Execute language detection, query embedding, metadata-filtered FTS + vector retrieval, RRF fusion, optional reranking, prompt assembly, verification, abstention. | Must never scrub retrieved official chunks or execute unverified citations. |
| **10. Security & Observability** (`security/`, `config/`) | Centralized settings, `scrub_pii`, `PIISafeLoggingFilter`, `OutboundLLMRequest`, upload validation, auth/rate helpers, sanitized exceptions. | Must never log `.env` secrets, raw DB URLs, or unredacted PII on error. |

---

## 4. Detailed Companion Blueprints

To keep specifications focused and implementation-ready, detailed specifications live in companion documents:

- **[API_DESIGN.md](./API_DESIGN.md):** Planned `/api/v1` REST endpoints, Pydantic schemas, auth rules, validation constraints, and sanitized error contracts.
- **[INGESTION_DESIGN.md](./INGESTION_DESIGN.md):** 12-stage PDF ingestion pipeline, OCR/table/diagram handling, `IngestionJob`/`IngestionEvent` state machine, deduplication, and resource budgets.
- **[RAG_PIPELINE_DESIGN.md](./RAG_PIPELINE_DESIGN.md):** 12-stage retrieval & synthesis flow, German/English cross-lingual retrieval, RRF + reranking, `[Cx]` verification, and abstention thresholds.
- **[SECURITY_DESIGN.md](./SECURITY_DESIGN.md):** Auth boundaries, untrusted PDF safeguards, PII logging/egress boundaries, rate limiting, transaction ownership, and retry reliability.

---

## 5. Key Architectural Trade-Offs

| Decision Area | Chosen Approach | Alternative Considered | Rationale & Trade-Off |
| :--- | :--- | :--- | :--- |
| **Backend Style** | **Modular Monolith (FastAPI)** | Microservices (API + Ingestion + Retrieval services) | Respects 16 GB RAM / Windows dev constraints and eliminates RPC/broker complexity while preserving strict module boundaries. |
| **Vector + Search Store** | **PostgreSQL 15 + `pgvector` + native `tsvector`** | Dedicated Vector DB (Qdrant/Milvus) + Elasticsearch | Single ACID database guarantees atomic provenance across chunks, versions, and tables with strict relational filtering (`regulation_version_id`). |
| **PDF Extraction** | **PyMuPDF page router + benchmark-gated Docling (with PyMuPDF fallback) + Tesseract OCR** | Docling-mandatory from day 1 or VLM-per-page | Docling is gated on a Phase 1 RAM/disk/latency/quality benchmark within the 16 GB RAM and 10 GB storage budget; **PyMuPDF (`fitz`) + Tesseract OCR** remains a complete viable fallback behind the extractor interface. |
| **Background Jobs (MVP)** | **PostgreSQL `ingestion_jobs` + async worker loop** | Celery + Redis / RabbitMQ | Reuses existing PostgreSQL 15 instance without running Redis/broker services; supports deterministic retries via `attempt_number`. |
| **Citation Mechanism** | **Ephemeral context IDs (`[C1..Cn]`) + DB resolution** | Free-form LLM citation strings | Prevents hallucinated page numbers or section names by resolving `[Cx]` deterministically to `chunks` → `chunk_elements` → `document_pages`. |
| **Conversation History** | **Client-scoped request turns in MVP** | Server-side multi-turn session DB tables | Preserves anonymous no-login MVP privacy and avoids storing PII-heavy conversational history in PostgreSQL. |

---

## 6. Technical Risks & Mitigations

| Risk ID | Risk Description | Severity | Mitigation Strategy |
| :--- | :--- | :--- | :--- |
| **RISK-01** | **OCR Corruption of `§` and Umlauts (`ä/ö/ü/ß`)** | High | Rasterize at ≥ 300 DPI, grayscale/deskew preprocessing, force Tesseract `deu+eng`, record confidence in `document_pages.extraction_metadata`, surface warnings < 70%, rely on dense + lexical fusion. |
| **RISK-02** | **Broken Table Semantics in *Studienverlaufspläne*** | High | Extract structured cells/spans (via benchmark-validated Docling or PyMuPDF `find_tables()` fallback) into `document_tables.structured_data` + `markdown_text`; split oversized tables along row boundaries only while repeating header rows. |
| **RISK-03** | **Omission of Legal Cross-References & Exceptions** | Critical | Expand neighbor/sibling chunks within the same `section_id` in Phase 1; add bounded LangGraph cross-reference hopping in Phase 2. |
| **RISK-04** | **Regulation Version Contamination (*PO 2019* vs. *PO 2022*)** | Critical | Mandatory `regulation_version_id` / `is_current` SQL filter inside every pgvector & `tsvector` query; partial unique index enforces single `is_current` per regulation. |
| **RISK-05** | **Hallucinated Rules or Citations** | Critical | Low-temperature grounded prompting, pre/post abstention gates, ephemeral `[Cx]` verification against retrieved `chunk_id`s, Golden Dataset CI gate. |
| **RISK-06** | **Resource Exhaustion on 16 GB RAM / 2 GB VRAM** | High | CPU-first inference (`MAX_WORKERS=2`, `CPU_THREAD_LIMIT=4`), Docling feasibility gate with PyMuPDF fallback, per-page OCR scratch deletion inside `TEMP_STORAGE_DIR/jobs/`, and 10 GB total storage cap. |
| **RISK-07** | **PII or Credential Leakage in Logs / External APIs** | High | `PIISafeLoggingFilter` on log handlers, `_scrub_provider_message` on exceptions, `prepare_outbound_llm_request` before `eu_api` egress, least-privilege `studyreg_app` DB role. |
