# StudyReg AI — Product Requirements Document (PRD)

**Document Status:** Draft v1.0  
**Target Domain:** German Higher Education (*Studien- und Prüfungsordnungen* / Examination & Study Regulations)  
**Owner:** Product Management & AI Solutions Architecture  

---

## 1. Executive Summary & Product Vision

**StudyReg AI** is an industrial-grade, citation-first Retrieval-Augmented Generation (RAG) platform designed to help university students, academic advisors, and examination office staff obtain accurate, verifiable answers from official German university study and examination regulations (*Studien- und Prüfungsordnungen*, *Prüfungsordnungen*, *Modulhandbücher*, and *Änderungssatzungen*).

Unlike generic PDF chatbots, StudyReg AI treats regulatory documents as **semi-structured legal and academic artifacts**: every answer must be grounded in specific paragraphs (*§*), subsections (*Absätze*), tables (*Studienverlaufspläne*, *Modulübersichten*), or annexes (*Anlagen*), with traceable page numbers, bounding-box/page previews, and strict abstention when the source regulations do not cover a question.

---

## 2. Problem Statement

### 2.1 Context & Pain Points
German university study programs are governed by legally binding PDF documents—primarily *Allgemeine Prüfungsordnungen* (APO/RPO), *Fachspezifische Prüfungsordnungen* (FPO), *Studienordnungen* (SO), *Modulhandbücher*, and subsequent *Änderungssatzungen* (amendment bylaws). Students face severe friction when trying to answer routine yet high-stakes academic questions such as:
- *"How many ECTS do I need before registering my Bachelor's thesis?"*
- *"How many retake attempts (*Wiederholungsversuche*) do I have for a compulsory module, and what is the deadline?"*
- *"Which elective modules (*Wahlpflichtmodule*) can I take in the 4th semester according to the curriculum plan?"*
- *"What happens if I miss an exam due to illness (*Prüfungsunfähigkeit / Attestfrist*)?"*

### 2.2 Why Existing Solutions Fail
1. **Legalistic & Cross-Referenced Prose:** German regulations use dense legal language with nested cross-references (e.g., *"gemäß § 14 Abs. 2 Satz 3 in Verbindung mit § 8 Abs. 1"*). Keyword search (`Ctrl+F`) fails when students use colloquial terms (*"durchgefallen"*, *"Krankmeldung"*) instead of legal terminology (*"nicht bestanden"*, *"Rücktritt wegen Krankheit"*).
2. **Heterogeneous PDF Formats:** University PDFs are rarely clean, uniform text files. They combine:
   - Multi-column or complex legal layouts with headers/footers and marginalia.
   - **Dense academic tables** (curriculum schedules, ECTS breakdowns, grading scales, module catalogs) where naive text extractors scramble row/column relationships.
   - **Diagrams and flowcharts** (e.g., thesis approval workflows, prerequisite dependency graphs, specialization tracks) embedded as raster images or vector graphics.
   - **Scanned pages**—especially older regulations, signed *Amtliche Bekanntmachungen*, stamped annexes, or legacy amendment documents—that have no embedded text layer and require OCR.
3. **High Cost of Hallucination:** An inaccurate answer regarding exam deadlines, retake limits, or thesis eligibility can cause a student to lose an exam attempt (*endgültiges Nichtbestehen*) or delay graduation by a semester. Generic LLMs hallucinate plausible-sounding rules or conflate regulations from different universities.
4. **Support Bottlenecks:** *Studienberatung* (academic advising) and *Prüfungsämter* (examination offices) are overwhelmed by repetitive FAQ inquiries at the start of every semester and during exam registration windows.

### 2.3 Problem Summary Statement
> Students and university staff lack a trustworthy, fast, and accessible system to query complex, multimodal German study regulations (containing mixed prose, structured tables, diagrams, and scanned pages) and receive **verifiable, citation-backed answers** without misinterpreting legal cross-references or overlooking critical constraints.

---

## 3. Product Scope: MVP vs. Future Releases

To deliver reliable value early while avoiding premature complexity, StudyReg AI strictly separates **MVP (Phase 1)** from **Future Enhancements (Phases 2–3)**.

| Capability Area | MVP (Phase 1) | Future (Phases 2–3) |
| :--- | :--- | :--- |
| **Document Corpus** | Single-program or curated set of study regulations (uploaded by admin) | Multi-program, multi-cohort (*PO-Versionen* e.g., PO 2019 vs. PO 2023) & automatic amendment (*Änderungssatzung*) precedence |
| **PDF Ingestion** | Hybrid page-level routing: native text (PyMuPDF), layout/tables (Docling), OCR fallback (Tesseract DE/EN) | Dedicated VLM-assisted diagram/flowchart semantic extraction & automated incremental re-indexing |
| **Tables & Diagrams** | Tables extracted as structured Markdown/HTML + parent context; figures/diagrams indexed via surrounding captions + page image preview | Full structured parsing of prerequisite graphs and visual flowcharts into queryable descriptions |
| **Retrieval & Orchestration** | Deterministic Hybrid RAG (Dense Vector + PostgreSQL Full-Text Search + Reranking) | LangChain/LangGraph multi-step agentic orchestration (query decomposition, cross-reference following, PO-version filtering) |
| **Citation & Traceability** | Inline citations `[Doc, § X, S. Y]` + expandable verbatim excerpt + rendered PDF page preview | Bounding-box highlight overlays on the PDF page image + side-by-side comparison across regulation versions |
| **Language Support** | German regulations & German queries (best-effort English queries via bilingual embeddings/LLM) | Native bilingual DE/EN UI, query translation, and glossary mapping (e.g., *Regelstudienzeit* ↔ Standard Period of Study) |
| **User Interface** | React + TypeScript + Vite + Tailwind CSS SPA communicating with FastAPI over REST (Chat + Citation Inspector + Admin Upload & Ingestion Diagnostics) | Role-separated Portal views in the React application (Student Chat UI + Dedicated Admin Governance & Evaluation Dashboard) |
| **Access & Auth** | Basic admin protection for ingestion endpoint; anonymous/session-scoped student Q&A | University SSO / Shibboleth / OIDC integration & role-based access control |

---

## 4. Target Users & Personas

### Persona 1: Anna — Bachelor/Master Student (Primary End User)
- **Profile:** 3rd-semester *Informatik* (B.Sc.) student at a German university. Comfortable with chat interfaces, stressed during exam periods, often reads regulations on a laptop or mobile browser.
- **Goals:** Quickly confirm exact rules (retake limits, thesis prerequisites, elective rules) with proof she can trust.
- **Pain Points:** Does not understand legal cross-references across *Rahmenprüfungsordnung* and *Fachprüfungsordnung*; worried about relying on rumors from fellow students.

### Persona 2: Liam — International Student (Secondary End User)
- **Profile:** Enrolled in an English-taught Master's program (*Data Science*), whose legally binding *Prüfungsordnung* is published solely or primarily in German, sometimes with scanned German annexes.
- **Goals:** Ask questions in English (or simple German) and understand the exact official German rule along with the original German paragraph citation.
- **Pain Points:** Legal German compounds (*Prüfungsleistungsnachweis*, *Wiederholungsprüfungsfrist*) defeat standard translators and PDF search.

### Persona 3: Dr. Weber — Academic Advisor / *Prüfungsamt* Staff (Internal Power User & Reviewer)
- **Profile:** Member of the *Studienberatung* or *Prüfungsamt* responsible for answering student emails and ensuring students receive accurate guidance.
- **Goals:** Verify complex edge cases quickly, share exact paragraph citations with students, and reduce repetitive Tier-1 ticket volume.
- **Pain Points:** Manually flipping through 80-page PDFs and amendment bylaws (*Änderungssatzungen*) for every student inquiry.

### Persona 4: Lukas — System Administrator / Curriculum Data Steward (Operator)
- **Profile:** University IT / departmental coordinator responsible for uploading official PDFs, verifying OCR/table quality, and monitoring system health.
- **Goals:** Upload new regulations, validate that tables and scanned pages were ingested cleanly, and ensure outdated regulations do not leak into answers.

---

## 5. User Journeys

### Journey 1 (MVP): Student Verifies Exam Retake & Withdrawal Rules
1. **Entry:** Anna opens the StudyReg AI React web application in her browser and selects her study program / regulation set (e.g., *B.Sc. Informatik – PO 2022*).
2. **Query:** The frontend sends her question over REST to FastAPI: *"Wie oft darf ich eine Pflichtprüfung wiederholen und bis wann muss ich ein ärztliches Attest einreichen?"*
3. **Retrieval & Grounding:** The backend retrieves the relevant paragraphs covering *Wiederholung von Prüfungen* and *Versäumnis, Rücktritt, Täuschung*, including any tabular limits or footnotes.
4. **Response & Verification:** FastAPI returns a verified, structured answer separating the two sub-questions with structured citations (e.g., `[PO Informatik 2022, § 15 Abs. 2, S. 12]` and `[§ 18 Abs. 3, S. 15]`), which the React UI renders as clickable citation pills alongside thumbs-up/thumbs-down feedback controls.
5. **Traceability Check:** Anna clicks a citation card in the citation inspector panel; the frontend requests the verbatim extracted German excerpt and rendered PNG preview of page 12 or page 15 from controlled backend REST endpoints so she can verify the rule directly against the official PDF.
6. **Disclaimer:** A persistent banner in the UI reminds her that the output is an informational aid and only the official PDF in the *Amtliche Bekanntmachungen* is legally binding.

> **Frontend vs. Backend Responsibility (MVP):** The standalone React (`TypeScript` + `Vite` + `Tailwind CSS`) client handles presentation, user input, citation inspection UI, PDF preview rendering, legal disclaimers, feedback submission, and admin upload/diagnostics forms. It communicates exclusively with the FastAPI backend via typed REST API contracts (planned for Phase 1) and never accesses PostgreSQL, internal storage, or model providers directly.

### Journey 2 (MVP): Student Queries Tabular Curriculum Data
1. **Query:** Anna asks: *"Welche Module und wie viele ECTS sind im 3. Semester laut Studienverlaufsplan vorgesehen?"*
2. **Table Retrieval:** Because the ingestion pipeline preserved the *Studienverlaufsplan* table in structured Markdown/HTML (linking row headers, semester columns, and ECTS values), hybrid retrieval fetches the complete table chunk rather than a fragmented text line.
3. **Response:** StudyReg AI presents a clean Markdown table listing the 3rd-semester modules, SWS/ECTS, and exam types, citing the exact *Anlage* page and showing the rendered page preview of the table.

### Journey 3 (MVP): Handling Missing or Out-of-Scope Information (Safe Abstention)
1. **Query:** Anna asks: *"Wann genau findet die Klausur für Algorithmische Geometrie im kommenden Sommersemester statt?"* (exam dates are published in the exam schedule/HISinOne, not the study regulation).
2. **Abstention:** Retrieval scores fall below the grounding threshold or retrieved passages lack specific dates.
3. **Response:** StudyReg AI explicitly states: *"In den hinterlegten Studien- und Prüfungsordnungen sind keine konkreten Klausurtermine für das kommende Sommersemester enthalten. Bitte prüfen Sie das Prüfungsportal oder wenden Sie sich an das Prüfungsamt."* No date is guessed or fabricated.

### Journey 4 (MVP): Admin Ingests a Mixed & Partially Scanned Regulation PDF
1. **Upload:** Lukas navigates to the Admin Ingestion view, enters metadata (University, Program, Regulation Type, Version/Effective Date), and uploads a 65-page PDF whose first 55 pages are native digital text and last 10 pages are scanned *Anlagen* with stamped signature pages and tables.
2. **Automated Processing:** The ingestion pipeline inspects each page: native pages use layout/table-aware extraction (PyMuPDF + Docling); low-text/image-only pages trigger Tesseract OCR (`deu+eng`) with image preprocessing.
3. **Quality Report:** Upon completion, Lukas receives an ingestion summary showing total pages, pages processed via native text vs. OCR, extracted tables count, low-confidence OCR warnings (if any), and total indexed chunks.
4. **Spot Check:** Lukas tests a sample query targeting a rule located inside the scanned *Anlage* to confirm retrieval and page preview rendering work end-to-end.

### Journey 5 (Future — Phase 2): Multi-Document Amendment & Cross-Reference Resolution
1. **Query:** A student under *PO 2019* asks whether a new thesis deadline from the *2. Änderungssatzung (2023)* applies to them.
2. **LangGraph Orchestration:** A stateful LangGraph workflow decomposes the query, checks applicability/transitional provisions (*Übergangsbestimmungen*), resolves the *lex posterior* amendment against the base *PO 2019*, follows referenced *§* numbers from the *Rahmenprüfungsordnung*, and synthesizes a version-aware answer citing both the base regulation and the amending clause.

---

## 6. Product Principles & Non-Negotiable Constraints

1. **Traceability Over Fluency:** Every factual claim about a rule, deadline, credit count, or exception must map to an identifiable chunk, document title, section (`§`/`Anlage`), and page number. Uncited claims are treated as defects.
2. **Abstention Over Fabrication:** Saying *"Not found in the provided regulations"* is always superior to guessing or extrapolating from general knowledge.
3. **Layout Fidelity:** Never assume a PDF page is pure selectable text. Tables, scanned pages, and visual diagrams are first-class citizens in ingestion and retrieval.
4. **Deterministic MVP Core:** Keep the MVP architecture simple, inspectable, and debuggable; introduce LangChain/LangGraph only when multi-step routing and amendment reasoning justify the added abstraction.
5. **Privacy & Legal Guardrails:** Do not collect unnecessary student PII; clearly distinguish informational RAG assistance from formal legal advice by the *Prüfungsamt*.

---

## 7. High-Level Success Metrics (KPIs)

| Metric | MVP Target | Phase 2 Target | Measurement Method |
| :--- | :--- | :--- | :--- |
| **Answer Faithfulness (Groundedness)** | ≥ 95% of claims supported by retrieved context | ≥ 98% | Automated LLM-as-judge + human audit on Golden Dataset |
| **Citation Precision** | ≥ 92% exact document + page + section match | ≥ 96% | Automated verification against Golden Q&A ground truth |
| **Retrieval Recall@5** | ≥ 88% on mixed prose + table + OCR queries | ≥ 93% | Offline eval benchmark across 100+ annotated queries |
| **Safe Abstention Accuracy** | ≥ 95% refusal on unanswerable/out-of-scope queries | ≥ 98% | Adversarial unanswerable test set (25+ questions) |
| **End-to-End Query Latency (p95)** | ≤ 6.0 seconds (streaming first token ≤ 1.8s) | ≤ 4.5 seconds | API telemetry logs |
| **OCR Character Error Rate (Scanned Pages)** | ≤ 5% on clean 300 DPI German scans | ≤ 3% | Benchmark against manually transcribed scanned pages |
