# StudyReg AI — Functional, Non-Functional & Security Requirements

**Document Status:** Draft v1.0  
**Scope:** MVP (Phase 1) and Post-MVP Roadmap (Phases 2–3)  

---

## 1. Functional Requirements

### 1.1 Document Ingestion & Multimodal Extraction (`FR-ING`)

| ID | Requirement | Phase | Priority | Acceptance / Verification Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **FR-ING-01** | **PDF Upload & Metadata Registration:** The system shall allow authorized admins to upload PDF regulation documents along with structured metadata: `university`, `program_name`, `degree_type` (B.Sc./M.Sc./etc.), `regulation_type` (APO/FPO/SO/Modulhandbuch/Änderungssatzung), `version_label` (e.g., PO 2022), `effective_date`, and `language`. | MVP | Must | Upload endpoint validates PDF MIME type, computes SHA-256 checksum to prevent duplicate ingestion of identical files, and persists document metadata in PostgreSQL. |
| **FR-ING-02** | **Page-Level Extraction Routing (Native vs. Scanned vs. Hybrid):** The ingestion pipeline shall inspect every page individually rather than assuming uniform PDF text extractability. Pages with insufficient native text density or dominant full-page raster images shall automatically route to OCR. | MVP | Must | Tested on mixed PDFs (digital prose + scanned *Anlage* pages): 100% of image-only pages trigger OCR; native digital pages avoid unnecessary OCR degradation. |
| **FR-ING-03** | **German-Aware OCR Processing:** For scanned or low-text pages, the pipeline shall rasterize pages at ≥ 300 DPI, apply image preprocessing (grayscale, deskew/contrast normalization where needed), and execute Tesseract OCR with German and English language packs (`deu+eng`) preserving German umlauts (`ä, ö, ü, ß`) and legal symbols (`§`). | MVP | Must | OCR output on 300 DPI German regulatory scans achieves ≤ 5% CER; `§` and umlauts are preserved cleanly without encoding corruption. |
| **FR-ING-04** | **Layout-Aware Prose & Legal Hierarchy Parsing:** Native/Docling extraction shall preserve reading order across multi-column layouts, strip repetitive running headers/footers and page stamps, and detect German regulatory structural markers (`Teil`, `§ X`, `Abs. Y`, `Anlage Z`, module IDs). | MVP | Must | Extracted chunks retain `section_hierarchy` metadata (e.g., `§ 15 Wiederholung von Prüfungen > Abs. 2`) and exclude boilerplate header/footer strings from chunk text. |
| **FR-ING-05** | **Structured Table Extraction & Serialization:** The pipeline shall detect tables (curriculum plans, ECTS matrices, grading scales, module overviews) and serialize them into structured Markdown and/or HTML rather than flattened text lines, keeping column headers aligned with cell values. | MVP | Must | Tables with merged or multi-line cells (e.g., *Studienverlaufsplan*) preserve column-to-value associations; oversized tables split row-wise while repeating table headers in every child chunk. |
| **FR-ING-06** | **Diagram & Embedded Figure Indexing (MVP Baseline):** For pages containing diagrams, flowcharts, or non-table figures, the pipeline shall detect image/vector regions, capture surrounding captions/paragraphs, run OCR on embedded diagram text if rasterized, and store a rendered page/region PNG reference for user inspection. | MVP | Must | Queries referencing a captioned diagram retrieve the figure context and render the corresponding PDF page image in the citation viewer. |
| **FR-ING-07** | **Semantic Diagram/Flowchart Understanding (VLM Enrichment):** For complex visual flowcharts (e.g., thesis registration workflows, prerequisite trees) where OCR alone loses arrow/branch semantics, an optional multimodal Vision-Language step shall generate structured textual flow descriptions linked to the source page image. | Future (Phase 3) | Should | Complex prerequisite flowcharts are converted into accurate step/edge descriptions validated by a human reviewer during ingestion. |
| **FR-ING-08** | **Structure-Aware Chunking & Parent-Child Linking:** Text and tables shall be chunked respecting paragraph (`§`/`Abs.`) and table boundaries, attaching parent section context and overlap without splitting mid-sentence or mid-table-row unless exceeding token ceiling. | MVP | Must | No prose chunk splits inside a short `§` subsection unnecessarily; every chunk stores `doc_id`, `page_start`, `page_end`, `chunk_type` (`prose`, `table`, `figure_ocr`), `section_path`, and `verbatim_text`. |
| **FR-ING-09** | **Page Image Artifact Generation:** During ingestion, the pipeline shall render and store page preview images (PNG/WebP) per page (or bounding-box crops) so the UI can display exact visual evidence alongside text citations. | MVP | Must | Every indexed page has an accessible rendered image stored locally/in object storage mapped by `(doc_id, page_number)`. |
| **FR-ING-10** | **Ingestion Quality Report & Re-indexing:** After processing a document, the system shall produce an ingestion report detailing total pages, native vs. OCR page counts, table count, figure count, mean OCR confidence, and chunk count, and allow safe deletion or re-indexing of a document version. | MVP | Should | Admin UI displays per-document ingestion diagnostics and flags pages with OCR mean confidence < 70% for manual review. |

---

### 1.2 Hybrid Retrieval & Regulatory Reasoning (`FR-RET`)

| ID | Requirement | Phase | Priority | Acceptance / Verification Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **FR-RET-01** | **Metadata-Scoped Filtering:** Users and the API shall filter retrieval by `program_name` and `version_label` (e.g., *B.Sc. Informatik PO 2022*) so rules from unrelated degrees or obsolete examination regulations do not contaminate answers. | MVP | Must | Query scoped to `PO 2022` returns zero chunks from `PO 2018` in vector or full-text candidate sets. |
| **FR-RET-02** | **Hybrid Dense + Lexical Retrieval:** Retrieval shall combine semantic vector similarity (pgvector) with PostgreSQL full-text search (`tsvector` / `ts_rank_cd` tuned for German stemming and exact identifiers like `§ 14`, `ECTS`, module codes `INF-302`) using Reciprocal Rank Fusion (RRF) or weighted score fusion. | MVP | Must | Exact queries containing `§ 14 Abs. 2` or module codes retrieve the exact target chunk in Top-3 even when semantic paraphrasing is weak. |
| **FR-RET-03** | **Cross-Encoder / Second-Stage Reranking:** Top-K fused candidates (e.g., K=25) shall be reranked down to Top-N (e.g., N=6–8) before LLM context assembly to maximize precision for nuanced legal phrasing and tables. | MVP | Should | Measurable improvement in Recall@5 / MRR over single-stage retrieval on the Golden Evaluation Set. |
| **FR-RET-04** | **Neighbor / Parent Context Expansion:** When a retrieved chunk belongs to a `§` subsection or split table, the retriever shall optionally expand adjacent sibling chunks or parent section headers so legal exceptions (*"Soweit Absatz 1 nichts anderes bestimmt..."*) are not omitted. | MVP | Should | Exception clauses in the same `§` are preserved in the LLM context window. |
| **FR-RET-05** | **Cross-Reference Resolution & Multi-Hop Agentic Retrieval:** Using LangGraph, the system shall detect legal cross-references in retrieved chunks (e.g., *"gemäß § 12 Abs. 3"* or *"siehe Rahmenprüfungsordnung § 9"*) and execute secondary retrieval hops before generating the final answer. | Future (Phase 2) | Must (P2) | Multi-hop queries spanning APO + FPO resolve both documents and cite both paragraphs accurately. |
| **FR-RET-06** | **Amendment (*Änderungssatzung*) Precedence Reasoning:** In multi-version corpora, LangGraph shall retrieve base regulations alongside *Änderungssatzungen* and *Übergangsbestimmungen*, applying temporal precedence rules and surfacing conflicts explicitly. | Future (Phase 2) | Should | Queries affected by an amendment cite both the original clause and the superseding amending clause with effective dates. |

---

### 1.3 Grounded Answer Generation & Citation Traceability (`FR-GEN` & `FR-CIT`)

| ID | Requirement | Phase | Priority | Acceptance / Verification Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **FR-GEN-01** | **Strict Context-Only Grounding:** The LLM prompt and orchestration layer shall instruct the model to synthesize answers *exclusively* from the retrieved chunks, prohibiting reliance on parametric/external university knowledge. | MVP | Must | Adversarial tests asking about rules from other universities or altered rules return only what is in the uploaded PDF. |
| **FR-GEN-02** | **Confidence-Gated Safe Abstention:** If retrieval relevance scores fall below a calibrated threshold or the LLM determines the retrieved evidence does not answer the question, the system shall explicitly abstain and direct the user to the *Prüfungsamt* / *Studienberatung*. | MVP | Must | ≥ 95% of out-of-scope questions (e.g., cafeteria hours, exact semester exam dates, unuploaded programs) trigger explicit abstention without guessing. |
| **FR-GEN-03** | **Structured, Student-Friendly Answers:** Answers shall be concise, well-structured (bullet points or Markdown tables for module/credit summaries), and preserve exact legal qualifiers (*"in der Regel"*, *"spätestens innerhalb von 3 Tagen"*, *"unverzüglich"*). | MVP | Must | Critical conditions, deadlines, and exceptions present in retrieved chunks are never silently dropped during summarization. |
| **FR-GEN-04** | **Bilingual Query & Translation Support:** The system shall support English questions querying German regulatory PDFs (Phase 1 best-effort; Phase 2/3 formal query translation + bilingual glossary + dual-language citation excerpts). | MVP (partial) / Future (P3 full) | Should | English query about *"thesis registration prerequisites"* retrieves German `§` on *Zulassung zur Bachelorarbeit* and cites the German source. |
| **FR-CIT-01** | **Mandatory Inline Citations:** Every regulatory statement in the generated response must carry an inline structured citation identifier referencing the source document, section (`§` / `Anlage`), and page number (e.g., `[FPO Informatik 2022, § 15 Abs. 2, S. 12]`). | MVP | Must | Response post-processor verifies every citation tag maps to an actual chunk ID returned by retrieval in the current request. |
| **FR-CIT-02** | **Citation Integrity Verification (Anti-Hallucination Check):** Before returning the final response to the user, a deterministic validator shall check that all cited `[chunk_id / § / page]` markers exist in the retrieved context set and strip/flag ungrounded citations. | MVP | Must | 0% fabricated chunk IDs or non-existent page numbers reach the UI. |
| **FR-CIT-03** | **Verbatim Evidence & Visual Page Traceability:** For each citation in a response, the backend API (planned) shall return the `chunk_id`, `doc_title`, `section_path`, `page_number`, `extraction_method` (`native` / `table` / `ocr`), `verbatim_excerpt`, and a controlled backend preview reference (`page_image_url`). | MVP | Must | Clicking any citation in the React frontend retrieves the verbatim text snippet and rendered PDF page image from the backend REST endpoint. |
| **FR-CIT-04** | **Bounding-Box Visual Highlighting:** Render highlighted bounding boxes over the exact paragraph, table, or diagram region on the PDF page image. | Future (Phase 2) | Could | Page preview image highlights the cited region coordinates stored during Docling/PyMuPDF/Tesseract extraction. |

---

### 1.4 User Interface & Administration (`FR-UI` & `FR-ADM`)

| ID | Requirement | Phase | Priority | Acceptance / Verification Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **FR-UI-01** | **Interactive Q&A Workspace:** Standalone React + TypeScript + Vite + Tailwind CSS web UI with program/version selector, conversational chat history (session-scoped), progressive or streaming answer display, and suggested example questions. | MVP | Must | New student can select a program and receive a cited answer in ≤ 3 clicks with consistent loading and error handling. |
| **FR-UI-02** | **Side-by-Side Citation & Page Inspector:** Clicking a citation opens an evidence inspector showing the verbatim regulation quote, extraction type badge (`Text` / `Table` / `OCR`), and rendered PDF page image fetched via controlled FastAPI endpoints (planned). | MVP | Must | All citations in a message are inspectable without leaving the chat page; direct PDF storage paths are never exposed to the browser. |
| **FR-UI-03** | **Persistent Legal Disclaimer & User Feedback:** React UI displays a non-dismissible disclaimer (*"Informational aid only; legally binding is solely the official PDF"*) and provides thumbs-up / thumbs-down + issue category feedback per answer via REST. | MVP | Must | User feedback (`helpful`, `wrong_citation`, `hallucination`, `missing_info`) is logged via FastAPI with `query_id` in PostgreSQL without storing PII. |
| **FR-UI-04** | **Decoupled Frontend & Typed REST Boundary:** Frontend presentation logic in React/TypeScript communicates exclusively through documented FastAPI REST API contracts (planned in Phase 1), handles loading/API error states consistently, never connects directly to PostgreSQL/pgvector, and contains zero database or LLM/embedding provider credentials. | MVP | Must | Frontend build contains no DB drivers, secrets, or provider API keys; all validation, retrieval, ingestion, auth, and citation verification execute solely in FastAPI. |
| **FR-ADM-01** | **Admin Document Management Panel:** Protected admin route/view in the React UI communicating with authenticated FastAPI endpoints (planned) to upload PDFs, inspect ingestion status (`pending`, `processing`, `completed`, `failed`), review OCR warnings, and archive/delete obsolete documents. | MVP | Must | Unauthenticated users cannot upload, overwrite, or delete documents; authorization is enforced centrally by FastAPI. |
| **FR-ADM-02** | **Evaluation & Telemetry Dashboard:** Admin React view backed by FastAPI analytics endpoints displaying query volume, abstention rate, user feedback trends, latency metrics, and Golden Dataset regression test scores. | Future (Phase 2) | Should | Admins can inspect failed queries and track eval metrics across prompt or chunking releases. |

---

## 2. Non-Functional Requirements (`NFR`)

| ID | Category | Requirement & Measurable Target |
| :--- | :--- | :--- |
| **NFR-ACC-01** | **Accuracy & Faithfulness** | Answer faithfulness ≥ 95% (MVP) / ≥ 98% (Phase 2) on the Golden Evaluation Set; 0% fabricated citations (deterministic ID validation). |
| **NFR-PERF-01** | **Query Latency** | p50 end-to-end query latency ≤ 3.0s; p95 ≤ 6.0s (excluding initial cold start); time-to-first-token ≤ 1.8s when streaming is enabled. |
| **NFR-PERF-02** | **Ingestion Throughput** | Async background ingestion handles a typical 80-page mixed PDF (including 15 OCR pages + 10 tables) in ≤ 180 seconds without blocking online Q&A requests. |
| **NFR-SCAL-01** | **Concurrency & Corpus Scale** | MVP supports at least 20 concurrent active student queries and up to 50 regulatory PDFs (~25,000 chunks) on a single Docker host with pgvector HNSW indexing. |
| **NFR-REL-01** | **Availability & Graceful Degradation** | FastAPI exposes `/health/live` and `/health/ready` probes; if the external LLM API times out or returns 429/5xx, the API returns a structured, sanitized error (`503`/`504`) without crashing (with bounded retries once HTTP adapters are wired). |
| **NFR-MAINT-01** | **Modularity & Extensibility** | Ingestion extractors (PyMuPDF, Docling, Tesseract), embedding provider, and LLM client sit behind clean Python interfaces/protocols so models can be swapped via configuration without rewriting core RAG logic. |
| **NFR-OBS-01** | **Observability & Auditability** | Structured JSON logging with `request_id` correlation across FastAPI, ingestion workers, and DB queries; stores retrieval scores, selected `chunk_ids`, token usage, and latency per query. |
| **NFR-PORT-01** | **Deployment Portability** | MVP stack (React + Vite static frontend, FastAPI backend, PostgreSQL 15+ + pgvector, Tesseract) packages reproducibly with `.env` configuration (and optional Docker & Docker Compose in Phase 1+). |
| **NFR-COMP-01** | **Accessibility & Legal Clarity** | UI clearly distinguishes verbatim quotes from synthesized summaries and displays persistent non-legal-advice disclaimers in German/English. |

---

## 3. Security, Privacy & Compliance Considerations (GDPR / DSGVO)

Because StudyReg AI operates within German public universities, **GDPR (DSGVO)**, state data protection laws (*Landesdatenschutzgesetze*), and institutional IT security standards apply from day one.

### 3.1 Data Minimization & PII Protection
- **No Student Accounts Required in MVP:** Students do not need to log in or provide names, *Matrikelnummern* (student IDs), or email addresses to ask questions.
- **PII Redaction Before Logging & LLM Calls:** Students occasionally paste personal details into chat (e.g., *"Ich bin Max Mustermann, Matrikelnr. 123456, und bin 2x durchgefallen..."*). Before persisting query logs or sending prompts to an external LLM API, a lightweight regex/NER PII scrubber shall mask emails, phone numbers, and student ID patterns.
- **Ephemeral Chat State:** Conversation history remains session-scoped in MVP; persistent analytics store anonymized query text, retrieved `chunk_ids`, latency, and feedback flags—never IP addresses or user identifiers.

### 3.2 Data Residency & Third-Party LLM API Governance
- **Public vs. Internal Documents:** Study and examination regulations (*SPO*, *Modulhandbücher*) are typically public *Amtliche Bekanntmachungen*. However, draft regulations or internal advising guidelines must **not** be sent to non-EU commercial LLM endpoints without a Data Processing Agreement (DPA / AVV).
- **Provider Abstraction for Sovereignty:** The LLM and Embedding client abstractions must support:
  1. **EU-hosted commercial APIs** (e.g., Azure OpenAI EU region, Mistral EU, or OpenAI EU data residency with zero-data-retention enabled).
  2. **Self-hosted / University-hosted Open-Weight Models** (e.g., via vLLM / Ollama on university GPU servers) as a drop-in configuration switch for strict on-premise mandates.

### 3.3 Access Control & Ingestion Integrity
- **Role Separation (Planned Phase 1+ REST Contracts):** Note that in Phase 0 only health endpoints (`/health/live`, `/health/ready`) are implemented; domain REST routes (`POST /api/v1/query`, `GET /api/v1/regulations`, `POST /api/v1/admin/documents/upload`, `DELETE /api/v1/admin/documents/{document_id}`) are **planned Phase 1 contracts** (see [API_DESIGN.md](./API_DESIGN.md)). When implemented, student Q&A endpoints remain read-only with respect to the corpus, while ingestion, deletion, and re-indexing endpoints require backend-enforced authentication (Bearer token / API key in MVP; University OIDC/Shibboleth RBAC in Phase 2/3).
- **Upload & PDF Sanitization:** Uploaded PDFs are checked for file size limits, valid PDF magic bytes, and processed in an isolated container/worker context to mitigate PDF parser exploits, decompression bombs, or embedded malicious JavaScript actions.

### 3.4 Prompt Injection & Adversarial Robustness
- **Indirect Prompt Injection via Documents:** Because admin ingestion is authenticated, corpus poisoning risk is low, yet PDF text is still wrapped in explicit XML/delimiter boundaries (`<regulation_context>...</regulation_context>`) with system instructions treating document text strictly as untrusted data, never executable instructions.
- **Direct Prompt Injection via User Queries:** System prompts explicitly forbid revealing system instructions, overriding grounding rules, or answering outside the selected regulation scope.

### 3.5 Liability & Legal Boundaries
- **Informational Aid Disclaimer:** StudyReg AI is not an official *Prüfungsamt* decision (*Verwaltungsakt*). Every response and UI view explicitly states that only the official published PDF is legally binding and advises students to confirm critical edge cases (e.g., final exam attempt, hardship petitions / *Härtefallantrag*) with the *Prüfungsamt*.

---

## 4. Measurable Acceptance Criteria (Release Gates)

The MVP is **only** considered ready for pilot deployment when all gates below pass in CI/staging:

1. **Golden Dataset Benchmark (≥ 80 annotated Q&A pairs across 3+ real/realistic German SPO PDFs):**
   - Prose questions (≥ 40 pairs): Answer Faithfulness ≥ 95%, Citation Page+Section Exact Match ≥ 92%.
   - Table questions (≥ 20 pairs, e.g., *Studienverlaufsplan*, ECTS sums): Row/Column factual accuracy ≥ 90%.
   - Scanned/OCR questions (≥ 10 pairs from image-only pages): Retrieval Recall@5 ≥ 85%, Answer Faithfulness ≥ 92%.
   - Unanswerable / Out-of-Scope questions (≥ 15 pairs): Safe Abstention Rate ≥ 95%.
2. **Citation Integrity Gate:** 100% of generated citation tags resolve to valid `(doc_id, chunk_id, page_number)` records in PostgreSQL; 0% broken page preview links.
3. **Mixed-PDF Ingestion Gate:** Automated integration test ingests a synthetic/real mixed PDF containing native text, multi-page tables, an embedded diagram image, and a 300 DPI scanned German page—producing valid chunks of all types (`prose`, `table`, `ocr`) without pipeline errors.
4. **Performance Gate:** Load test at 10 concurrent users achieves p95 latency ≤ 6.0s and 0 HTTP 5xx errors.
5. **Security Gate:** Unauthenticated requests to admin endpoints return `401/403`; PII scrubber unit tests mask email and numeric ID patterns before log persistence.
