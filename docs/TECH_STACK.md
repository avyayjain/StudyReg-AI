# StudyReg AI — Technology Stack & Engineering Decisions

**Document Status:** Draft v1.0  
**Guiding Rule:** Every technology must earn its operational footprint. Zero unnecessary components in MVP; clean upgrade paths for Phases 2–3.  

---

## 1. Stack Summary Matrix

| Layer | Selected Technology | Phase Introduced | Primary Responsibility |
| :--- | :--- | :--- | :--- |
| **Backend Language & Runtime** | **Python 3.11** (`>=3.11,<3.13`) | Phase 0 (Implemented) | PDF parsing, OCR, FastAPI backend, database persistence, retrieval, and future LangGraph orchestration |
| **Backend API** | **FastAPI + Pydantic v2 + Uvicorn** | Phase 0 (`/health/*`), Phase 1 (Domain REST APIs) | Typed REST APIs, request/response validation, centralized auth & CORS, background ingestion triggers |
| **Frontend UI** | **React + TypeScript + Vite + Tailwind CSS** | Phase 0 (Aligned), Phase 1 (MVP UI Planned) | Standalone SPA for student chat, program/version filtering, citation & PDF preview inspector, feedback, and admin ingestion views over REST |
| **Database & Vector Store** | **PostgreSQL 15 + `pgvector`** | Phase 0 (Implemented) | Single ACID store for document metadata, chunks, `Vector(384)` storage, language-aware DE/EN `tsvector` FTS, job state, and query telemetry |
| **PDF Inspection & Rendering** | **PyMuPDF (`fitz`)** | Phase 1 (MVP) | Fast page classification (text vs. scanned vs. hybrid), rasterization at 300 DPI for OCR, and 150 DPI page preview PNGs |
| **Layout & Table Parsing** | **Docling** | Phase 1 (MVP) | Deep layout analysis, multi-column reading order, heading hierarchy, and structured Markdown/HTML table extraction |
| **OCR Engine** | **Tesseract OCR (`deu` + `eng`)** | Phase 1 (MVP) | Offline optical character recognition for scanned pages, stamped annexes, and rasterized diagram text |
| **Embedding Model** | **Multilingual Dense Embeddings (API or local BGE-M3 / `intfloat/multilingual-e5-large`)** | Phase 1 (MVP) | Semantic alignment for German legal text and cross-lingual English→German queries |
| **LLM Synthesis** | **EU-Hosted Commercial LLM API (or Self-Hosted vLLM/Ollama behind provider interface)** | Phase 1 (MVP) | Context-grounded answer synthesis, structured summarization, and abstention |
| **Agentic Orchestration** | **LangChain + LangGraph** | Phase 2 | Stateful multi-hop cross-reference resolution, *Änderungssatzung* precedence reasoning, and conditional routing |
| **Containerization** | **Docker + Docker Compose** | Phase 1 (MVP) | Reproducible multi-container local & server deployment (API, UI, PostgreSQL+pgvector) |

---

## 2. Detailed Engineering Justifications

### 2.1 Python (3.11+)
- **Why chosen:** The entire document intelligence ecosystem (`PyMuPDF`, `Docling`, `pytesseract`/`tesserocr`, `psycopg`, `pgvector`, `LangGraph`) is Python-native. Using one language eliminates serialization bridges between ingestion and retrieval services.
- **Engineering Discipline:** Enforce type hints (`mypy`/`pyright`), Pydantic schemas at API/DB boundaries, and clean dependency injection so model providers and retrievers are unit-testable without live API calls.

### 2.2 FastAPI (Backend API & Orchestration Host)
- **Why chosen:** Native `asyncio` support for non-blocking calls to PostgreSQL and external LLM/Embedding APIs, automatic OpenAPI documentation for frontend/integration contracts, and clean SSE streaming support (`StreamingResponse`) for fast perceived latency.
- **Why not Flask or Django:** Flask lacks built-in async and Pydantic contract validation; Django's ORM and admin monolith add unnecessary ceremony when PostgreSQL + `pgvector` hybrid SQL queries are central.
- **Important Constraint:** The React frontend communicates *only* with FastAPI over HTTP/HTTPS REST—never directly with PostgreSQL, pgvector, backend files, or external LLM providers—keeping business logic, PII scrubbing, auth, and citation verification strictly decoupled from the browser client.

### 2.3 React + TypeScript + Vite + Tailwind CSS (Presentation Layer)
- **Why chosen as the MVP frontend:**
  - **Clean Frontend/Backend Decoupling:** Separates interactive student chat, PDF page preview inspection, and admin upload workflows cleanly from the Python RAG/database modular monolith across explicit REST boundaries.
  - **Type Safety Across the API Boundary (`TypeScript`):** Frontend request/response interfaces align directly with FastAPI Pydantic v2 contracts (planned in Phase 1), ensuring consistent handling of citations, loading states, abstentions, and structured errors.
  - **Fast Tooling Without Framework Bloat (`Vite` + `Tailwind CSS`):** Vite delivers rapid local dev HMR and lightweight static production builds without requiring a Next.js SSR server; Tailwind CSS enables accessible, responsive German/English regulatory UI styling without extra heavy component libraries or global state frameworks (such as Redux).
- **Engineering Discipline:** Frontend state remains localized to React components/hooks; no database credentials, storage paths, or provider API keys ever exist in the frontend codebase or build output. (Phase 0 establishes architecture alignment only; frontend packages and source code are introduced in Phase 1.)

### 2.4 PostgreSQL 15+ + `pgvector` (Unified Storage & Hybrid Search)
- **Why chosen over a separate Vector DB (Qdrant/Pinecone/Weaviate) + Elasticsearch:**
  1. **Relational Integrity + Vector Search in One Transaction:** Deleting or replacing an obsolete *Prüfungsordnung* atomically removes its metadata, chunks, and vectors without distributed sync drift.
  2. **Strict Metadata Pre-Filtering:** Filtering `WHERE program_name = ... AND version_label = ...` before or alongside HNSW vector scan guarantees zero cross-program leakage.
  3. **Built-in German/English Lexical Search:** Language-aware PostgreSQL `to_tsvector('german' / 'english', ...)` + `GIN` indexes (added and benchmarked in Phase 1) handle exact legal references (`§ 15`, `ECTS`, `INF-201`) and English queries alongside `pgvector` cosine distance—delivering hybrid search without deploying Elasticsearch.
  4. **Zero Extra Infrastructure for MVP Jobs/Telemetry:** A simple `ingestion_jobs` table and `query_logs` table remove the need for Redis + Celery in Phase 1.

### 2.5 PyMuPDF + Docling + Tesseract OCR (Hybrid Multimodal PDF Stack)
No single PDF library handles all four StudyReg AI document traits (prose, tables, diagrams, scans):
- **PyMuPDF (`fitz`):**
  - *Role:* Fast page triage (text density, font/encoding sanity, image coverage %), 300 DPI rasterization for OCR, 150 DPI page PNG rendering for UI previews, and embedded image extraction.
  - *Why not PyMuPDF alone:* PyMuPDF's raw `get_text()` struggles with complex multi-column reading order and nested *Studienverlaufsplan* tables.
- **Docling (Gated by Phase 1 Feasibility Benchmark):**
  - *Role:* Candidate layout/table extractor on digital/hybrid pages—reconstructing multi-column reading order and exporting complex academic tables into structured Markdown/structured JSONB cells.
  - *Feasibility Gate & Trade-off:* Docling downloads ML weights and increases ingestion RAM usage (~2–4 GB). Before making Docling mandatory, Phase 1 runs a reproducible feasibility benchmark measuring peak RAM, total disk footprint (against the 10 GB budget), 80-page runtime (`<= 180s`), and extraction quality on representative German/English PDFs.
- **Viable PyMuPDF + Tesseract Fallback:** Extraction is abstracted so **PyMuPDF (`fitz` block sorting + `find_tables()`) + Tesseract OCR (`deu+eng`)** serves as a complete, lightweight fallback whenever Docling exceeds resource budgets or on simpler deployments.
- **Tesseract OCR (`deu` + `eng`):**
  - *Role:* Proven, open-source, fully offline OCR for scanned pages, stamped signature pages, and text embedded inside rasterized diagrams.
  - *Engineering Detail:* Explicitly configure German (`deu`) + English (`eng`) traineddata so umlauts (`ä, ö, ü, ß`) and the `§` character are recognized accurately; pair with OpenCV/Pillow grayscale + deskew preprocessing when scan quality varies.

### 2.6 Embedding Models (Multilingual & German-Capable)
- **Key Requirement:** Must handle German legal compounds (*Prüfungsunfähigkeit*, *Regelstudienzeit*) **and** cross-lingual English queries against German text (for international students).
- **Recommended Options:**
  - **Self-Hosted / Local Open-Weight:** `BAAI/bge-m3` (supports 100+ languages, strong German retrieval, 8192-token context, dense + lexical alignment) or `intfloat/multilingual-e5-large`.
  - **API Option (Low Ops in MVP):** EU-hosted embedding API (e.g., `text-embedding-3-large` via Azure OpenAI EU or Mistral Embed) behind an `EmbeddingProvider` interface.
- **Engineering Rule:** Vector dimension `d` and model ID are stored in configuration and recorded per document/index; changing embedding models requires a clean re-index migration script.

### 2.7 LLM API (with Provider Abstraction)
- **Role:** Synthesize concise, citation-tagged answers strictly from retrieved chunks (`temperature = 0.0–0.1`), respecting legal qualifiers and abstaining when evidence is missing.
- **Why API first (EU-hosted) with Local Adapter:**
  - In MVP, high reasoning reliability on dense German legal text and strict adherence to `[C1]` citation formatting strongly favors frontier/strong instruction-tuned LLMs (e.g., EU-hosted GPT-4o / Claude / Mistral Large).
  - Wrapping calls in a `LLMClient` protocol allows German universities with strict on-premise policies to switch to a self-hosted **vLLM / Ollama** endpoint (e.g., Qwen2.5 / Llama-3.3-70B-Instruct) with zero pipeline changes.

### 2.8 LangChain & LangGraph (Introduced in Phase 2)
- **Why Deferred to Phase 2 (Not MVP):**
  - MVP needs a fast, inspectable, deterministic single-hop RAG flow (`Query → Hybrid Retrieve → Rerank → Grounded Generate → Verify Citations`). Introducing LangChain abstractions too early obscures SQL hybrid queries, prompt debugging, and exact latency attribution.
- **Why Introduced in Phase 2:**
  - Real German university regulations span *multiple interacting documents*: *Rahmenprüfungsordnung (APO)* + *Fachspezifische Prüfungsordnung (FPO)* + *Änderungssatzungen* + *Modulhandbuch*.
  - **LangGraph** provides explicit cyclic/conditional state machines ideal for:
    - Query classification & PO-version disambiguation.
    - Iterative cross-reference following (`§ 14 Abs. 2` citing `§ 8 APO`).
    - Amendment conflict checking and self-reflective grounding verification loops.
  - **LangChain** provides standardized tool wrappers, structured output parsers, and callback tracing (e.g., OpenTelemetry/Langfuse-compatible hooks) around those LangGraph nodes.

### 2.9 Docker & Docker Compose (Planned for Phase 1+ Deployment)
- **Why chosen:** Tesseract binary dependencies (`tesseract-ocr-deu`), PyMuPDF native libs, Docling model weights, PostgreSQL + `pgvector` extension, FastAPI, and built React/Vite static frontend assets must deploy reproducibly across developer laptops and university VMs (Phase 0 runs Python and PostgreSQL 15 natively within the 10 GB storage budget).
- **Planned Compose Topology (MVP):**
  1. `db`: PostgreSQL 15+ with `pgvector` and persistent named volume.
  2. `api`: FastAPI + ingestion pipeline (with Tesseract `deu+eng` installed) + persistent `/data` volume for uploaded PDFs and rendered page PNGs.
  3. `frontend`: Built React + TypeScript + Vite + Tailwind CSS static bundle (served separately or proxying `/api/*` to `api` over HTTP/HTTPS REST).
- **Scaling Note (Phase 2+):** Split the async ingestion worker into a separate `worker` service (still sharing the `api` image) so heavy Docling/OCR jobs never compete with online FastAPI query CPU/RAM.

---

## 3. Technologies Intentionally Excluded (Anti-Bloat Policy)

| Excluded Technology | Why Excluded in StudyReg AI |
| :--- | :--- |
| **Dedicated Vector DB (Pinecone, Milvus, Qdrant)** | Redundant operational overhead at ≤ 100k chunks; `pgvector` handles HNSW + SQL metadata filtering + ACID transactions natively. |
| **Elasticsearch / OpenSearch** | Unnecessary while PostgreSQL `tsvector` + GIN indexes handle German lexical matching effectively. |
| **Kubernetes (K8s)** | Over-engineered for a single-institution or pilot deployment; Docker Compose suffices until multi-university HA is required. |
| **Celery + RabbitMQ/Redis (MVP)** | Overkill for infrequent admin PDF uploads; a PostgreSQL-backed job queue + worker loop suffices in Phase 1. |
| **Fine-Tuning LLMs on Regulations** | Regulations change via *Änderungssatzungen* and require exact verbatim traceability; RAG + structured ingestion is far safer, cheaper, and instantaneously updatable. |

---

## 4. Phase 0 Provider Readiness & Adapter Contracts (Implemented vs. Planned)

### 4.1 Supported Provider Identifiers & Selection Status

Centralized `Settings` (`src/studyreg/config/settings.py`) normalizes and validates both `EMBEDDING_PROVIDER` and `LLM_PROVIDER` against three explicit identifiers (`"mock"`, `"local"`, `"eu_api"`):

| Provider ID | Status in Phase 0 | Runtime & Network Behavior | Production Policy |
| :--- | :--- | :--- | :--- |
| **`mock`** | **Implemented** (`MockEmbeddingProvider`, `MockLLMClient`) | Fully offline, deterministic test doubles; zero network calls or model weights | Explicitly **rejected** when `APP_ENV="production"` |
| **`local`** | **Deferred to Phase 1** | Factory raises `ProviderConfigurationError` (`PROVIDER_NOT_IMPLEMENTED`) | No silent fallback to `mock` |
| **`eu_api`** | **Deferred to Phase 1** | Factory raises `ProviderConfigurationError` (`PROVIDER_NOT_IMPLEMENTED`) | No silent fallback to `mock` |

- Any empty or unknown provider identifier fails validation (`Settings` raises `ValidationError`; factories raise `ProviderConfigurationError` with `MISSING_PROVIDER_CONFIGURATION` or `UNSUPPORTED_PROVIDER`).
- Factories (`create_embedding_provider(settings)` and `create_llm_client(settings)`) instantiate fresh provider instances per call without import-time network I/O, model loading, or hidden global singletons.

### 4.2 Embedding Adapter Readiness & Multilingual E5 Strategy

- **Contract (`EmbeddingProvider` / `BaseEmbeddingProvider`):** Exposes separate `embed_query(query)` and `embed_documents(texts)` methods plus `provider_id`, `model_id`, and `dimensions`. Outputs are validated for exact length and finite float values (`EmbeddingValidationError`).
- **Multilingual E5 Prefix Responsibility:** Generic contracts do **not** hardcode model prefixes. Future E5 adapters (`intfloat/multilingual-e5-small`) will apply `"query: "` inside `_embed_query_raw()` and `"passage: "` inside `_embed_documents_raw()` cleanly behind `BaseEmbeddingProvider`.
- **Database Schema Alignment (`Vector(384)`):** `studyreg.chunk_embeddings.embedding` is locked at `Vector(384)` (`DEFAULT_EMBEDDING_DIMENSIONS = 384`). For non-`mock` providers (`local`, `eu_api`), `Settings` and `create_embedding_provider()` strictly reject any `EMBEDDING_DIMENSIONS != 384`.
- **Model Identifier & Revision Pinning:** `EMBEDDING_MODEL` defaults to `intfloat/multilingual-e5-small`; optional `EMBEDDING_MODEL_REVISION` allows future adapters to pin an exact Hugging Face commit SHA or model revision tag for deterministic re-indexing.

### 4.3 LLM Adapter Readiness & Security Boundaries

- **Contract (`LLMClient`):** Accepts a frozen Pydantic v2 `LLMGenerationRequest` (`system_prompt`, ordered `messages`, retrieved `context_chunks`, `temperature`, `max_tokens`, `timeout_seconds`, `stop_sequences`) and returns `LLMGenerationResponse` (`text`, `provider_id`, `model_id`, `finish_reason`, optional `TokenUsage`).
- **Mandatory External PII Boundary:** External adapters (`eu_api`) must transform internal `LLMGenerationRequest` instances through `prepare_outbound_llm_request()` (`OutboundLLMRequest`) before network transmission so student `user` messages are deterministically scrubbed via `scrub_pii()` while original questions, `system_prompt`, `system`/`assistant` turns, and retrieved official regulation `context_chunks` remain unmodified.
- **Model Revision & Endpoint Settings:** `LLM_MODEL_REVISION` supports pinning exact quantization/tag revisions; `EU_API_BASE_URL` (optional) requires an `https://` endpoint with a strict ASCII DNS hostname, IPv4 address, or bracketed IPv6 address (non-ASCII internationalized domain names are explicitly rejected in Phase 0), and without embedded credentials, query parameters, or fragments. No API keys or external URLs are stored in defaults or `.env.example`.

### 4.4 Timeout & Error-Handling Strategy

- **Centralized Timeout Bounds:** `EMBEDDING_TIMEOUT_SECONDS` and `LLM_TIMEOUT_SECONDS` both default to `30.0` seconds and must be finite numbers in `(0, 300.0]`, validated in `Settings` and defensively in factories (`INVALID_TIMEOUT`).
- **Exception Hierarchy & Redaction:** Future `local` and `eu_api` adapters must translate network/runtime timeouts into `ProviderTimeoutError`, malformed outputs/execution failures into `ProviderExecutionError`, and misconfiguration into `ProviderConfigurationError`. All `ProviderError` messages pass through `_scrub_provider_message()`, stripping URL credentials, query parameters, authorization headers, filesystem paths, and student PII, while outbound scrub failures suppress raw exception chaining (`from None`).

### 4.5 Open Decisions Deferred to Phase 1

1. **Concrete EU API Vendor & Data Residency:** Select a GDPR-compliant EU endpoint (for example, EU-hosted Mistral or Azure OpenAI EU) and credential injection strategy outside `.env.example`.
2. **Local CPU / Low-VRAM LLM Runtime:** Benchmark lightweight quantized models (e.g., `llama.cpp` / `Ollama` CPU-first models) within the workstation constraints (16 GB RAM, NVIDIA MX330 2 GB VRAM, 10 GB total AI storage budget).
3. **Retry, Backoff & Circuit-Breaking Policy:** Define bounded idempotent retries for transient `ProviderTimeoutError` / HTTP 429 responses without breaching interactive query latency budgets.
4. **Future Dimension Migration Strategy:** Define dedicated dimension-specific tables or migration scripts if models other than 384 dimensions (`Vector(384)`) are adopted post-MVP.
