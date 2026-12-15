# StudyReg AI — Phased Development Roadmap

**Document Status:** Draft v1.0  
**Delivery Strategy:** Incremental, evaluation-gated delivery—ship a reliable, citation-verified MVP before introducing agentic orchestration and multimodal VLM enhancements.  

---

## 1. Roadmap Overview

```mermaid
flowchart LR
    P0["Phase 0: Foundation & Golden Eval Set (Weeks 1-2)"] --> P1["Phase 1: MVP — Hybrid RAG & Multimodal Ingestion (Weeks 3-7)"]
    P1 --> P2["Phase 2: Multi-Regulation Reasoning & LangGraph (Weeks 8-12)"]
    P2 --> P3["Phase 3: VLM Diagrams, Bilingual UX & Enterprise Governance (Weeks 13-16)"]
```

---

## 2. Phase 0 — Foundation, Infrastructure & Evaluation Harness (Weeks 1–2)

**Objective:** Establish reproducible Dockerized infrastructure, PostgreSQL + `pgvector` schema, provider abstractions, and an annotated Golden Dataset before writing RAG prompts.

### Key Deliverables
1. **Project Skeleton, Config & Architecture Alignment:**
   - Python `src/` modular monolith backend skeleton (`FastAPI`, Pydantic Settings `.env` separation, health endpoints `/health/live` and `/health/ready`).
   - Architecture and documentation aligned to a separate **React + TypeScript + Vite + Tailwind CSS** frontend communicating with FastAPI over REST (no frontend source code or Node packages installed in Phase 0; Phase 1+ Docker Compose topology defined for `db`, `api`, and `frontend`).
2. **Database Schema & Migrations:**
   - Alembic migrations for core regulation, document version, page, section, paragraph, table, chunk, embedding (`Vector(384)`), and ingestion tracking tables on PostgreSQL 15 + `pgvector` 1.0.0.
3. **Provider Interfaces & Security Boundaries:**
   - Abstract Python protocols for `EmbeddingProvider` and `LLMClient` (`mock` offline test doubles; `local`/`eu_api` deferred), deterministic PII scrubber (`scrub_pii`), PII-safe logging filter, and outbound LLM PII boundary.
4. **Golden Evaluation Dataset v1:**
   - Collect 3–5 publicly available German university *Studien- und Prüfungsordnungen* (including scanned annexes, *Studienverlaufsplan* tables, and diagrams).
   - Curate **≥ 80 annotated Q&A pairs** tagged by category: `prose`, `table`, `ocr_scan`, `figure`, and `unanswerable` (out-of-scope).

### Exit Criteria
- FastAPI `/health/live` and `/health/ready` checks pass against PostgreSQL 15 + `pgvector` 1.0.0.
- Alembic initial schema migration applies cleanly on PostgreSQL 15 with least-privilege runtime/migration roles.
- Architecture docs (`PRD`, `REQUIREMENTS`, `SYSTEM_ARCHITECTURE`, `TECH_STACK`, `ROADMAP`) align cleanly on React + FastAPI without frontend code bloat in Phase 0.
- Golden Dataset v1 is versioned and automated evaluation harness validates against baseline/mock outputs.

---

## 3. Phase 1 — MVP: Reliable Single-Regulation Hybrid RAG (Weeks 3–7)

**Objective:** Deliver an end-to-end production-grade MVP capable of ingesting mixed/scanned German PDFs and answering student questions with deterministic, visually verifiable citations.

### Scope & Requirement Mapping (See Detailed Blueprints)
Phase 1 implementation follows a dependency-ordered sequence grounded in the backend blueprints ([SYSTEM_ARCHITECTURE.md](./SYSTEM_ARCHITECTURE.md), [API_DESIGN.md](./API_DESIGN.md), [INGESTION_DESIGN.md](./INGESTION_DESIGN.md), [RAG_PIPELINE_DESIGN.md](./RAG_PIPELINE_DESIGN.md), [SECURITY_DESIGN.md](./SECURITY_DESIGN.md)):

1. **Step 1 — Security, Config & Schema Completion:**
   - Centralize shared error/header sanitization under `studyreg.security`, add upload/CORS/admin-auth settings, and apply Phase 1 Alembic migration adding language-aware `tsvector` + GIN indexes, pgvector HNSW index (`chunk_embeddings`), `query_logs`, and `feedback` tables.
2. **Step 2 — Database Repositories & Storage Layer (`FR-ING-*`, `FR-RET-*`):**
   - Implement SQLAlchemy 2.x repositories (`RegulationRepository`, `DocumentRepository`, `ChunkRepository`, `IngestionJobRepository`, `TelemetryRepository`) and validated local PDF/page-PNG file storage using `validate_storage_key`.
3. **Step 3 — Ingestion Feasibility Benchmark & Pipeline (`FR-ING-01` to `FR-ING-06`, `FR-ING-08` to `FR-ING-10`):**
   - Run the **Docling Feasibility Gate** benchmark (peak RAM on 16 GB host, disk footprint inside 10 GB budget, per-page latency, and extraction/table accuracy on representative mixed German/English PDFs), preserving a complete **PyMuPDF (`fitz`) + Tesseract (`deu+eng`)** extractor fallback.
   - Implement temporary upload/scratch vs. permanent PDF & PNG promotion rules, explicit short per-stage transactions (`complete` vs. separate failure-recording commits), table-aware chunking (`structured_data` + `markdown_text` + repeated headers), figure caption/OCR indexing, and `IngestionJob` / `IngestionEvent` diagnostics + reverse-FK retry recovery.
4. **Step 4 — Embedding & LLM Provider Adapters:**
   - Implement CPU-first local multilingual E5 adapter (`intfloat/multilingual-e5-small`, applying `"query: "` / `"passage: "` prefixes inside `_embed_*_raw`) and local/EU-hosted LLM adapters enforcing `OutboundLLMRequest` PII scrubbing.
5. **Step 5 — Hybrid Retrieval Benchmark, Citation Verification & Services (`FR-RET-01` to `FR-RET-04`, `FR-GEN-01` to `FR-GEN-04`, `FR-CIT-01` to `FR-CIT-03`):**
   - Implement version-scoped hybrid dense (`pgvector`) + bilingual German/English lexical (`tsvector`) retrieval with RRF fusion, optional lightweight CPU reranking, sibling `section_id` expansion, `[C1..Cn]` verification, and pre/post abstention gates.
   - **Retrieval Index & Search Benchmark:** Reproducibly benchmark DE/EN `tsvector` + GIN expressions and `pgvector` HNSW parameters on the Golden Dataset (Recall@5, MRR, EN↔DE cross-lingual retrieval, `§`/table exact hits, and p95 latency) before marking Phase 1 retrieval complete.
6. **Step 6 — FastAPI Domain Endpoints & Auth/Rate Guards:**
   - Expose versioned `/api/v1` REST contracts (regulations, versions, documents, page PNG previews, query/citations, feedback, token-protected admin upload & job diagnostics).
7. **Step 7 — React Frontend & E2E Integration (`FR-UI-01` to `FR-UI-04`, `FR-ADM-01`, `NFR-*`):**
   - Build the separate **React + TypeScript + Vite + Tailwind CSS** frontend communicating with FastAPI exclusively over REST: student Q&A chat, program/version selector, clickable citation inspector, verbatim evidence excerpt drawer, PDF page preview viewer, persistent legal disclaimer, feedback controls, and admin upload/diagnostics view, backed by frontend unit/component tests and REST integration tests.

### Exit Criteria (MVP Release Gates)
- Golden Dataset Benchmark passes: Faithfulness ≥ 95%, Citation Match ≥ 92%, Retrieval Recall@5 ≥ 88%, Safe Abstention ≥ 95%.
- Mixed-PDF integration test (prose + multi-page table + diagram + 300 DPI German scan) passes end-to-end.
- 0% fabricated/unmapped citation IDs.
- p95 query latency ≤ 6.0s under 10 concurrent users.

---

## 4. Phase 2 — Multi-Regulation Reasoning, LangChain & LangGraph (Weeks 8–12)

**Objective:** Upgrade from single-document lookup to multi-document regulatory reasoning (*Rahmenprüfungsordnung + Fachprüfungsordnung + Änderungssatzungen*) using **LangChain** and **LangGraph**, plus operational observability.

### Scope & Requirement Mapping
- **LangGraph Agentic Orchestrator (`FR-RET-05`, `FR-RET-06`):**
  - Replace the linear MVP orchestrator with a stateful `StateGraph`:
    - *Intent & Version Classifier:* Detects ambiguous PO versions or multi-program questions and asks clarifying questions if needed.
    - *Cross-Reference Hopper:* Parses `§ X Abs. Y` / `Anlage Z` / `APO` pointers inside retrieved chunks and performs bounded secondary retrieval hops.
    - *Amendment Precedence Node:* Evaluates *Änderungssatzungen* and *Übergangsbestimmungen* by `effective_date` so newer amendments override superseded base clauses.
- **Visual & Worker Scalability (`FR-CIT-04`, `NFR-SCAL-01`):**
  - Store normalized bounding-box coordinates (`bbox`) during Docling/PyMuPDF/Tesseract extraction to draw highlighted overlays on cited PDF page previews.
  - Split async ingestion into a dedicated Docker `worker` container sharing the `api` codebase so heavy Docling/OCR runs never affect online query latency.
- **Admin Telemetry & Continuous Eval (`FR-ADM-02`):**
  - Add evaluation & feedback analytics dashboard views in React backed by FastAPI telemetry aggregations over `query_logs` and `feedback` (latency percentiles, abstention trends, downvoted queries, Golden Dataset CI regression tracking).

### Exit Criteria
- Multi-hop cross-reference test suite (25+ queries spanning APO + FPO + *Änderungssatzung*) achieves ≥ 90% answer accuracy and ≥ 94% citation precision.
- Bounding-box highlight rendering verified across native prose, table, and OCR citations.
- Golden Dataset regression suite integrated into CI/CD on every prompt or chunker change.

---

## 5. Phase 3 — Multimodal VLM Diagrams, Bilingual UX & Enterprise Auth (Weeks 13–16)

**Objective:** Close remaining multimodal and institutional gaps for full university-wide rollout.

### Scope & Requirement Mapping
- **Semantic Diagram/Flowchart Enrichment (`FR-ING-07`):**
  - Integrate an optional Vision-Language Model (VLM) pass during ingestion for detected non-table figures/flowcharts (e.g., thesis approval workflows, module prerequisite graphs) to generate structured node/edge descriptions reviewed in the Admin UI.
- **Full Bilingual DE/EN Support (`FR-GEN-04`):**
  - Bilingual UI toggle (German / English), domain-specific German-English academic glossary normalization (*Regelstudienzeit*, *Freiversuch*, *Prüfungsanspruch*), and side-by-side English explanation + original German citation excerpt.
- **Bilingual UX & University Identity Governance:**
  - Add React DE/EN language toggle with side-by-side English explanation and original German verbatim citations.
  - Replace static MVP admin token with University OIDC / Shibboleth SSO and RBAC (Student, Advisor, Admin).
  - Support self-hosted open-weight LLM deployment blueprint (vLLM / Ollama on university GPU nodes) for zero-external-egress compliance.

### Exit Criteria
- VLM diagram benchmark (15 flowchart/graph questions) achieves ≥ 88% accuracy.
- English-to-German cross-lingual evaluation slice achieves ≥ 90% faithfulness with original German citations preserved.
- Security audit & GDPR Data Protection Impact Assessment (DPIA) documentation completed for institutional sign-off.

---

## 6. Risk-Driven Prioritization Summary

1. **Why Ingestion Quality (OCR + Tables + Page Previews) is in Phase 1:** Even the smartest LangGraph agent fails if *Studienverlaufspläne* are scrambled or scanned *Anlagen* are blank. Data fidelity comes first.
2. **Why LangGraph Waits Until Phase 2:** Single-regulation MVP queries rarely need cyclic state machines; validating hybrid pgvector retrieval and strict citation verification first prevents debugging framework complexity and retrieval errors simultaneously.
3. **Why VLM Diagram Parsing Waits Until Phase 3:** Rendering the PDF page PNG in Phase 1 + indexing figure captions/OCR gives students immediate visual ground truth at zero VLM cost/latency risk, reserving VLM flowchart parsing for Phase 3 polish.
