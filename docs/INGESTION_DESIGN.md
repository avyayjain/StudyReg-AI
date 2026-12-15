# StudyReg AI — Document Ingestion Pipeline Design

- **Document Status:** Draft v1.0 (Phase 1 Backend Blueprint)
- **Implementation Status:** Phase 1B schema (`upload_intents`, lease fields, bilingual FTS, telemetry), secure local storage (`src/studyreg/storage/`), lifecycle repositories/services (`src/studyreg/repositories/`, `src/studyreg/services/`), and `UploadOrchestrationService` (`src/studyreg/services/upload_orchestration.py`) are implemented. FastAPI upload endpoints (`src/studyreg/api/`) and downstream PDF parsing/OCR/RAG extraction modules under `src/studyreg/ingestion/` remain **planned for subsequent Phase 1 stages**.

---

## 1. End-to-End Ingestion Pipeline Flow

```text
1. PDF Upload (multipart/form-data to FastAPI admin endpoint)
   │
2. File Validation (size cap, %PDF- magic bytes, PDF header integrity, SHA-256)
   │
3. Secure Storage & Promotion (`TEMP_STORAGE_DIR/uploads/*.tmp` → `DOCUMENT_STORAGE_DIR/`)
   │
4. Metadata Registration (Transaction A: SourceDocument + IngestionJob #1 + event)
   │
5. Page Classification (PyMuPDF page-by-page triage: native_text | ocr | mixed)
   │
6. Native Extraction / OCR (Docling gated by benchmark / PyMuPDF fallback + Tesseract deu+eng @ 300 DPI)
   │
7. Layout & Table Extraction (reading order, structured JSONB cells + Markdown tables, figures)
   │
8. Section & Paragraph Reconstruction (Section tree + verbatim Paragraph rows)
   │
9. Structure- & Table-Aware Chunking (Chunk + ChunkElement provenance links)
   │
10. Embedding Generation (batch embed_documents() via EmbeddingProvider, Vector(384))
   │
11. Derived Preview Promotion & Transaction C Completion (previews → DATA_DIR/pages/, atomic DB commit)
   │
12. Post-Commit Verification, Quality Report & Reconciliation Safety Net
```

---

## 2. Detailed Stage Responsibilities

### Stage 1–3: Upload, Validation, Deduplication & Temporary vs. Permanent Storage

Storage uses three strictly separated scopes configured in `Settings`:

1. **Upload Staging (`TEMP_STORAGE_DIR/uploads/{upload_uuid}.tmp` + stable `.lock` sentinel):**
   - Each upload receives a server-generated UUIDv4 (`upload_uuid`) and acquires an exclusive non-blocking OS file lock on a stable 0-byte sentinel `TEMP_STORAGE_DIR/uploads/{upload_uuid}.lock` before streaming bytes to the separate payload file `TEMP_STORAGE_DIR/uploads/{upload_uuid}.tmp`.
   - **Avoiding POSIX Inode Races:** Never delete `{upload_uuid}.lock` while an active uploader or concurrent reconciler may hold or check that `upload_uuid` (on POSIX, unlinking an open `.lock` while locked allows a second opener to create and lock a *different inode* for the same path). Keep `{upload_uuid}.lock` as a stable sentinel file and delete **only** the payload `{upload_uuid}.tmp` in `finally` or cleanup (on Windows, separating `.lock` from `.tmp` also allows deleting `.tmp` cleanly while holding the exclusive `.lock` handle). Obsolete 0-byte `.lock` files are reclaimed only in a delayed cold sweep long after `.tmp` removal and DB `upload_intents` completion (e.g., `>= 24 hours`), when no uploader can ever re-open that `upload_uuid`.
   - **Windows/Linux Behavior & Limitations:** Kernel advisory locks (`fcntl.flock` on Linux/POSIX; exclusive file handle / `msvcrt.locking` on Windows 11) are released automatically by the OS kernel upon process crash or OS reboot on a single local host, but lock semantics are not guaranteed identical across all Windows/Linux filesystems, Docker Desktop bind mounts, or SMB/NFS shares. Whenever lock ownership cannot be confirmed, cleanup chooses the conservative fallback: retain the file rather than risk deleting an active upload, and enforce DB-level fencing via Phase 1 `upload_intents`.
2. **Permanent Source PDF (`DOCUMENT_STORAGE_DIR/{regulation_version_id}/{source_document_id}.pdf`):** Only after upload validation, SHA-256 verification, duplicate `(regulation_version_id, sha256_checksum)` check, and committing a durable Phase 1 `upload_intents` record (`status='promoting'`), promote `{upload_uuid}.tmp` to its immutable server-generated `storage_key` (verified by `validate_storage_key()`, ignoring client `original_filename`). Re-uploading the same PDF under a *new* `RegulationVersion` gets a distinct `(regulation_version_id, source_document_id)` key so historical versions are never overwritten.
3. **Job Scratch (`TEMP_STORAGE_DIR/jobs/{job_id}/`) vs. Permanent Page Previews (`DATA_DIR/pages/{source_document_id}/`):** Transient 300 DPI OCR raster/preprocessed images live only inside `TEMP_STORAGE_DIR/jobs/{job_id}/ocr_scratch/` and are deleted **immediately per page** after Tesseract finishes. Rendered 150 DPI PNG page previews are written first to `TEMP_STORAGE_DIR/jobs/{job_id}/pages_staging/` and promoted to permanent `DATA_DIR/pages/{source_document_id}/page_{p:04d}.png` **immediately prior to Transaction C completion** once off-transaction compute succeeds. On pre-promotion failure or cancellation, `TEMP_STORAGE_DIR/jobs/{job_id}/` is deleted cleanly.

### Stage 4: Metadata, Per-Stage Transactions & Retry Recovery Strategy
Ingestion uses **short, explicit PostgreSQL transactions** (`studyreg_app`) rather than holding one long DB lock across slow OCR/Docling/embedding calls. **PostgreSQL and the local filesystem do NOT share an atomic transaction:** a PostgreSQL `ROLLBACK` does not undo filesystem writes or promotions, and a filesystem failure after `commit()` does not undo committed database rows. Safe execution ordering and recovery therefore follow strict rules:

1. **Upload & Durable Intent Ordering (Exact Sequence):**
   - **Step 1:** Create server-generated `upload_uuid` and `source_document_id`.
   - **Step 2:** Create/open stable sentinel `TEMP_STORAGE_DIR/uploads/{upload_uuid}.lock` and acquire an exclusive upload ownership lock.
   - **Step 3:** Stream upload payload to `TEMP_STORAGE_DIR/uploads/{upload_uuid}.tmp` and validate byte size (`<= 50 MB`), `%PDF-` magic bytes, and PyMuPDF structural sanity.
   - **Step 4:** Calculate and verify SHA-256 (`expected_sha256`) and check `(regulation_version_id, expected_sha256)` uniqueness. *(Failures in Steps 3–4 occur before any durable DB intent or permanent PDF exists: `finally` deletes `{upload_uuid}.tmp` only, then releases `{upload_uuid}.lock`.)*
   - **Step 5:** Create and **COMMIT** a durable `upload_intents` record (`status='promoting'`, `source_document_id`, `target_storage_key`, `expected_sha256`, `lease_expires_at`). **Permanent PDF promotion must never execute before this durable intent commit succeeds.**
   - **Step 6:** Promote `{upload_uuid}.tmp` to permanent `DOCUMENT_STORAGE_DIR/{target_storage_key}` and re-verify permanent SHA-256 via `verify_permanent_file()` outside any open DB transaction. *(If promotion fails before writing target, transition `upload_intents.status = 'failed'` when the active lease permits, clean `{upload_uuid}.tmp`, then release `.lock`.)*
   - **Step 7 — Transaction A (Registration):** Execute one short transaction calling `DocumentRegistrationService.register_uploaded_document()` that conditionally updates `upload_intents` (`SET status='registered' WHERE id=:upload_uuid AND status='promoting'`), requiring 1 updated row (fencing out any reconciler that already started cleanup), and inserts `SourceDocument(processing_status="pending")`, `IngestionJob(attempt_number=1, status="pending")`, and `IngestionEvent(FILE_VALIDATION, succeeded)` → `commit()`. On an ambiguous `commit()` error (`SQLAlchemyError` during commit acknowledgment), `UploadOrchestrationService` never blindly retries Transaction A; it inspects a fresh session via `reconcile_registered_from_existing_document()` (relying on four-field identity verification) and preserves the permanent PDF and `upload_intents` row if uncertainty remains.
   - **Step 8:** Release upload ownership (`{upload_uuid}.lock`) **only after** the Transaction A outcome is known (delete `{upload_uuid}.tmp` if still present; if Transaction A fails deterministically and a new permanent PDF was promoted, transition `upload_intents.status = 'cleanup_pending'` under active lease ownership without performing ad hoc permanent-file deletion inside orchestration).
2. **Derived Processing & Completion Ordering:**
   - **Transaction B (Job Claim):** Transition `IngestionJob(status="processing", started_at=now())` and `SourceDocument(processing_status="processing")` → `commit()`.
   - **Off-Transaction Compute & Staging:** Run PyMuPDF triage, Docling/PyMuPDF extraction, Tesseract OCR (`ocr_scratch/` deleted per-page), section/chunk construction, 150 DPI page preview staging (`TEMP_STORAGE_DIR/jobs/{job_id}/pages_staging/`), preview SHA-256 computation (`DocumentPage.extraction_metadata["preview_sha256"]`), and `EmbeddingProvider.embed_documents()` **outside open DB transactions**.
   - **Derived Preview Promotion & Transaction C (Completion):** Promote staged 150 DPI PNG previews into `DATA_DIR/pages/{source_document_id}/page_{p:04d}.png`, then commit **Transaction C** inside one atomic DB unit of work: clean any stale partial child rows (on retry), insert `DocumentPage`, `Section`, `Paragraph`, `Table` (`document_tables`), `Chunk`, `ChunkElement`, and `ChunkEmbedding`, update `SourceDocument.page_count` and `processing_status` (`"completed"` or `"partial"`), set `IngestionJob(status="completed", completed_at=now())`, and append `IngestionEvent(COMPLETED, succeeded)` → `commit()`.
   - **Post-Commit Verification & Purge:** Verify promoted permanent preview files exist and purge `TEMP_STORAGE_DIR/jobs/{job_id}/`. If post-commit verification detects missing previews right after `commit()`, immediately trigger **Scenario B** handling without claiming Transaction C rolled back.
3. **Failure & Explicit Recovery (Not Cross-Transaction Rollback):**
   - If compute or Transaction C fails, Transaction C rolls back only its own uncommitted writes, **preserving earlier Transaction A/B commits intact** (and leaving any promoted previews from that attempt unreferenced until cleaned).
   - A separate short **Transaction F (Failure Recording)** updates `IngestionJob(status="failed", completed_at=now(), error_code, sanitized_error_message)`, appends `IngestionEvent(FAILED, failed)`, and sets `SourceDocument(processing_status="failed")` → `commit()`. Retrieval queries filter `processing_status IN ('completed', 'partial')`, preventing partial visibility.
   - Temporary scratch (`TEMP_STORAGE_DIR/jobs/{job_id}/`) is purged in `finally`.
   - **Retries (`attempt_number + 1`):** Allocate a new `IngestionJob` preserving all historical failed jobs and append-only `IngestionEvent` records. Clean any previously committed derived child rows in **reverse FK dependency order** (`chunk_embeddings` → `chunk_elements` → `chunks` → `document_tables` → `paragraphs` → `sections` → `document_pages`) inside Transaction C before inserting the retry's clean extraction (respecting `ON DELETE RESTRICT`), and atomically replace/promote that document's previews in `DATA_DIR/pages/{source_document_id}/`.

### Stage 5: Page-Level Classification (No Uniform Text Assumption)
Never assume every page has selectable text. PyMuPDF inspects every 1-based page $p \in [1, N]$:
- Measures selectable non-whitespace character count, valid Unicode vs. replacement/mojibake ratio, and image coverage fraction.
- Routes each page deterministically to `ExtractionMethod`:
  - `native_text`: rich clean selectable text, low full-page scan coverage.
  - `ocr`: < 50 meaningful characters, corrupted font mapping, or full-page scan image.
  - `mixed`: selectable text combined with embedded scanned regions, diagrams, or image tables.

### Stage 6: Native Extraction, Tesseract OCR (`deu+eng`), & Page Preview Rendering
- **Staging Page Previews:** Regardless of extraction mode, PyMuPDF renders every page at **150 DPI** into `TEMP_STORAGE_DIR/jobs/{job_id}/pages_staging/page_{p:04d}.png` and promotes them to `DATA_DIR/pages/{source_document_id}/page_{p:04d}.png` immediately prior to Transaction C completion (never serving raw PDF paths to browsers).
- **Scanned / Mixed OCR:** Pages needing OCR are rasterized at **300 DPI** inside `TEMP_STORAGE_DIR/jobs/{job_id}/ocr_scratch/`, preprocessed (grayscale, deskew, contrast normalization), and processed by **Tesseract OCR** with `deu+eng` traineddata so German umlauts (`ä, ö, ü, ß`) and legal `§` symbols survive cleanly.
- **Per-Page Audit & Scratch Purge:** Build `DocumentPage(page_number=p, extracted_text=..., extraction_method=..., extraction_metadata=...)` storing OCR mean confidence (`0–100`), DPI, image/table flags, and promoted preview relative key. Pages with mean OCR confidence `< 70%` emit an `IngestionEvent(event_type="ocr", event_status="warning")`. Temporary 300 DPI scratch PNGs are deleted immediately per page after OCR to stay within the **10 GB** budget.

### Stage 7: Layout, Table & Diagram Extraction (Docling Feasibility Gate + PyMuPDF Fallback)
- **Docling Feasibility Gate (Required Before Mandatory Adoption):** Docling is **not** assumed viable in Phase 1 until an offline benchmark on representative German/English SPO PDFs verifies on our target host (`16 GB RAM`, `NVIDIA MX330 2 GB VRAM`, `<= 10 GB` storage budget):
  1. Peak RAM footprint leaves safe headroom alongside FastAPI + PostgreSQL 15.
  2. Total installed Docling packages + downloaded model weights stay inside the 10 GB project budget.
  3. 80-page ingestion runtime meets `NFR-PERF-02` (`<= 180s`).
  4. Measurable reading-order and *Studienverlaufsplan* table fidelity improvement over the baseline extractor.
- **Viable PyMuPDF + Tesseract Fallback:** Extraction sits behind an internal extractor interface supporting both a **Docling extractor** (when benchmark-approved) and a **first-class PyMuPDF (`fitz`) + Tesseract fallback** (using PyMuPDF block/reading-order sorting, `find_tables()`, heuristic `§`/heading detection, and Tesseract OCR for scans/figures) with zero downstream schema or RAG changes.
- **Tables & Merged Cells (`document_tables`):** Every extracted table records:
  - `document_page_id`, `source_document_id`, optional `section_id`, `table_number`, `caption`.
  - `structured_data` (validated JSONB schema preserving `rows`, optional `headers`, `rowspan`/`colspan` `merged_cells` metadata — never assuming every table has a header row!).
  - `markdown_text`: clean readable Markdown serialization preserving header-to-cell associations.
- **Diagrams & Figures (MVP):** Embedded figures/diagrams are captured with figure caption + surrounding paragraph + raster OCR text (when text exists inside the image) stored via `Paragraph`/`Chunk` metadata (`{"element_kind": "figure", "figure_index": ...}`) paired directly with the 150 DPI page preview PNG.

### Stage 8: Section & Verbatim Paragraph Reconstruction (`sections`, `paragraphs`)
- Parse structural headings (`Teil`, `Kapitel`, `§ X`, `Abs. Y`, `Anlage Z`, `Modul ...`) into nested `Section` rows (`parent_section_id` self-FK constrained to the same `source_document_id`, monotonic `display_order`, human-readable `section_path`).
- Persist extracted prose blocks as `Paragraph` rows preserving original PDF text **verbatim** (never normalized, never scrubbed by `scrub_pii()`). Composite foreign keys (`fk_paragraphs_page_same_doc`, `fk_paragraphs_section_same_doc`) enforce document consistency at PostgreSQL level.

### Stage 9: Structure- & Table-Aware Chunking (`chunks`, `chunk_elements`)
- **Language Support (`de` / `en`):** Tag chunks with normalized `language` (`'de'` or `'en'`, detected per document or per mixed section when bilingual appendices exist).
- **Prose Chunking:** Group consecutive `Paragraph` records inside the same `Section` (`target 350–650 tokens`, ceiling `~900 tokens`), maintaining 1-based `page_start`..`page_end` across page breaks and optional sentence overlap at boundaries without splitting short `§` rules.
- **Table Chunking:** Keep small tables intact as one `Chunk`; split oversized multi-page tables along row boundaries only while **repeating the header row** inside every child table chunk.
- **Provenance Mapping:** Every `Chunk` writes ordered `ChunkElement` rows (`element_type = 'paragraph' | 'table'`, `element_order = 0, 1, ...`) back to the exact `Paragraph` or `Table` IDs in the same `source_document_id`. Note `Chunk.content` stores retrieval-ready text (optionally prepended with `[Document Title | Section Path]`) separately from `Paragraph.text` / `Table.markdown_text`.

### Stage 10–12: Embedding Generation, Persistence Verification & Quality Report
- **Batch Embeddings:** Call `EmbeddingProvider.embed_documents()` in CPU-safe batches (`batch_size <= 32`) using the active configured provider (`intfloat/multilingual-e5-small`, `384` dimensions). Future E5 adapters prepend `"passage: "` inside `_embed_documents_raw()`.
- **Database Persistence & Post-Commit Check (`studyreg_app` role):** Promote staged 150 DPI PNGs into `DATA_DIR/pages/{source_document_id}/`, commit derived content and terminal `completed`/`partial` state atomically in Transaction C, perform post-commit preview verification, and delete `TEMP_STORAGE_DIR/jobs/{job_id}/`.
- **Quality Report:** Aggregates `total_pages`, `native_pages`, `ocr_pages`, `mixed_pages`, `tables_extracted`, `paragraphs_extracted`, `chunks_created`, `mean_ocr_confidence`, and `low_confidence_pages` for `GET /api/v1/admin/ingestion-jobs/{job_id}`.

---

## 3. Crash & Split-State Failure Scenarios

Because PostgreSQL commits and filesystem writes are non-atomic across each other, the pipeline explicitly handles three failure scenarios:

### Scenario A — Preview Promotion Succeeds, Transaction C Fails
- **State:** Permanent preview PNGs exist under `DATA_DIR/pages/{source_document_id}/`, Transaction C rolled back, and Transaction F (or an abandoned job) leaves `SourceDocument.processing_status` as `'failed'` or `'processing'` (never `'completed'`).
- **Behavior & Recovery:**
  - Retrieval and API queries ignore `'failed'`/`'processing'` documents; preview endpoints reject requests for non-completed documents cleanly (`404` / `409`).
  - On immediate retry (`attempt_number + 1`), the retry clears/replaces `DATA_DIR/pages/{source_document_id}/` cleanly before Transaction C commits.
  - If no retry occurs, periodic reconciliation detects preview directories whose `SourceDocument` is missing or in `'failed'`/`'pending'` state with no active unexpired `processing` job (past a conservative grace age) and removes the unreferenced preview files without touching the immutable source PDF or DB audit history.

### Scenario B — Transaction C Commits (`completed`), Permanent Previews Are Missing or Corrupted
- **State:** Database reports `SourceDocument.processing_status IN ('completed', 'partial')` and `IngestionJob.status = 'completed'`, but one or more expected PNGs (`1..page_count`) under `DATA_DIR/pages/{source_document_id}/` are absent, zero-byte, unreadable, or fail SHA-256 comparison against `DocumentPage.extraction_metadata["preview_sha256"]`.
- **Behavior & Recovery:**
  - Preview endpoint `GET /api/v1/documents/{document_id}/pages/{page_number}/preview` **never silently serves broken or empty files**—it verifies file readability and returns a safe `404` / `503` JSON error while logging a sanitized diagnostic warning. Citations remain honest by flagging `page_preview_available=false` rather than breaking Q&A responses.
  - Reconciliation transitions the affected document to a **degraded / repair-needed** state (see Section 5 schema migration note: `degraded` status; fallback under Phase 0 schema is `'partial'` plus an audit event), verifies the immutable source PDF in `DOCUMENT_STORAGE_DIR` matches `sha256_checksum`, and schedules an automated 150 DPI PNG **preview-repair pass** (or full document reprocessing if the source PDF itself is corrupted/missing).

### Scenario C — Process Crashes Mid-Execution (Orphaned Temp & Scratch Files)
- **State:** Worker process terminates unexpectedly (`SIGKILL`, power loss, OOM), leaving `TEMP_STORAGE_DIR/uploads/*.tmp`, `TEMP_STORAGE_DIR/jobs/{job_id}/ocr_scratch/`, or `pages_staging/` on disk and `IngestionJob.status = 'processing'` stranded in PostgreSQL.
- **Behavior & Recovery:**
  - Reconciliation distinguishes **active** workers from **abandoned** crashed jobs using **both** a database lease/heartbeat check and a conservative filesystem age threshold (never age alone).
  - Once `IngestionJob` is verified abandoned (expired DB lease AND age threshold exceeded), reconciliation first transitions the stranded job in PostgreSQL (`status='failed'`, `completed_at=now()`, `error_code='WORKER_LEASE_EXPIRED'`, `SourceDocument.processing_status='failed'`), and only **then** deletes `TEMP_STORAGE_DIR/jobs/{job_id}/`. Active jobs with valid leases are never touched.

---

## 4. Idempotent Filesystem / Database Reconciliation Procedure

StudyReg AI provides a repeatable, administrative/scheduled CLI/service reconciliation procedure (`reconcile_storage()`, supporting `--dry-run`) designed to be safe on repeated runs and concurrent invocations without Redis or external coordinators (reconciliation acquires a lightweight local runner lock or uses PostgreSQL `FOR UPDATE SKIP LOCKED` on lease rows so concurrent cleanup runs never race):

1. **Snapshot Database State (Read-Only Query):** Fetch `SourceDocument` records, expected `page_count`, `storage_key`, `sha256_checksum`, `processing_status`, per-page `preview_sha256` metadata, and active `IngestionJob` leases (`status IN ('pending', 'processing')`).
2. **Verify Completed Documents & Source PDFs:** For every `SourceDocument` in `'completed'` or `'partial'`:
   - Confirm `DOCUMENT_STORAGE_DIR/{storage_key}` exists inside the validated root (`validate_storage_key`) and verify its SHA-256 matches `sha256_checksum` (**Scenario B** PDF check).
   - For pages `1..page_count`, verify `DATA_DIR/pages/{source_document_id}/page_{p:04d}.png` exists, is non-empty, and matches `DocumentPage.extraction_metadata["preview_sha256"]` when recorded (**Scenario B** preview check). Mark mismatches degraded / repair-needed and do not silently serve corrupted files.
3. **Detect Orphaned Permanent Previews (**Scenario A**):** Scan `DATA_DIR/pages/{doc_id}/`. Delete only if **all** hold: (a) directory `mtime` exceeds conservative grace window (e.g., `>= 1 hour`), (b) `doc_id` either does not exist in `source_documents` OR has `processing_status IN ('failed', 'pending')`, and (c) no active/unexpired `IngestionJob` exists for `doc_id`.
4. **Recover Crashed Leases & Clean Stale Temp Directories & Pre-Transaction-A Promotions (**Scenario C**):**
   - **Active vs. Abandoned Uploads (`TEMP_STORAGE_DIR/uploads/{upload_uuid}.tmp`):** Never delete `.tmp` files by `mtime` alone. Reconciliation inspects the stable sentinel `{upload_uuid}.lock` (attempting non-blocking exclusive lock without unlinking active sentinels) and any matching DB `upload_intents` lease:
     - If lock acquisition fails (active request owns lock) OR `upload_intents` shows an unexpired lease: **skip immediately**, even if `mtime` is old.
     - If lock succeeds (cleared automatically after process crash or OS reboot on single-host local filesystems) **AND** no unexpired DB lease exists **AND** `mtime` exceeds a conservative threshold (e.g., `>= 1 hour`): delete `{upload_uuid}.tmp` only (keep `.lock` intact until cold sentinel TTL `>= 24 hours` with terminal/no DB intent). On unreliable shared/bind mounts where lock state is uncertain, prefer retaining unconfirmed files over deleting potential active uploads.
   - **Idempotent Abandoned-Intent & Pre-Transaction-A Recovery (`DOCUMENT_STORAGE_DIR`):** Scan `DOCUMENT_STORAGE_DIR` for files matching the server-generated UUID layout `documents/{version_id}/{doc_id}.pdf` and inspect any `upload_intents` rows in `'promoting'` or `'cleanup_pending'`:
     - *SourceDocument reference always wins:* Query `source_documents` (`storage_key` and `id`). If **any** `SourceDocument` row references the file—even if `upload_intents` previously looked expired/abandoned—**never delete the PDF**; reconcile `upload_intents.status = 'registered'` to reflect database truth.
     - *Never delete merely for missing DB row or age:* Files without a matching `upload_intents` record (legacy/manual files) are **never auto-deleted**; log a sanitized warning for operator review.
     - *Lock held despite expired intent:* If `{upload_uuid}.lock` is still held exclusively, skip cleanup and log a sanitized warning (`upload_intent` expired while lock held) so a slow active Transaction A is never raced.
     - *Safe state transitions (`'promoting'` → `'cleanup_pending'` → `'cleaned'`):* When zero `SourceDocument` rows exist, lock is uncontended, `lease_expires_at < now()` plus conservative grace (`>= 1 hour`), atomically claim `upload_intents.status = 'cleanup_pending'` (via `WHERE status IN ('promoting', 'cleanup_pending')` + `FOR UPDATE SKIP LOCKED`, fencing out late Transaction A commits).
     - *Checksum verification before delete:* If the file exists on disk, verify its SHA-256 matches `upload_intents.expected_sha256`. On mismatch, **do not delete**—set `upload_intents.status = 'failed'` (manual inspection required) and emit a sanitized warning.
     - *Crash recovery across intermediate cleanup failures:*
       - If crash occurs **after** marking `'cleanup_pending'` but **before** deleting the PDF, the next reconciliation run resumes from `'cleanup_pending'`, re-verifies no `SourceDocument` reference and checksum match, deletes the PDF, and commits `'cleaned'`.
       - If crash occurs **after** deleting the PDF but **before** marking `'cleaned'`, the next reconciliation run observes `'cleanup_pending'`, confirms zero `SourceDocument` references and file absence on disk, and idempotently commits `'cleaned'`.
   - **Stale Job Directories (`TEMP_STORAGE_DIR/jobs/{job_id}/`):** Look up `job_id` in `ingestion_jobs`.
     - If `IngestionJob` is `completed` or `failed`: delete `jobs/{job_id}/`.
     - If `IngestionJob` is `processing` AND DB lease is **expired** (`lease_expires_at < now()`, once added) AND directory `mtime` exceeds grace age (`>= 1 hour`): commit `IngestionJob(status='failed', error_code='WORKER_LEASE_EXPIRED')` + `SourceDocument(processing_status='failed')` first, then delete `jobs/{job_id}/`.
     - If `IngestionJob` is missing in DB AND directory `mtime >= 1 hour`: delete orphan `jobs/{job_id}/`.
     - If `IngestionJob` has an active/unexpired lease (or directory age < threshold): **skip completely**. **Age alone never authorizes deletion.**
5. **Preserve Protected Artifacts:** Never delete validated source PDFs referenced by any `SourceDocument` (or unverified PDFs lacking an abandoned `upload_intents` match), never delete historical `RegulationVersion` rows, and never delete `IngestionJob` or `IngestionEvent` records.
6. **Sanitized Audit Trail:** Persist summary counts and sanitized findings (`reconciliation` / sanitized metadata via `sanitize_event_metadata()`, zero secrets or full host paths) cleanly; re-running immediately produces zero changes.

---

## 5. Schema Limitations & Required Phase 1 Migration Updates

Direct inspection of Phase 0 ORM models (`src/studyreg/models/`) identifies four concrete schema gaps required to support full reconciliation in Phase 1:

1. **Worker Lease / Heartbeat Columns Missing on `ingestion_jobs`:**
   - *Current Phase 0 state:* `IngestionJob` has `status`, `started_at`, `completed_at`, `attempt_number`, `created_at`, `updated_at`, but **no** lease or worker-ownership columns.
   - *Required Phase 1 migration:* Add `worker_id VARCHAR(128) NULL`, `heartbeat_at TIMESTAMPTZ NULL`, and `lease_expires_at TIMESTAMPTZ NULL` plus index `ix_ingestion_jobs_status_lease_expires` so crashed processes are distinguished cleanly from slow valid OCR jobs.
2. **Pre-Transaction-A Upload Intent & Ownership Table Missing (`upload_intents`):**
   - *Current Phase 0 state:* No pre-registration table exists before `SourceDocument` (Transaction A) is committed, making cross-process/cross-container upload lease checks and unreferenced-PDF identity verification impossible in DB alone.
   - *Required Phase 1 migration:* Add `studyreg.upload_intents` (`id / upload_id UUID PK`, `regulation_version_id`, `source_document_id`, `target_storage_key`, `expected_sha256`, `status` (`'promoting' | 'registered' | 'cleanup_pending' | 'cleaned' | 'failed'`), `worker_id`, `lease_expires_at`, `created_at`, `updated_at`) so pre-Transaction-A promotion ordering and idempotent crash recovery work deterministically across host restarts and concurrent workers.
3. **Degraded Preview State Missing on `source_documents`:**
   - *Current Phase 0 state:* `ck_source_documents_processing_status_valid` permits only `'pending'`, `'processing'`, `'completed'`, `'partial'`, `'failed'`.
   - *Required Phase 1 migration:* Extend `ProcessingStatus` and `ck_source_documents_processing_status_valid` with `'degraded'` (or `'repair_required'`) so Scenario B documents stay clearly flagged for preview repair without misleading admins into thinking OCR failed (`'partial'`) or all text failed (`'failed'`).
4. **Reconciliation Audit Event Type Missing on `ingestion_events`:**
   - *Current Phase 0 state:* `ck_ingestion_events_event_type_valid` permits `'file_validation'`, `'page_extraction'`, `'ocr'`, `'structure_extraction'`, `'chunk_generation'`, `'completed'`, `'failed'`.
   - *Required Phase 1 migration:* Add `'reconciliation'` and `'preview_repair'` to `IngestionEventType` and `ck_ingestion_events_event_type_valid` (alongside optional `DocumentPage.extraction_metadata["preview_sha256"]` stored inside existing JSONB).

---

## 6. Resource & Historical Versioning Guarantees

- **16 GB RAM / 2 GB VRAM / CPU-First:** Run Docling and E5 embeddings sequentially or with `MAX_WORKERS=2`, `CPU_THREAD_LIMIT=4`; never load multiple large models simultaneously; cap total local model/storage footprint under **10 GB**.
- **Historical Regulation Integrity:** `RegulationVersion` rows and their `SourceDocument`s are never overwritten on upload or re-ingestion of newer cohorts (`RESTRICT` FKs prevent orphaned history; `is_current` identifies the active cohort version without deleting prior ones).
