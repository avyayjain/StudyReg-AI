# StudyReg AI — Technology Stack & Engineering Decisions

**Document Status:** Draft v1.0  
**Guiding Rule:** Every technology must earn its operational footprint. Zero unnecessary components in MVP; clean upgrade paths for Phases 2–3.  

---

## 1. Stack Summary Matrix

| Layer | Selected Technology | Phase Introduced | Primary Responsibility |
| :--- | :--- | :--- | :--- |
| **Language & Runtime** | **Python 3.11 / 3.12** | Phase 1 (MVP) | Unified language across PDF parsing, OCR, FastAPI backend, Streamlit UI, and future LangGraph agents |
| **Backend API** | **FastAPI + Pydantic v2 + Uvicorn** | Phase 1 (MVP) | High-performance async REST API, request/response validation, SSE streaming, background ingestion triggers |
| **Frontend UI** | **Streamlit** | Phase 1 (MVP) | Rapid, interactive chat UI, citation inspector, PDF page PNG viewer, and admin upload tab |
| **Database & Vector Store** | **PostgreSQL 16 + `pgvector`** | Phase 1 (MVP) | Single ACID store for document metadata, chunks, HNSW vector search, German `tsvector` FTS, job state, and query telemetry |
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
- **Important Constraint:** Streamlit communicates *only* with FastAPI over HTTP—never directly with PostgreSQL or the LLM—keeping business logic, PII scrubbing, auth, and citation verification strictly decoupled from the UI.

### 2.3 Streamlit (Presentation Layer)
- **Why chosen:** Allows rapid delivery of an expressive MVP UI with chat components (`st.chat_message`), two-column citation inspection (`st.columns` + `st.image` for PDF page PNGs), and an admin upload panel without maintaining a separate React/TypeScript build pipeline.
- **Trade-off & Exit Path:** Streamlit is ideal for internal pilots and early university rollouts, though less suited for heavy custom theming or 1,000+ concurrent unauthenticated users. Because all RAG logic lives behind FastAPI, Streamlit can be swapped for a React/Next.js frontend in Phase 3 without touching the backend.

### 2.4 PostgreSQL 16 + `pgvector` (Unified Storage & Hybrid Search)
- **Why chosen over a separate Vector DB (Qdrant/Pinecone/Weaviate) + Elasticsearch:**
  1. **Relational Integrity + Vector Search in One Transaction:** Deleting or replacing an obsolete *Prüfungsordnung* atomically removes its metadata, chunks, and vectors without distributed sync drift.
  2. **Strict Metadata Pre-Filtering:** Filtering `WHERE program_name = ... AND version_label = ...` before or alongside HNSW vector scan guarantees zero cross-program leakage.
  3. **Built-in German Lexical Search:** PostgreSQL's native `to_tsvector('german', ...)` + `GIN` index handles exact legal references (`§ 15`, `ECTS`, `INF-201`) alongside `pgvector` cosine distance—delivering true hybrid search without deploying Elasticsearch.
  4. **Zero Extra Infrastructure for MVP Jobs/Telemetry:** A simple `ingestion_jobs` table and `query_logs` table remove the need for Redis + Celery in Phase 1.

### 2.5 PyMuPDF + Docling + Tesseract OCR (Hybrid Multimodal PDF Stack)
No single PDF library handles all four StudyReg AI document traits (prose, tables, diagrams, scans):
- **PyMuPDF (`fitz`):**
  - *Role:* Fast page triage (text density, font/encoding sanity, image coverage %), 300 DPI rasterization for OCR, 150 DPI page PNG rendering for UI previews, and embedded image extraction.
  - *Why not PyMuPDF alone:* PyMuPDF's raw `get_text()` struggles with complex multi-column reading order and nested *Studienverlaufsplan* tables.
- **Docling:**
  - *Role:* Deep document layout understanding on digital/hybrid pages—accurately reconstructing reading order, separating headings/lists/footnotes, and exporting complex academic tables into structured Markdown/HTML with aligned headers and cells.
  - *Trade-off:* Docling loads layout/table ML models (higher memory footprint ~2–4 GB during ingestion), so it runs inside the async ingestion worker rather than the latency-sensitive online query path.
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

### 2.9 Docker & Docker Compose
- **Why chosen:** Tesseract binary dependencies (`tesseract-ocr-deu`), Poppler/PyMuPDF native libs, Docling model weights, PostgreSQL + `pgvector` extension, FastAPI, and Streamlit must run identically across developer laptops and university VMs.
- **Compose Topology (MVP):**
  1. `db`: `pgvector/pgvector:pg16` with persistent named volume.
  2. `api`: FastAPI + ingestion pipeline (with Tesseract `deu+eng` installed) + persistent `/data` volume for uploaded PDFs and rendered page PNGs.
  3. `ui`: Streamlit frontend container communicating with `api` over internal Docker network.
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
