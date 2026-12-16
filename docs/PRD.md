# StudyReg AI — Product Requirements Document (PRD)

**Document Status:** Revised v2.0 (Phase 1C Multi-Program Platform Architecture)

**Target Domain:** German Higher Education (*Studien- und Prüfungsordnungen* / Examination & Study Regulations)

**Owner:** Product Management & AI Solutions Architecture

---

## 1. Executive Summary & Product Vision

**StudyReg AI** is a modular, scalable, multi-program, citation-first Retrieval-Augmented Generation (RAG) university platform designed to help students, faculty/lecturers, program coordinators, and platform administrators obtain accurate, verifiable answers from official study and examination regulations (*Studien- und Prüfungsordnungen*, *Allgemeine/Rahmenprüfungsordnungen*, *Modulhandbücher*, and *Änderungssatzungen*).

Unlike generic PDF chatbots or single-degree prototypes, StudyReg AI treats regulations as **versioned, multi-program legal and academic artifacts**:
- **First-Class Multi-Program Support (`StudyProgram`):** Programs such as **MPMD**, **MBS**, or any new degree program are managed as ordinary database records linked to regulations through many-to-many applicability (`program_specific`, `shared`, and `institution_wide`)—never hardcoded in application logic.
- **Role-Based & Program-Scoped Governance:** Separates authentication (configurable OIDC/OAuth2 `IdentityProvider`) from authorization (`Student`, `Faculty / Lecturer`, `Program Coordinator`, `Platform Administrator`) and supports users belonging to multiple programs simultaneously.
- **Modular Ports & Adapters Core:** AI providers (`EmbeddingProvider`, `LLMClient`), semantic answer caching (`SemanticCacheProvider` with optional RedisVL + `NoOpSemanticCache`), document parsers (`Docling` benchmark-gated vs. `PyMuPDF + Tesseract` fallback), retrieval/reranking, identity verification, and object storage (`LocalDocumentStorage` vs. future S3-compatible storage) are cleanly injected via configuration.
- **Strict Grounding & Abstention:** Every answer maps to specific paragraphs (`§`), subsections (`Absätze`), tables (*Studienverlaufspläne*), or annexes (*Anlagen*), with traceable page numbers, verbatim evidence excerpts, controlled page previews, and explicit abstention when evidence is missing.

---

## 2. Problem Statement

### 2.1 Context & Pain Points
Universities operate dozens of overlapping degree programs, each governed by general institutional bylaws (*Allgemeine/Rahmenprüfungsordnungen* — APO/RPO), shared faculty module handbooks, program-specific examination rules (*Fachspezifische Prüfungsordnungen* — FPO/SO), and dated amendment bylaws (*Änderungssatzungen*). Students, lecturers, and coordinators struggle to answer high-stakes questions such as:
- *"How many ECTS do I need before registering my thesis under my program's current cohort?"*
- *"Which rules in the institution-wide Rahmenprüfungsordnung override or supplement my program's examination rules?"*
- *"How many retake attempts (*Wiederholungsversuche*) apply to a compulsory module, and what is the medical withdrawal deadline (*Attestfrist*)?"*

### 2.2 Why Naive Chatbots & Single-Program Prototypes Fail
1. **Hardcoded Single-Program Assumptions:** Early prototypes tied to one program (e.g., MPMD) force code changes or separate deployments to support additional programs like MBS, duplicate shared university-wide bylaws, and risk leaking rules across unrelated degrees.
2. **Legalistic & Cross-Referenced Prose:** Colloquial student phrasing (*"durchgefallen"*, *"Krankmeldung"*) misses legal terminology (*"nicht bestanden"*, *"Rücktritt wegen Krankheit"*) and cross-references across APO + FPO + *Änderungssatzungen*.
3. **Heterogeneous PDF Formats:** University PDFs combine multi-column layouts, dense curriculum tables (*Studienverlaufspläne*), embedded workflow diagrams, and scanned signed *Anlagen* requiring OCR.
4. **High Cost of Hallucination & Leakage:** Misstating retake limits, leaking draft/internal policies to unauthorized users, or returning stale cached answers after a regulation amendment creates academic and legal risk.
5. **Latency & Cost at Institutional Scale:** Re-running expensive LLM generations on identical recurring student FAQs degrades p95 latency and increases token costs unless handled safely via scope-aware semantic caching.

### 2.3 Problem Summary Statement
> Universities require a modular, multi-program, access-controlled AI platform to ingest heterogeneous study regulations and deliver **fast, verifiable, program-scoped, and citation-backed answers** across students, faculty, and coordinators—while keeping providers interchangeable, costs bounded via safe semantic caching, and architecture ready to scale horizontally.

---

## 3. Product Scope: Staged Platform Capabilities

| Capability Area | Core Foundation & MVP RAG (Phase 1) | Multi-Program, Auth, Cache & LangGraph (Phase 1D–2) | Scale & Multimodal Governance (Phase 3 / Stage 2–3) |
| :--- | :--- | :--- | :--- |
| **Program Model** | Canonical `Regulation` + `RegulationVersion` + `SourceDocument` schema | First-class `StudyProgram` + M:N `ProgramRegulationApplicability` (`program_specific`, `shared`, `institution_wide`); zero hardcoded program logic | Cross-institution federation & multi-cohort self-service program onboarding |
| **PDF Ingestion** | Page-level triage (`native_text`/`ocr`/`mixed`), PyMuPDF fallback + gated Docling, Tesseract `deu+eng`, lease-fenced worker, immutable preview generations | Coordinator-scoped upload/reingest for assigned programs, shared S3-compatible `DocumentStorage` option, instant corpus-fingerprint cache invalidation | VLM-assisted diagram/flowchart semantic extraction & horizontal OCR worker scaling |
| **Retrieval & Caching** | Hybrid BM25 (`LexicalBM25RetrieverProvider`) + `pgvector` `Vector(384)` + RRF + Multilingual Cross-Encoder Reranker (`NoOpSemanticCache` port) | Program-aware SQL applicability & visibility filtering; optional Redis Stack + RedisVL `SemanticCache` (scoped by program, access, language, corpus/model/prompt versions); LangGraph multi-hop cross-refs | Dedicated reranker CPU/latency retuning, read-replica scaling, bounding-box citation highlights |
| **Auth & Roles** | Fail-closed `ADMIN_API_TOKEN` bootstrap protection on `POST /api/v1/admin/documents/upload` (existing baseline) | Configurable OIDC/OAuth2 `IdentityProvider`; multi-program `UserProgramMembership`; RBAC (`Student`, `Faculty / Lecturer`, `Program Coordinator`, `Platform Administrator`); worker service auth & audit logs | Institutional SSO (Shibboleth-OIDC / Entra ID / Keycloak) federation & DPIA sign-off |
| **User Interface** | React + TypeScript + Vite + Tailwind CSS SPA communicating over typed FastAPI REST (program selector, chat, citation & PNG preview inspector, disclaimer) | Program switcher scoped to user memberships, coordinator program/document diagnostics & upload workspace, bilingual DE/EN UI toggle | Admin telemetry, cache hit-rate & Golden Eval analytics dashboard, visual bbox overlays |

---

## 4. Target Users & Personas

### Persona 1: Anna — Degree Student (Multi-Program / Dual-Enrollment Capable)
- **Profile:** Enrolled in a specific degree program (e.g., MPMD or MBS, or taking courses across two programs).
- **Goals:** Select her active program and immediately get accurate, citation-backed rules from both her program's FPO and applicable institution-wide APO without manually cross-checking PDFs.
- **Pain Points:** Confused whether university-wide or program-specific clauses govern her question; cannot risk relying on another degree's rules.

### Persona 2: Liam — International Student
- **Profile:** Studying in an English-taught or bilingual program whose binding rules mix English handbooks with German *Amtliche Bekanntmachungen*.
- **Goals:** Ask questions in English and receive clear English answers backed by the authoritative verbatim German/English paragraph citations and page previews.

### Persona 3: Prof. Dr. Weber — Faculty / Lecturer & Examination Committee Member
- **Profile:** Teaches modules spanning multiple programs (`shared` handbooks) and serves on an examination board.
- **Goals:** Verify grading, coursework (*Prüfungsvorleistungen*), and internal faculty guidance without seeing administrative platform controls or altering documents.

### Persona 4: Katrin — Program Coordinator (Departmental Data Steward)
- **Profile:** Coordinates one or more assigned `StudyProgram`s (e.g., MPMD, or both MPMD and a related certificate).
- **Goals:** Upload new regulation PDFs, link shared module handbooks to her assigned programs, review OCR warnings, trigger re-ingestion, and activate new regulation versions—without access to unrelated programs or platform-wide infrastructure settings.

### Persona 5: Lukas — Platform Administrator (IT & Governance Operator)
- **Profile:** University IT/platform engineer operating the platform across all faculties.
- **Goals:** Provision new `StudyProgram` records cleanly with zero code changes, manage institution-wide bylaws, assign `Program Coordinator` memberships, monitor cache/worker/DB health, and run backups/reconciliation.

---

## 5. User Journeys

### Journey 1: Student Asks a Program-Scoped Question (With Optional Semantic Cache)
1. **Sign-In & Program Selection:** Anna signs in via the configured OIDC `IdentityProvider` (**login-required default** for the initial pilot; anonymous access to `public` documents is disabled unless explicitly enabled by institutional configuration). React loads only the `StudyProgram`s she is authorized to view and sets her selected `study_program_id`.
2. **Query Submission:** She asks: *"How many retake attempts do I have for a compulsory module, and when is the medical certificate due?"*
3. **Authorization & Scope Resolution:** FastAPI authenticates her principal, checks `UserProgramMembership` and visibility permissions, derives the deterministic effective `corpus_fingerprint` over `study_programs.corpus_fingerprint` and `institutions.corpus_fingerprint` alongside `effective_corpus_scope` (combining program-specific FPO + linked `shared` handbooks + matching-institution `institution_wide` APO), scrubs any transient PII before telemetry/external LLM calls, and embeds the query once (`384`-dim E5).
4. **Scoped Semantic Cache Lookup (Optional Redis):** `SemanticCacheProvider` checks RedisVL using cosine similarity + strict metadata filters (`program_id`, `permission_scope_hash`, `language`, `corpus_fingerprint`, `embedding_model`, `llm_model`, `prompt_version`).
   - On a **validated hit**, FastAPI verifies citation access and streams the cached answer and verbatim citations immediately (`< 50 ms` retrieval+gen overhead).
   - On a **miss, bypass, or Redis outage (fail-open)**, FastAPI executes program-scoped hybrid retrieval (independent **BM25 lexical search** + **`pgvector` vector search** merged via **RRF** and re-ranked via a **multilingual cross-encoder**, falling back strictly to fused RRF rankings on reranker unavailability), `LLMClient` generation, deterministic `[Cx]` citation verification, and—if non-sensitive and verified—writes back to the cache.
5. **Inspection & Disclaimer:** Anna clicks citation pills to view verbatim excerpts and rendered PNG page previews via controlled backend endpoints alongside the persistent legal disclaimer.

### Journey 2: Onboarding a New Program (e.g., MBS After MPMD) With Zero Code Changes
1. **Program Creation:** Lukas (Platform Administrator) ensures the target `Institution` record exists and creates the new `StudyProgram` record (`institution_id=...`, `program_code="MBS"`, `degree_type=...`) via `POST /api/v1/admin/programs`.
2. **Applicability Linkage:** The institution's existing `institution_wide` APO applies automatically without redundant join links; Lukas links any `shared` module handbook via `ProgramRegulationApplicability`, and assigns Katrin as `Program Coordinator` for `MBS`.
3. **Document Ingestion:** Katrin uploads MBS's new `FPO` PDF and creates its `RegulationVersion`. The asynchronous worker parses prose/tables/OCR scans and commits Transaction C together with MBS's updated `study_programs.corpus_fingerprint`.
4. **Immediate Availability:** MBS immediately appears in the React UI and Q&A endpoints—zero code edits, zero redeployments.

### Journey 3: Coordinator Uploads Mixed/Scanned PDF & Invalidates Stale Cache
1. Katrin uploads a 65-page regulation PDF (55 digital pages + 10 scanned *Anlagen*) scoped to her assigned program.
2. FastAPI validates authorization for that program, stages/promotes the PDF safely, and commits Transaction A (`SourceDocument` + `IngestionJob`).
3. When the worker finishes Transaction C (or Katrin activates the new `RegulationVersion`), the affected `study_programs.corpus_fingerprint` (or `institutions.corpus_fingerprint` for `institution_wide` rules) updates in the same PostgreSQL transaction so old cache entries become immediately unreachable (with post-commit best-effort Redis cleanup).

### Journey 4: Safe Abstention & Non-Cached Sensitive Questions
1. A student asks *"My Matrikelnummer is 123456 and my email is a@b.de—can I take an exam on July 12?"*
2. PII scrubber masks personal identifiers before telemetry or external `eu_api` LLM calls; cache storage is **bypassed** because the prompt contains PII/sensitive context (`is_cacheable = False`), and retrieval abstains cleanly if exam calendar dates are absent from official regulations.

---

## 6. Product Principles & Non-Negotiable Constraints

1. **Zero Hardcoded Programs:** MPMD, MBS, and future programs are strictly data records (`StudyProgram`) and applicability links (`ProgramRegulationApplicability`).
2. **Traceability & Strict Abstention:** Every factual claim must map to retrieved DB provenance (`[Cx] → chunk_id → page_number`), with safe abstention over speculation.
3. **Clean Separation of AuthN, AuthZ, and Caching:** Cache hits never bypass authentication, program membership checks, document visibility rules, or citation verification.
4. **Fail-Open Cache, Fail-Closed Security:** Redis failure degrades transparently to PostgreSQL RAG; auth misconfiguration or unauthorized program requests fail closed (`401`/`403`/`503`).
5. **Pragmatic Scalability Without Bloat:** Keep a modular monolith with PostgreSQL as the single source of truth; introduce RedisVL caching, S3 storage, and PgBouncer progressively rather than jumping to Kubernetes or microservices prematurely.
6. **GDPR/DSGVO Data Residency:** Minimize stored student data, scrub PII before logs/telemetry/external LLM calls, and support EU-hosted or self-hosted models.

---

## 7. High-Level Success Metrics (KPIs)

| Metric | MVP / Baseline Target | Multi-Program & Cache Target | Measurement Method |
| :--- | :--- | :--- | :--- |
| **Answer Faithfulness (Groundedness)** | ≥ 95% claims supported | ≥ 97% | Automated eval + human audit on Golden Dataset |
| **Citation Precision** | ≥ 92% doc + page + section match | ≥ 95% | Deterministic `[Cx]` verification + Golden Q&A suite |
| **Cross-Program Isolation** | 100% zero leakage | **100% zero leakage** | Adversarial multi-program & cache-poisoning tests |
| **Safe Abstention Accuracy** | ≥ 95% on unanswerable queries | ≥ 98% | Adversarial unanswerable test set (25+ questions) |
| **End-to-End Query Latency (p95)** | ≤ 6.0s (cache miss / NoOp) | ≤ 4.5s uncached; **≤ 250 ms** semantic cache hit | Telemetry + cache latency metrics |
| **Semantic Cache False-Hit Rate** | N/A (`NoOpSemanticCache`) | **< 1% semantic mismatch** on Golden Paraphrase Set | Annotated near-duplicate & subtle-modifier eval pairs |
| **OCR Character Error Rate** | ≤ 5% on clean 300 DPI German scans | ≤ 3% | Benchmark against transcribed scanned pages |
