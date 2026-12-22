# StudyReg AI — Phase 2A Implementation Report

**Milestone:** Phase 2A — Production Document Ingestion & Real RAG Activation
**Repository Root:** `C:\Users\avyay\Documents\code folder\StudyReg AI`
**Branch:** `main`
**Report Date:** 2026-12-22

---

## A. Executive Summary

- **Phase Objective & Scope:** Activate real German and English university regulation PDF ingestion end-to-end across PDF parsing, native text & table extraction, OCR fallback, structural reconstruction, chunking, embedding, PostgreSQL persistence, 150 DPI PNG page preview generation, and frontend document-status polling, while preserving all existing provider ports, authorization boundaries, transaction boundaries, and storage safeguards.
- **What Was Implemented:**
  - Added lightweight, permissively licensed PDF/OCR dependencies (`pdfplumber`, `pypdfium2`, `pytesseract`, `pillow`) to `pyproject.toml`.
  - Implemented `PdfPlumberTesseractParser` (`src/studyreg/providers/document_parser/pdfplumber_tesseract.py`) behind `DocumentParserProvider` and registered it in `create_document_parser_provider()` (`src/studyreg/providers/document_parser/factory.py`).
  - Added `PARSER_PROVIDER`, `OCR_MODE`, and `TESSERACT_CMD` settings with production mock-provider safeguards in `src/studyreg/config/settings.py`.
  - Implemented `IngestionDocumentProcessor` and `create_ingestion_processor()` (`src/studyreg/worker/processor.py`) for Flow A (`initial_ingestion`), Flow B (`reingestion`), and Flow C (`preview_repair`), plus a `session.flush()` fix in `SingleJobExecutor._run_transaction_c()` (`src/studyreg/worker/executor.py`).
  - Added automatic `3000ms` polling for `pending`/`processing` documents and a manual `Refresh` button in `frontend/src/pages/ProgramsPage.tsx`.
  - Added German/English native and scanned OCR PDF fixtures (`tests/fixtures/`), unit tests (`tests/unit/test_pdfplumber_tesseract_parser.py`), and PostgreSQL E2E tests (`tests/integration/test_phase2a_real_ingestion_e2e_postgres.py`).
  - Updated `docs/TECH_STACK.md` and `docs/ROADMAP.md`.
- **Current Operational Status:** All backend unit tests (`526 passed`), PostgreSQL integration tests (`56 passed`), Ruff lint/format checks, `pip check`, `alembic check`, and frontend checks (`19 passed`, `tsc --noEmit`, ESLint `0` errors, `vite build`) pass.
- **Known Limitations:** Automated tests exercise `MockEmbeddingProvider` and `MockAnswerGenerationProvider` rather than live local transformer weights (`intfloat/multilingual-e5-small`), which remain lazy/CPU-first (`local_files_only=True`) and un-downloaded in `.venv`.

---

## B. Architecture

### 1. PDF Parser & Provider Architecture
- **Port (`src/studyreg/providers/document_parser/base.py`):** `DocumentParserProvider` defines `provider_name`, `provider_version`, `capabilities`, and `extract(source_path, extraction_configuration) -> DocumentExtractionResult`.
- **Factory (`src/studyreg/providers/document_parser/factory.py`):** `create_document_parser_provider(provider_name, *, app_environment, tesseract_cmd)` instantiates `PdfPlumberTesseractParser` for `"pdfplumber_tesseract"` / `"pdfplumber"`, allows `MockDocumentParserProvider` only in `app_environment == "test"`, and fails closed otherwise (`MOCK_FORBIDDEN_IN_ENVIRONMENT`, `PROVIDER_NOT_IMPLEMENTED`).
- **Implementation (`src/studyreg/providers/document_parser/pdfplumber_tesseract.py`):** `PdfPlumberTesseractParser` validates file existence/extension (`UnsupportedFileError`), handles encrypted PDFs (`PasswordProtectedPDFError`), zero-page PDFs (`EmptyDocumentError`), and syntax/IO errors (`CorruptedPDFError`), and validates output via `validate_document_extraction_result()`.

### 2. Native PDF Text Extraction & Table Extraction
- Opens source PDFs via `pdfplumber.open(source_path)` and extracts tables per page via `page.find_tables()` -> `ExtractedTable` with `TableCell` rows, `header_rows=(0,)`, clamped `PDF_POINTS_TOP_LEFT` `BoundingBox` coordinates, Markdown serialization (`_table_markdown()`), and a linked `ContentBlock(block_type=ContentBlockType.TABLE_REFERENCE)`.
- Extracts non-table words via `page.extract_words(..., use_text_flow=True, extra_attrs=["size", "fontname"])`, groups words into lines and semantic blocks, and classifies blocks via `_classify_block_type()` into `TITLE`, `HEADING` (matching German/English legal patterns such as `§ X`, `Teil`, `Kapitel`, `Abschnitt`, `Anlage`, `Modul`, `Section`, `Chapter`, `Article`, `Appendix`, `Part`, or font-size/boldness heuristics), `LIST_ITEM`, or `PARAGRAPH`.
- Assigns unique monotonic `reading_order_index` values across all `content_blocks` and `tables` on each page.

### 3. OCR Fallback & Tesseract Integration
- When `ocr_mode == "always"` or (`ocr_mode == "auto"` and native non-whitespace characters `< 50` with no tables/blocks), `_run_ocr_on_page()` renders the page at `300` DPI via `pypdfium2.PdfDocument` and invokes `pytesseract.image_to_data(..., output_type=Output.DICT)` using `_resolve_tesseract_cmd()` (checking `TESSERACT_CMD`, `PATH`, and `C:\Program Files\Tesseract-OCR\tesseract.exe`).
- Language codes `("de", "en")` map to Tesseract's `deu+eng` traineddata. OCR words are grouped by `(block_num, par_num, line_num)`, scaled back to PDF points (`72.0 / ocr_dpi`), and recorded with `ExtractionMethod.OCR`, `ocr_used=True`, and mean `ocr_confidence`.

### 4. Page Preview Generation & Document Processing (`src/studyreg/worker/processor.py`)
- `IngestionDocumentProcessor` implements `DocumentProcessor` and is constructed via `create_ingestion_processor(settings)`:
  - **Pre-flight:** Verifies permanent PDF existence and SHA-256 checksum via `LocalDocumentStorage.verify_permanent_file()`.
  - **Flow A (`INITIAL_INGESTION`) & Flow B (`REINGESTION`):** Runs `DocumentExtractionService(self._parser).extract(...)` -> `reconstruct_document(extraction)` (`src/studyreg/ingestion/reconstruction.py`) -> `chunk_reconstructed_document(...)` (`src/studyreg/ingestion/chunking.py`) -> `self._embedding.embed_documents(...)` -> `_render_and_promote_previews()` (`150` DPI PNG rendering via `_render_pdf_page_png()`, staged via `storage.stage_page_preview()` and promoted to `DATA_DIR/pages/{source_document_id}/generations/{job_id}/page_{p:04d}.png` via `storage.promote_staged_page_preview()`).
  - **Flow C (`PREVIEW_REPAIR`):** Skips extraction/chunking/embedding and regenerates & promotes `150` DPI PNG previews for `expected_page_count` pages.

### 5. Persistence, Transaction Boundaries & Transaction C Fix
- **Transaction Boundaries (`src/studyreg/worker/executor.py`):**
  - Transaction B claims the job (`status='processing'`, lease + heartbeat) and validates preconditions.
  - Off-transaction: `IngestionDocumentProcessor.process()` executes parsing, OCR, reconstruction, chunking, embedding, and preview promotion with zero open DB locks.
  - Transaction C (`_run_transaction_c()`): fences via `complete_job()`, inserts `DocumentPage` rows (`_insert_page_records()`), inserts `Section`, `Paragraph`, `Table`, `Chunk`, `ChunkElement`, and `ChunkEmbedding` rows via `DerivedContentRepository.insert()` (`src/studyreg/repositories/derived_content.py`), and updates `SourceDocument` committed pointers (`active_ingestion_job_id`, `last_committed_status`, `active_preview_generation`, `processing_status`) and program `corpus_fingerprint`.
- **Transaction C Fix:** Added `session.flush()` immediately after `self._insert_page_records(...)` in both `INITIAL_INGESTION` and `REINGESTION` branches of `SingleJobExecutor._run_transaction_c()` (`src/studyreg/worker/executor.py`). Because `create_session_factory()` configures `autoflush=False`, `DerivedContentRepository.insert()` previously queried `DocumentPage` before those newly added rows were flushed, raising `ValueError("Paragraph page is missing from persisted DocumentPage records.")`.

### 6. Frontend Document-Processing Status Polling (`frontend/src/pages/ProgramsPage.tsx`)
- Automatically polls `apiClient.getDocumentStatus(selectedProgramId, docStatus.document_id)` every `3000ms` while `docStatus.processing_status` is `"pending"` or `"processing"`, stops on terminal states (`completed`, `partial`, `degraded`, `failed`) or unmount, and provides a manual `Refresh` button.

---

## C. Dependencies and Configuration

### Added Dependencies (`pyproject.toml`)
| Package | Version Constraint | License | Purpose |
| :--- | :--- | :--- | :--- |
| `pdfplumber` | `>=0.11.0,<1.0.0` | MIT | Native PDF text, word bounding boxes, and table extraction |
| `pypdfium2` | `>=4.30.0,<6.0.0` | Apache-2.0 / BSD-3-Clause | 150 DPI PNG preview rendering & 300 DPI OCR rasterization |
| `pytesseract` | `>=0.3.13,<1.0.0` | Apache-2.0 | Python wrapper for Tesseract OCR CLI |
| `pillow` | `>=10.0.0,<14.0.0` | HPND / MIT-CMU | In-memory PNG encoding and image handling |

### Configuration Options (`src/studyreg/config/settings.py`)
- `PARSER_PROVIDER`: `Literal["mock", "pdfplumber_tesseract", "pdfplumber"] = "pdfplumber_tesseract"`
- `OCR_MODE`: `Literal["never", "auto", "always"] = "auto"`
- `TESSERACT_CMD`: `str | None = None`
- **Production Safeguard:** `_validate_provider_settings()` raises `ValueError` if `APP_ENV == "production"` and `PARSER_PROVIDER == "mock"` (alongside `EMBEDDING_PROVIDER`, `LLM_PROVIDER`, `RERANKER_PROVIDER`).

### External System Requirements
- **Tesseract OCR binary** (`tesseract.exe` / `tesseract`) with **`deu`** and **`eng`** language traineddata installed on the host (verified on this host at `C:\Program Files\Tesseract-OCR\tesseract.exe` with `deu`, `eng`, `osd`).
- **PostgreSQL 15 + `pgvector`** for persistence and hybrid retrieval.

---

## D. Data Flow

```mermaid
flowchart TD
    A["Coordinator/Admin PDF Upload (POST /api/v1/admin/documents/upload)"] --> B["UploadStaging + Permanent PDF Storage + Tx A (SourceDocument=pending, IngestionJob=pending)"]
    B --> C["Worker Keyset Poll + SentinelFileLock + Tx B (IngestionJob=processing)"]
    C --> D["PdfPlumberTesseractParser: Native Text & Table Extraction"]
    D --> E{"Native chars < 50 & auto OCR?"}
    E -- Yes --> F["pypdfium2 300 DPI + Tesseract (deu+eng) OCR"]
    E -- No --> G["Keep Native Blocks & Tables"]
    F --> H["reconstruct_document() -> chunk_reconstructed_document()"]
    G --> H
    H --> I["EmbeddingProvider.embed_documents() + pypdfium2 150 DPI PNG Previews"]
    I --> J["Tx C: flush DocumentPage -> DerivedContentRepository.insert() -> Commit SourceDocument=completed"]
    J --> K["React ProgramsPage Polling (GET /api/v1/programs/{id}/documents/{doc_id}/status)"]
    K --> L["Bilingual Q&A Retrieval & Citations (POST /api/v1/programs/{id}/qa)"]
```

---

## E. Testing and Verification

All checks below were executed and observed after the final edits:

- **Ruff lint (`ruff check src tests`):** Passed (`All checks passed!`).
- **Ruff format (`ruff format --check src tests`):** Passed (`211 files already formatted`).
- **Dependency integrity (`pip check`):** Passed (`No broken requirements found.`).
- **Migration head check (`alembic check`):** Passed (`No new upgrade operations detected.`).
- **Backend unit tests (`pytest tests/unit/ -q`):** **526 passed** in `35.89s`, including all `6` tests in `tests/unit/test_pdfplumber_tesseract_parser.py` covering:
  - `create_document_parser_provider("pdfplumber_tesseract", app_environment="production")` and blocking `"mock"` in production.
  - German native PDF (`tests/fixtures/de_regulation_sample.pdf`) headings, paragraphs, umlauts/`§`, and Markdown table extraction.
  - English native PDF (`tests/fixtures/en_regulation_sample.pdf`) sections, paragraphs, and table extraction.
  - Scanned German PDF (`tests/fixtures/de_scanned_ocr_sample.pdf`) OCR via Tesseract (`deu+eng`).
  - Missing/corrupted PDF typed exceptions (`UnsupportedFileError`, `CorruptedPDFError`).
  - `IngestionDocumentProcessor` Flow A (`INITIAL_INGESTION`) and Flow C (`PREVIEW_REPAIR`) with 150 DPI PNG output.
- **PostgreSQL integration tests (`pytest tests/integration/ -q`):** **56 passed** in `19.08s`, including `tests/integration/test_phase2a_real_ingestion_e2e_postgres.py` (real German & English PDF upload -> `SingleJobExecutor` with `IngestionDocumentProcessor` -> `DocumentPage`/`Section`/`Table`/`Chunk`/`ChunkEmbedding` persistence -> `GET /status` -> `POST /qa` DE & EN with citations -> `403` student upload rejection).
- **Frontend checks (`frontend/`):**
  - `npm test`: **6 test files, 19 passed** (`8.82s`).
  - `npm run typecheck` (`tsc --noEmit`): Passed (`0` errors).
  - `npm run lint` (`eslint .`): Passed (`0` errors, `1` pre-existing Phase 1G `react-refresh/only-export-components` warning in `frontend/src/auth/AuthContext.tsx`).
  - `npm run build` (`tsc -b && vite build`): Passed (`57` modules, `dist/` built in `1.43s`).

---

## F. Security, Reliability and Limitations

- **Production Mock-Provider Restrictions:** `Settings._validate_provider_settings()` and `create_document_parser_provider()` reject `"mock"` when `APP_ENV == "production"`.
- **File Processing Safeguards:** Source PDFs are verified against expected SHA-256 checksums before processing; corrupted, encrypted, or empty PDFs raise typed non-retryable errors (`CorruptedPDFError`, `PasswordProtectedPDFError`, `EmptyDocumentError`) so Transaction F fails terminally without pointless retries.
- **OCR Fallback Behavior:** OCR runs in-memory via `pypdfium2` + `pytesseract` without leaving scratch image files on disk; if Tesseract is unavailable or fails on a page, a sanitized `ExtractionIssue` warning is recorded.
- **Transaction Integrity:** Long-running PDF/OCR/embedding work runs completely outside PostgreSQL transactions; Transaction C commits atomically with lease fencing and `session.flush()` ordering.
- **Authorization & Access Control:** Student upload remains blocked (`403 Forbidden` on `POST /api/v1/admin/documents/upload`); frontend polling uses the existing program-authorized `GET /api/v1/programs/{program_id}/documents/{document_id}/status` endpoint.
- **Resource Constraints & Gaps:** Real local neural embeddings (`intfloat/multilingual-e5-small`), cross-encoder reranking, and LLM generation are lazy (`local_files_only=True`) and not downloaded in `.venv`; automated tests verify ingestion-to-RAG wiring using `MockEmbeddingProvider` and `MockAnswerGenerationProvider`.

---

## G. Current Implementation Status

1. **Implemented and tested:**
   - `PdfPlumberTesseractParser` (native text, tables, `deu+eng` OCR, typed errors).
   - `IngestionDocumentProcessor` and `create_ingestion_processor()` (Flows A, B, C, 150 DPI PNG previews).
   - `SingleJobExecutor._run_transaction_c()` `session.flush()` fix.
   - `PARSER_PROVIDER` / `OCR_MODE` / `TESSERACT_CMD` settings and production mock guards.
   - Frontend `ProgramsPage` status polling (`3000ms` while `pending`/`processing`) and `Refresh` button.
   - Real German/English native and scanned OCR PDF fixtures and unit + PostgreSQL E2E tests.
2. **Implemented but not independently verified with live weights:**
   - `LocalEmbeddingProvider` (`intfloat/multilingual-e5-small`), `LocalCrossEncoderReranker`, and `LLMAnswerGenerationProvider` (verified in unit tests with mocks/lazy guards; no weights downloaded).
3. **Mocked or simulated in automated tests:**
   - Embedding vectors (`MockEmbeddingProvider`) and answer generation (`MockAnswerGenerationProvider`) in `test_phase2a_real_ingestion_e2e_postgres.py`.
4. **Planned but not implemented:**
   - `DoclingParserAdapter` (benchmark-gated), RedisVL Semantic Cache, and Coordinator/Admin PDF Upload UI.

---

## H. Git and Environment State

- **Current Branch:** `main`
- **Working Tree:** Contains uncommitted modifications and untracked files across Phases 1E–2A (plus pre-existing root `.patch`/`.zip`/`.txt` files).
- **Staging / Commits / Pushes:** None staged, none committed, none pushed.
- **Environment / Schema / Migrations:** `.env` was not modified; `.venv` has only the 4 lightweight PDF/OCR packages (`pdfplumber`, `pypdfium2`, `pytesseract`, `pillow`); no database migrations or schema changes were introduced.
