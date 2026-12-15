# StudyReg AI — System Architecture

- **Document Status:** Draft v1.1 (Frontend Aligned)
- **Architecture Style:** Standalone React SPA (`TypeScript` + `Vite` + `Tailwind CSS`) + FastAPI Modular Monolith Backend + Hybrid PostgreSQL/pgvector Store

---

## 1. Architectural Philosophy

StudyReg AI is engineered around three core principles:

1. **Multimodal, Page-Aware Ingestion:** A German *Prüfungsordnung* cannot be treated as flat text. Every PDF page is dynamically inspected and routed across native layout extraction, structured table serialization, diagram/figure indexing, or German-tuned OCR.
2. **Traceability-First RAG:** Every stored chunk carries immutable provenance (`document_id`, `version_label`, `page_start`, `page_end`, `section_hierarchy`, `extraction_method`, `verbatim_text`, and page image reference). Generation uses strict structured citation tags verified deterministically before reaching the student.
3. **Pragmatic Evolution (Deterministic MVP → Agentic Phase 2):** In Phase 1 (MVP), the online query pipeline is a transparent, deterministic Python service (`Query → Hybrid Retrieval → Rerank → Grounded Synthesis → Citation Verifier`). In Phase 2, **LangChain** and **LangGraph** are introduced cleanly at the orchestration layer to handle multi-hop cross-references (`§ X i.V.m. § Y`), amendment precedence (*Änderungssatzungen*), and conditional query routing without rewriting ingestion or storage.

---

## 2. High-Level System Architecture

### 2.1 Layered Component & Data Flow Architecture (MVP + Phase 2 Extension Point)

```text
React + TypeScript + Vite + Tailwind CSS
   │
   │ HTTPS / REST API (planned Phase 1+ contracts)
   ▼
FastAPI backend (modular monolith; Phase 0 exposes /health/live, /health/ready)
   │
   ▼
Application services (orchestration, auth guards, PII boundary, citation verification)
   │
   ▼
Providers / retrieval / ingestion (PyMuPDF, Docling, Tesseract, Embeddings, LLMClient)
   │
   ▼
PostgreSQL 15 + pgvector (relational metadata, chunks, vectors, FTS, job state)
```

```mermaid
flowchart LR
    subgraph Client["Frontend Application (React + TypeScript + Vite + Tailwind CSS)"]
        UI["Student Chat, Citation & PDF Preview Inspector, Admin View"]
    end

    subgraph API["Backend API Layer (FastAPI Modular Monolith)"]
        GW["API Router & Centralized Auth Guard"]
        ING_API["Planned Admin Ingestion Endpoints"]
        QRY_API["Planned Query & Citation Endpoints"]
        PII["PII Scrubber & Input Validator"]
        ORCH["RAG Orchestrator (MVP: Deterministic / P2: LangGraph)"]
        VER["Citation Verifier & Abstention Gate"]
    end

    subgraph Ingestion["Offline Ingestion Pipeline (Background Worker)"]
        ROUTER["Page Classifier (PyMuPDF Inspector)"]
        DOCLING["Layout & Table Extractor (Docling)"]
        OCR["Image Preprocessor + Tesseract OCR (deu+eng)"]
        FIG["Diagram / Figure Region Indexer"]
        CHUNK["Legal- & Table-Aware Chunker"]
        RENDER["Page Image Renderer (PNG Previews)"]
    end

    subgraph Storage["Persistence Layer"]
        PG[("PostgreSQL 15 + pgvector (Chunks, Embeddings, tsvector, Jobs, Telemetry)")]
        FS[("Backend File Storage (Original PDFs & Rendered Page PNGs)")]
    end

    subgraph External["Model Services"]
        EMB["Embedding Model API / Local Endpoint"]
        LLM["LLM API (EU-Hosted or Self-Hosted)"]
    end

    UI -->|"HTTPS / REST"| GW
    GW --> ING_API
    GW --> QRY_API
    ING_API -->|"Queue Job + Save PDF"| PG
    ING_API --> FS
    ING_API -->|"Trigger Async"| ROUTER

    ROUTER -->|"Native Text / Tables"| DOCLING
    ROUTER -->|"Scanned / Low-Text Page"| OCR
    ROUTER -->|"Embedded Diagrams"| FIG
    ROUTER --> RENDER
    RENDER --> FS

    DOCLING --> CHUNK
    OCR --> CHUNK
    FIG --> CHUNK
    CHUNK -->|"Batch Embed"| EMB
    CHUNK -->|"Store Chunks + Metadata + Vectors"| PG

    QRY_API --> PII
    PII --> ORCH
    ORCH -->|"Embed Query"| EMB
    ORCH <-->|"Hybrid Search: pgvector + tsvector"| PG
    ORCH -->|"Grounded Prompt"| LLM
    LLM --> VER
    VER -->|"Verified Answer + Citations"| QRY_API
    UI -->|"Fetch Page Preview PNG"| GW
    GW --> FS
```

---

## 3. Component Responsibilities

### 3.1 Presentation Layer: React + TypeScript + Vite + Tailwind CSS
- **Independent Frontend Application:** Built and developed separately from Python using React, TypeScript, Vite, and Tailwind CSS (no Next.js SSR server, Redux, or microservice split). The browser client contains only public frontend build configuration (e.g., `VITE_API_BASE_URL` for local dev vs. deployed backend URL) and **never** holds database credentials, provider API keys, or direct PostgreSQL/pgvector connections.
- **Typed API Contract Consumption:** TypeScript interfaces mirror FastAPI Pydantic v2 request/response schemas (planned in Phase 1). Consistent client-side handling governs loading indicators, structured validation errors, timeouts, and abstention states.
- **Student Q&A Workspace:** Program/regulation version selector (`PO 2022`, `PO 2019`), conversational chat history, progressive or streaming response rendering, feedback submission controls, and persistent legal disclaimer.
- **Citation & Visual Evidence Inspector:** Parses structured citations returned by FastAPI, allowing the student to click any reference to inspect:
  - Document title, regulation version, and legal section path (`§ 15 Abs. 2`).
  - Extraction badge (`Native Text`, `Structured Table`, or `OCR Scan`).
  - Exact verbatim German source quote.
  - Rendered PNG image of the cited PDF page obtained strictly through controlled FastAPI preview endpoints (planned)—never exposing raw backend filesystem paths.
- **Admin Upload & Ingestion Diagnostics View:** Protected admin view allowing authenticated curators to upload PDFs with regulation metadata, monitor ingestion job status (`pending`, `processing`, `completed`, `failed`), and review OCR/table diagnostics via backend endpoints.

### 3.2 Backend API Layer: FastAPI (Modular Monolith)
- **Contract Ownership & Endpoints:** FastAPI owns all REST API schemas, business logic, ingestion workflows, retrieval, and citation verification using Pydantic v2. *(Phase 0 status: only `/health/live` and `/health/ready` are implemented; query, document, feedback, page-preview, and admin ingestion endpoints remain **planned Phase 1 contracts**.)*
- **Centralized Authentication, Upload Security & CORS:** Enforces centralized backend authorization on admin endpoints (Bearer token / API key in MVP; university OIDC/Shibboleth in Phase 2/3), per-IP rate limiting, explicit CORS allowlists for the Vite dev/production origin, and safe PDF upload validation (size limits, MIME/magic-byte check, path-traversal prevention via validated storage keys).
- **Environment & Deployment Boundaries:** Backend secrets and settings live exclusively in server-side `.env` loaded via Pydantic Settings (`src/studyreg/config/settings.py`). In local development, Vite runs a separate dev server proxying/calling FastAPI over HTTP; in production/Docker deployment, Vite builds static assets served separately or behind a reverse proxy routing `/api/*` over HTTPS to the single FastAPI modular monolith backend.
- **PII Scrubber & Outbound Boundary:** Runs deterministic pattern sanitization (`scrub_pii`, `PIISafeLoggingFilter`, `prepare_outbound_llm_request`) so student PII is masked in logs, error messages, and external LLM requests without mutating stored source documents or original internal queries.

### 3.3 Offline Document Ingestion Pipeline
Instead of a naive `pdf_to_text()` loop, ingestion runs asynchronously per document and executes five deterministic stages:

#### Stage A: Page-Level Classification (`Page Classifier`)
For every page $p \in [1, N]$ using **PyMuPDF (`fitz`)**:
- Inspects native extractable character count, character-to-whitespace ratio, presence of garbled/mojibake font encodings, and percentage of page area covered by raster images.
- Classifies each page into one of three modes:
  1. `NATIVE_DIGITAL`: High selectable text density, valid Unicode mapping.
  2. `SCANNED_IMAGE`: Zero or negligible selectable text (< 50 meaningful chars) or full-page raster image.
  3. `HYBRID_MIXED`: Selectable text alongside large embedded raster figures/scanned insets.

#### Stage B: Multimodal Content Extraction
- **Native Layout & Tables (`Docling` + `PyMuPDF`):**
  - `Docling` reconstructs reading order (handling multi-column layouts, headings, lists, and footnotes) and strips repeating running headers/footers.
  - Detected tables (*Studienverlaufsplan*, *Modulkatalog*, *Notenskala*) are serialized to **Markdown tables** (and optional HTML fallback for complex merged cells) so column headers remain bound to cell values.
- **OCR Engine (`Tesseract OCR` with `deu+eng`):**
  - Triggered for `SCANNED_IMAGE` pages and rasterized figure regions in `HYBRID_MIXED` pages.
  - PyMuPDF renders the page at **300 DPI**; preprocessing applies grayscale conversion, adaptive thresholding/contrast normalization, and deskewing before passing to Tesseract (`--psm 3` or `--psm 6` depending on layout, `deu+eng`).
  - Records word/page mean OCR confidence score (`0–100`) in chunk metadata so low-quality scans are flagged to admins.
- **Diagram & Figure Handler:**
  - Embedded diagrams/flowcharts (e.g., thesis approval workflows, prerequisite graphs) are detected via PyMuPDF image/vector block inspection and Docling figure blocks.
  - **MVP Strategy:** Extracts figure captions + surrounding explanatory paragraphs + OCR text inside the figure, tagging the chunk as `chunk_type = "figure"` and linking it directly to the rendered page PNG so students can visually inspect the diagram.
  - **Phase 3 Enhancement:** Optional Vision-Language Model (VLM) summarization generates structured text descriptions of arrows/decision branches for complex flowcharts.

#### Stage C: Legal- & Table-Aware Chunking
- **Regex & Heading Hierarchy Parser:** Identifies German regulatory boundaries (`Teil`, `Kapitel`, `§ <num>`, `Abs. (<num>)`, `Anlage <num>`, `Modul <code/name>`) and attaches a `section_path` string to every chunk.
- **Prose Chunking:** Keeps complete `§` subsections together where possible (target 350–650 tokens, max ~900 tokens, 60–100 token overlap only within long paragraphs), prepending `[Document Title | Section Path]` as contextual header text for embedding quality while preserving clean `verbatim_text` for citation display.
- **Table Chunking:** Never splits a table inside a row. Small/medium tables stay intact as a single `table` chunk. Large multi-page tables split by logical row groups while **prepending the Markdown table header row** to every child chunk.

#### Stage D: Page Preview Rendering & Embedding
- PyMuPDF renders every PDF page to a medium-resolution PNG (e.g., 150 DPI) stored in `/data/pages/{doc_id}/page_{n:04d}.png` for instant UI citation preview without exposing raw unindexed PDF internals.
- Chunks are batch-embedded via the configured Embedding Service and committed atomically to PostgreSQL (`documents`, `pages`, `chunks` tables).

### 3.4 Persistence Layer: PostgreSQL + pgvector
Using a single PostgreSQL 16 instance with `pgvector` eliminates infrastructure sprawl while providing ACID transactions for document versioning and hybrid retrieval:
- `documents`: `id`, `title`, `university`, `program_name`, `version_label`, `regulation_type`, `effective_date`, `sha256`, `status`, `ingestion_report_json`, `created_at`.
- `chunks`: `id`, `document_id`, `chunk_type` (`prose` | `table` | `ocr` | `figure`), `page_start`, `page_end`, `section_path`, `verbatim_text`, `embedding_text`, `ocr_confidence`, `embedding VECTOR(d)` (HNSW index), `tsv TSVECTOR` (GIN index, `'german'` text search config), `token_count`.
- `query_logs` & `feedback`: anonymized `query_id`, `scrubbed_query`, `program_filter`, `retrieved_chunk_ids`, `cited_chunk_ids`, `abstained` (bool), `latency_ms`, `user_rating`, `feedback_category`.

### 3.5 Online Retrieval & Grounded Generation Pipeline

#### MVP Flow (Deterministic Python Pipeline)
```mermaid
sequenceDiagram
    actor Student
    participant UI as React Frontend
    participant API as FastAPI Backend (Planned REST)
    participant DB as PostgreSQL + pgvector
    participant LLM as LLM Provider Boundary
    participant Verifier as Citation Verifier

    Student->>UI: Select PO 2022 + Ask question
    UI->>API: HTTPS POST (planned query endpoint)
    API->>API: Scrub PII & embed query
    API->>DB: Dense vector search (Top 25, scoped to PO 2022)
    API->>DB: German tsvector BM25/rank search (Top 25, scoped)
    DB-->>API: Candidate chunks
    API->>API: Reciprocal Rank Fusion (RRF) + Rerank to Top 6
    API->>API: Confidence Gate Check
    alt Retrieval score below abstention threshold
        API-->>UI: Safe Abstention ("Not covered in regulations")
    else Sufficient evidence
        API->>LLM: Prompt with numbered chunks [C1..C6] + strict grounding rules
        LLM-->>API: Answer with inline tags [C1], [C3] + abstention flag if partial
        API->>Verifier: Validate every [Cx] exists in retrieved set & map to metadata
        Verifier-->>API: Verified Answer + Structured Citations + Page Preview URLs
        API-->>UI: JSON Response (or SSE Stream)
    end
```

1. **Dual-Path Hybrid Search:**
   - **Dense Semantic Search (`pgvector` HNSW cosine distance):** Captures paraphrased student queries (e.g., *"Was passiert wenn ich durchfalle?"* → *Wiederholung von Prüfungen*).
   - **Lexical Full-Text Search (`tsvector` with German dictionary + exact token matching):** Ensures exact hits on `§ 14`, `Abs. 2`, `ECTS`, `LP`, and module codes (`INF-B-210`) that embeddings alone can blur.
2. **Reciprocal Rank Fusion (RRF) + Reranking:** Combines dense and lexical rankings (`score = 1/(k + rank_dense) + 1/(k + rank_lex)`), optionally followed by a lightweight cross-encoder reranker (or top-K cutoff) and neighbor-chunk expansion for split `§` sections.
3. **Pre-Generation & Post-Generation Abstention Gate:**
   - If top fused/reranked scores fall below a calibrated empirical threshold, skip LLM synthesis or return a high-confidence abstention template.
   - Inside the prompt, the LLM is instructed to state clearly if only part of the question is answered or if the regulations contain no rule on the topic.
4. **Deterministic Citation Verifier:**
   - The LLM cites chunks strictly by ephemeral context IDs (`[C1]`, `[C2]`) rather than typing arbitrary page numbers from memory.
   - The Python post-processor maps `[C1]` deterministically back to PostgreSQL metadata (`doc_title`, `section_path`, `page_start`, `verbatim_text`, `page_image_url`). Any malformed or out-of-range citation tag is caught and stripped/flagged before response delivery.

#### Phase 2 Evolution: LangChain & LangGraph Orchestration
When moving from single-regulation Q&A to multi-document corpora (*APO + FPO + Änderungssatzungen*):
- **LangGraph StateGraph** replaces the linear `ORCH` function with explicit state nodes:
  1. `classify_intent`: Determines whether the query is simple lookup, cross-document comparison, out-of-scope, or requires PO version clarification.
  2. `retrieve_primary`: Runs the existing PostgreSQL hybrid retriever.
  3. `extract_cross_references`: Scans retrieved chunks for legal references (`gemäß § 9 APO`, `siehe Anlage 2`) and executes a bounded 1-hop follow-up retrieval.
  4. `resolve_amendments`: Checks if any *Änderungssatzung* modifies the retrieved `§` for the user's cohort/effective date.
  5. `synthesize_and_verify`: Runs the grounded LLM synthesis and deterministic Citation Verifier.

---

## 4. Key Architectural Trade-Offs

| Decision Area | Chosen Approach | Alternative Considered | Rationale & Trade-Off |
| :--- | :--- | :--- | :--- |
| **Vector + Search Store** | **PostgreSQL + pgvector + native `tsvector`** | Dedicated Vector DB (Qdrant/Milvus) + Elasticsearch | **Rationale:** University regulation corpora are modest in size (10k–100k chunks), making a single ACID database drastically simpler to operate, backup, and filter by relational metadata (`program`, `version`, `effective_date`). **Trade-off:** Less horizontal sharding out of the box than Milvus, which is unnecessary at university scale. |
| **PDF Extraction** | **Hybrid PyMuPDF page router + Docling + Tesseract OCR** | PyMuPDF-only or pure VLM-per-page | **Rationale:** PyMuPDF alone scrambles multi-column layouts and complex *Studienverlaufsplan* tables; running VLM on every page is slow and costly. Docling handles native layout/tables cleanly while Tesseract handles scanned pages reliably offline. **Trade-off:** Higher ingestion CPU/RAM footprint (~2–4 GB for Docling models) mitigated by async background ingestion. |
| **Orchestration (MVP vs. P2)** | **Clean Python pipeline in MVP; LangChain/LangGraph in Phase 2** | LangGraph from Day 1 | **Rationale:** Starting with direct Python + SQL + HTTP calls keeps MVP debugging, latency profiling, and prompt iteration transparent without framework overhead. Introducing LangGraph in Phase 2 directly solves stateful multi-hop cross-reference and amendment loops where a graph shines. **Trade-off:** Requires keeping retrieval/LLM interfaces clean so Phase 2 migration is a drop-in swap of the orchestrator module. |
| **Citation Mechanism** | **Ephemeral ID grounding (`[C1]`) + deterministic metadata mapping** | Asking LLM to write `[Doc, § X, Page Y]` free-form | **Rationale:** LLMs frequently misread or hallucinate page numbers inside long contexts. Binding citations to `[C1..Cn]` and resolving page/section metadata in code guarantees 100% metadata fidelity. |
| **Async Job Queue (MVP)** | **PostgreSQL job table + FastAPI background worker** | Celery + Redis / RabbitMQ | **Rationale:** Avoids running an extra message broker in Docker for low-frequency admin PDF uploads. Can be upgraded to Celery/ARQ cleanly if multi-tenant concurrency grows. |

---

## 5. Technical Risks & Mitigations

| Risk ID | Risk Description | Severity | Mitigation Strategy |
| :--- | :--- | :--- | :--- |
| **RISK-01** | **OCR Corruption of Legal Symbols & Umlauts:** Poor scans corrupt `§` into `S` or `$`, or drop `ä/ö/ü/ß`, breaking lexical retrieval and altering meaning (e.g., *kann* vs. *muss*, negation *nicht*). | High | Rasterize at ≥ 300 DPI; preprocess (grayscale, deskew, contrast); force Tesseract `deu+eng` traineddata; compute page OCR confidence and warn admins if < 70%; use hybrid dense+lexical search so semantic vectors recover minor OCR typos. |
| **RISK-02** | **Broken Table Semantics in *Studienverlaufspläne*:** Multi-page or multi-header ECTS tables split across chunks lose semester or module associations, causing wrong credit totals. | High | Use Docling table structure recognition; serialize tables as Markdown with header rows; repeat headers on every row-group split; add a dedicated tabular Q&A slice to the Golden Dataset. |
| **RISK-03** | **Omission of Legal Exceptions & Cross-References:** Retrieving `§ 14 Abs. 1` without `Abs. 2` (*"Abweichend von Absatz 1..."*) or a linked `Anlage` yields a dangerously incomplete answer. | Critical | Perform parent/sibling chunk expansion within the same `§` in MVP; add explicit cross-reference graph/hop retrieval in Phase 2 LangGraph. |
| **RISK-04** | **Version Contamination (*PO 2019* vs. *PO 2022*):** Mixing rules from an older examination regulation into a newer cohort's answer. | Critical | Enforce mandatory `program_name` + `version_label` metadata filter in all SQL/pgvector `WHERE` clauses; display active regulation scope prominently in every UI message. |
| **RISK-05** | **Hallucinated Rules or Citations:** LLM fills gaps from general knowledge of German universities rather than the uploaded PDF. | Critical | Low-temperature synthesis (`0.0–0.1`), strict XML context delimiters, pre- and post-generation abstention gates, ephemeral `[Cx]` citation verification, and automated RAGAS faithfulness CI gate. |
| **RISK-06** | **Diagrams Containing Critical Workflow Logic:** Flowcharts without text captions lose arrow/branch meaning during text extraction. | Medium | Extract embedded figure OCR + surrounding captions in MVP + display rendered page PNG directly to the student; add VLM flowchart-to-text enrichment in Phase 3. |
| **RISK-07** | **GDPR / Data Residency Exposure via External LLM API:** Student pastes PII or admin uploads internal draft PDF sent to non-EU API. | High | Scrub PII before logging/calling external APIs; enforce EU-hosted zero-retention endpoints or drop-in self-hosted LLM (Ollama/vLLM) via provider interface. |
