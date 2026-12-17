# StudyReg AI — Document Ingestion Pipeline Design

- **Document Status:** Revised v2.0 (Phase 1C Platform Architecture Alignment; Stage 2C-C1..C3 Worker Spec Preserved)
- **Implementation Status:**
  - **Implemented (Phase 0 – Phase 1B Stage 2C-C3):** Database schema & migrations (`fc5fc3b6f6dc`, `84a9e3cf0a71`, `864b337b90e9`, `f942459f5664`: including `upload_intents`, `ingestion_jobs` lease/heartbeat/`job_type`/active-job constraints, `source_documents` committed-corpus pointers + same-doc composite FK, `degraded` document status, `reconciliation`/`preview_repair` events, bilingual FTS, `query_logs`, `feedback`), secure upload staging, immutable PDF storage, job-scoped scratch (`TEMP_STORAGE_DIR/jobs/{job_id}/`), immutable preview generations (`DATA_DIR/pages/{doc_id}/generations/{job_id}/`), per-job `SentinelFileLock` + inspection/listing helpers (`src/studyreg/storage/`), keyset candidate query, DB-clock lease helpers, worker & reconciliation `Settings` (`src/studyreg/config/settings.py`), lifecycle/audit/upload orchestration services (`src/studyreg/services/`), fail-closed admin upload route `POST /api/v1/admin/documents/upload` (`src/studyreg/api/`), and lease-fenced worker control loop, `RetryAllocationService`, `ReconciliationService` (`dry_run=True|False`), and `scripts/reconcile_storage.py` (`src/studyreg/worker/`).
  - **Planned (Phase 1D–2 & Scalability Stage 2):** Phase 1D multi-program applicability/RBAC (`Program Coordinator` upload scope + `corpus_fingerprint` bump on Transaction C), derived-content repositories (`Section` through `ChunkEmbedding`), `DocumentParserProvider` (`PyMuPDFTesseractParser` fallback + benchmark-gated `DoclingParserAdapter`), CPU-first `LocalE5EmbeddingProvider`, and Stage 2 shared `S3DocumentStorage` adapter for multi-host worker scaling.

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
11. Attempt-Scoped Preview Promotion & Transaction C Cutover (previews → `DATA_DIR/pages/{doc_id}/generations/{job_id}/`, atomic DB commit)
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
3. **Job Scratch (`TEMP_STORAGE_DIR/jobs/{job_id}/`) vs. Immutable Preview Generations (`DATA_DIR/pages/{source_document_id}/generations/{job_id}/`):** Transient 300 DPI OCR raster/preprocessed images live only inside `TEMP_STORAGE_DIR/jobs/{job_id}/ocr_scratch/` and are deleted **immediately per page** after Tesseract finishes. Rendered 150 DPI PNG page previews are staged first inside `TEMP_STORAGE_DIR/jobs/{job_id}/pages_staging/` and copied to an **attempt-specific immutable generation directory** `DATA_DIR/pages/{source_document_id}/generations/{job_id}/page_{p:04d}.png` prior to Transaction C. A worker may write only to its own `{job_id}` generation and never overwrites another attempt's generation; Transaction C activates that generation in PostgreSQL, and uncommitted generations remain unreferenced until reconciled. On pre-promotion failure or cancellation, `TEMP_STORAGE_DIR/jobs/{job_id}/` is deleted cleanly.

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
2. **Derived Processing & Completion Ordering (Full Details in Section 7):**
   - **Starvation-Free Candidate Selection & Per-Job Filesystem Writer Exclusion:** The worker runs short **read-only** keyset-paginated batch lookups over `(created_at, id)` (`LIMIT 10`, bounded per poll cycle, zero `FOR UPDATE` reservation, no open write transaction), skips IDs cooling down in a bounded local contention-backoff map, acquires an exclusive non-blocking OS `SentinelFileLock` on `TEMP_STORAGE_DIR/jobs/{job_id}.lock`, and **only then** attempts an atomic conditional claim of that specific `job_id` in Transaction B. If lock acquisition fails, the worker records bounded local backoff without modifying DB state and advances cleanly through subsequent keyset batches so older contended jobs never starve newer ones. If another worker claimed `job_id` first, the worker releases `.lock` and continues scanning. Physical directory writes (`TEMP_STORAGE_DIR/jobs/{job_id}/`, `DATA_DIR/pages/...`) begin **only after** Transaction B commits.
   - **Transaction B (Job Claim & Explicit Purpose Validation):** Atomically claim the specific `IngestionJob` (`status="processing"`, `worker_id`, `heartbeat_at`, `lease_expires_at`) and select the execution flow strictly from the job's explicit `job_type` (`initial_ingestion`, `reingestion`, or `preview_repair`), validating parent `SourceDocument` preconditions (rejecting mismatched combinations rather than guessing from `processing_status`):
     - **Initial Ingestion (`job_type = 'initial_ingestion'`, Flow A):** Requires `active_ingestion_job_id IS NULL AND processing_status IN ('pending', 'failed')`; transitions `SourceDocument(processing_status="processing")`.
     - **Re-Ingestion (`job_type = 'reingestion'`, Flow B):** Requires `active_ingestion_job_id IS NOT NULL AND processing_status IN ('completed', 'partial', 'degraded')`; keeps `SourceDocument.processing_status` intact while replacement runs off-transaction.
     - **Preview Repair (`job_type = 'preview_repair'`, Flow C):** Requires `active_ingestion_job_id IS NOT NULL AND processing_status = 'degraded'`; keeps `SourceDocument.processing_status = 'degraded'` while valid text remains searchable and only preview PNGs are regenerated.
   - **Off-Transaction Compute & Staging:** After Transaction B commits (zero DB locks open), run PyMuPDF triage, Docling/PyMuPDF extraction, Tesseract OCR (`ocr_scratch/` deleted per-page), section/chunk construction, 150 DPI page preview staging (`TEMP_STORAGE_DIR/jobs/{job_id}/pages_staging/`), preview SHA-256 computation, and `EmbeddingProvider.embed_documents()` (Flow A/B), or source-PDF verification + 150 DPI PNG regeneration (Flow C), renewing the job lease periodically via DB clock checkpoints.
   - **Generation Promotion & Transaction C (Completion):** Under active per-job `.lock` protection, publish 150 DPI PNG previews into attempt-specific `DATA_DIR/pages/{source_document_id}/generations/{job_id}/page_{p:04d}.png`, then execute **Transaction C** inside one atomic DB unit of work: fence via `complete_job()` (`worker_id` + `lease_expires_at > func.now()`), enforce `job_type` + `SourceDocument` precondition, delete prior derived rows in reverse FK order (Flow B only; Flow C preserves existing text/chunks), record `DocumentPage` generation pointers (`preview_generation`, `preview_storage_key`, `preview_sha256`) and future `active_ingestion_job_id` / `last_committed_status` / `active_preview_generation`, update `SourceDocument.processing_status` (`"completed"` | `"partial"`, or restore `last_committed_status` in Flow C), and append `IngestionEvent` (`COMPLETED` / `PREVIEW_REPAIR`, `succeeded`) → `commit()`.
   - **Post-Commit Verification & Purge:** Verify the newly activated preview generation exists, purge `TEMP_STORAGE_DIR/jobs/{job_id}/`, and release `{job_id}.lock` cleanly (cold `.lock` sweep runs later). If post-commit verification detects missing previews right after `commit()`, trigger **Scenario B** (`degraded`) without claiming Transaction C rolled back.
3. **Failure & Explicit Recovery (Not Cross-Transaction Rollback):**
   - If compute or Transaction C fails, Transaction C rolls back only its own uncommitted writes, **preserving earlier commits, existing committed derived rows, and any active prior generation intact** (leaving uncommitted `generations/{job_id}/` unreferenced until reconciled).
   - A separate short **Transaction F (Failure Recording)** marks `IngestionJob(status="failed", completed_at=now(), error_code, sanitized_error_message)` and appends `IngestionEvent(FAILED, failed)` → `commit()`. Only **Flow A (Initial Ingestion)** transitions `SourceDocument(processing_status="failed")` from `'processing'`; **Flow B (Re-Ingestion)** and **Flow C (Preview Repair)** never downgrade a previously committed document to `'failed'` and never delete its committed rows or active generation.
   - Temporary scratch (`TEMP_STORAGE_DIR/jobs/{job_id}/`) is purged in `finally`, then `{job_id}.lock` is released without unlinking the sentinel.
   - **Retries (`attempt_number + 1`):** Allocate a new `IngestionJob` only after locking `SourceDocument` (`FOR UPDATE`) and confirming zero active `'pending'`/`'processing'` jobs exist, preserving all historical failed jobs and append-only `IngestionEvent` records. Inside Transaction C of Flow B, prior derived child rows are deleted in **reverse FK dependency order** (`chunk_embeddings` → `chunk_elements` → `chunks` → `document_tables` → `paragraphs` → `sections` → `document_pages`) to satisfy `ON DELETE RESTRICT`.

### Stage 5: Page-Level Classification (No Uniform Text Assumption)
Never assume every page has selectable text. PyMuPDF inspects every 1-based page $p \in [1, N]$:
- Measures selectable non-whitespace character count, valid Unicode vs. replacement/mojibake ratio, and image coverage fraction.
- Routes each page deterministically to `ExtractionMethod`:
  - `native_text`: rich clean selectable text, low full-page scan coverage.
  - `ocr`: < 50 meaningful characters, corrupted font mapping, or full-page scan image.
  - `mixed`: selectable text combined with embedded scanned regions, diagrams, or image tables.

### Stage 6: Native Extraction, Tesseract OCR (`deu+eng`), & Page Preview Rendering
- **Staging Page Previews:** Regardless of extraction mode, PyMuPDF renders every page at **150 DPI** into `TEMP_STORAGE_DIR/jobs/{job_id}/pages_staging/page_{p:04d}.png` and promotes them to attempt-specific `DATA_DIR/pages/{source_document_id}/generations/{job_id}/page_{p:04d}.png` prior to Transaction C cutover (never serving raw PDF paths to browsers).
- **Scanned / Mixed OCR:** Pages needing OCR are rasterized at **300 DPI** inside `TEMP_STORAGE_DIR/jobs/{job_id}/ocr_scratch/`, preprocessed (grayscale, deskew, contrast normalization), and processed by **Tesseract OCR** with `deu+eng` traineddata so German umlauts (`ä, ö, ü, ß`) and legal `§` symbols survive cleanly.
- **Per-Page Audit & Scratch Purge:** Build `DocumentPage(page_number=p, extracted_text=..., extraction_method=..., extraction_metadata=...)` storing OCR mean confidence (`0–100`), DPI, image/table flags, and promoted preview relative key. Pages with mean OCR confidence `< 70%` emit an `IngestionEvent(event_type="ocr", event_status="warning")`. Temporary 300 DPI scratch PNGs are deleted immediately per page after OCR to stay within the **10 GB** budget.

### Stage 7: Layout, Table & Diagram Extraction (Docling Feasibility Gate + PyMuPDF Fallback)
- **Docling Feasibility Gate (Required Before Mandatory Adoption):** Docling is **not** assumed viable in Phase 1 until an offline benchmark on representative German/English SPO PDFs verifies on our target host (`16 GB RAM`, `NVIDIA MX330 2 GB VRAM`, `<= 10 GB` storage budget):
  1. Peak RAM footprint leaves safe headroom alongside FastAPI + PostgreSQL 15.
  2. Total installed Docling packages + downloaded model weights stay inside the 10 GB project budget.
  3. 80-page ingestion runtime meets `NFR-PERF-02` (`<= 180s`).
  4. Measurable reading-order and *Studienverlaufsplan* table fidelity improvement over the baseline extractor.
- **Viable PyMuPDF + Tesseract Fallback (`DocumentParserProvider`):** Extraction sits behind an explicit `DocumentParserProvider` port (`src/studyreg/ingestion/parsers/base.py`) supporting both a **Docling extractor** (`DoclingParserAdapter`, when benchmark-approved) and a **first-class PyMuPDF (`fitz`) + Tesseract fallback** (`PyMuPDFTesseractParser`, using PyMuPDF block/reading-order sorting, `find_tables()`, heuristic `§`/heading detection, and Tesseract OCR for scans/figures) with zero downstream schema or RAG changes.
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
- **Database Persistence, Cache Invalidation & Post-Commit Check (`studyreg_app` role):** Promote staged 150 DPI PNGs into attempt-specific `DATA_DIR/pages/{source_document_id}/generations/{job_id}/`, commit derived content, active generation cutover, and updated `study_programs.corpus_fingerprint` (for `program_specific`/`shared`) or `institutions.corpus_fingerprint` (for `institution_wide`) **together inside Transaction C** (no atomic PostgreSQL/Redis 2PC; old semantic cache entries become immediately unreachable via the new committed fingerprints, while active Redis key deletion runs asynchronously as best-effort cleanup after commit), then perform post-commit preview verification and delete `TEMP_STORAGE_DIR/jobs/{job_id}/`.
- **Quality Report:** Aggregates `total_pages`, `native_pages`, `ocr_pages`, `mixed_pages`, `tables_extracted`, `paragraphs_extracted`, `chunks_created`, `mean_ocr_confidence`, and `low_confidence_pages` for `GET /api/v1/admin/ingestion-jobs/{job_id}`.

---

## 3. Crash & Split-State Failure Scenarios

Because PostgreSQL commits and filesystem writes are non-atomic across each other, the pipeline explicitly handles three failure scenarios:

### Scenario A — Preview Promotion Succeeds, Transaction C Fails
- **State:** Unreferenced preview PNGs exist inside attempt-specific `DATA_DIR/pages/{source_document_id}/generations/{job_id}/`, Transaction C rolled back, and `IngestionJob` ends `'failed'` (initial ingestion sets `SourceDocument.processing_status = 'failed'`; re-ingestion preserves the prior `'completed'`/`'partial'` corpus and active generation).
- **Behavior & Recovery:**
  - Preview reads resolve **only** the generation recorded in committed `DocumentPage.extraction_metadata` (or future `active_preview_generation`), so unreferenced `generations/{job_id}/` directories are never exposed to users.
  - Because every attempt writes exclusively to its own immutable `generations/{job_id}/`, a retry (`attempt_number + 1`) creates its own `generations/{new_job_id}/` directory and can never collide with or corrupt either an active prior generation or an aborted attempt.
  - Periodic reconciliation detects unreferenced `generations/{job_id}/` directories whose matching `IngestionJob` is terminal/missing (with zero active unexpired leases) and past a conservative grace age (`mtime >= grace_threshold`), then removes them without touching the immutable source PDF, the active committed generation, or DB audit history.

### Scenario B — Transaction C Commits (`completed`), Active Preview Generation Is Missing or Corrupted
- **State:** Database previously committed valid derived content (`SourceDocument.processing_status IN ('completed', 'partial')` and `IngestionJob.status = 'completed'`), but one or more expected PNGs (`1..page_count`) inside the committed generation (`DocumentPage.extraction_metadata["preview_storage_key"]`) are absent, zero-byte, unreadable, or fail SHA-256 comparison against `DocumentPage.extraction_metadata["preview_sha256"]`.
- **Behavior & Recovery:**
  - **Independent Retrieval vs. Preview Handling (See Section 7.3):** Because extracted paragraphs/tables/chunks remain valid when only PNG preview files are damaged, `degraded` documents with valid committed derived content **remain searchable in RAG retrieval** (future retrieval query update), while preview endpoint `GET /api/v1/documents/{document_id}/pages/{page_number}/preview` independently verifies file readability and returns a safe `404` / `503` JSON error without silently serving broken PNGs (`page_preview_available = false` in citations).
  - Reconciliation transitions the affected document to `'degraded'` paired with an `IngestionEvent(PREVIEW_REPAIR, warning|failed)` while preserving all existing derived rows and valid preview files, verifies the immutable source PDF in `DOCUMENT_STORAGE_DIR` matches `sha256_checksum`, and schedules a **Flow C (Preview Repair)** job into a fresh `generations/{repair_job_id}/` generation. If inspection reveals the derived DB corpus itself or the source PDF is corrupted/unusable, the document must be excluded from retrieval (`'failed'` / corpus-invalid flag) and escalated to full re-ingestion or manual operator recovery—never treated as preview-only `'degraded'`.

### Scenario C — Process Crashes or Stalls Mid-Execution (Orphaned Temp & Live-Process Exclusion)
- **State:** Worker process terminates unexpectedly (`SIGKILL`, OOM) or stalls while still alive in OS memory, leaving `TEMP_STORAGE_DIR/uploads/*.tmp`, `TEMP_STORAGE_DIR/jobs/{job_id}/ocr_scratch/`, `pages_staging/`, or unreferenced `generations/{job_id}/` on disk alongside an expired or terminal `IngestionJob`.
- **Behavior & Recovery:**
  - **Immediate lease recovery vs. lock-protected disk cleanup:** Lease expiry (`lease_expires_at <= func.now()`) immediately authorizes fencing and reclaiming the stranded `IngestionJob` in PostgreSQL (`fail_job(reclaim_expired=True, error_code='WORKER_LEASE_EXPIRED')`, preserving Flow B/C committed corpus state). Because a terminal DB status, expired lease, and old directory `mtime` alone do **not** prove the OS process exited, physical deletion of `TEMP_STORAGE_DIR/jobs/{job_id}/` or unreferenced `generations/{job_id}/` additionally requires acquiring `TEMP_STORAGE_DIR/jobs/{job_id}.lock` non-blockingly **and** meeting the conservative disk grace threshold (`mtime >= grace_threshold`). If `.lock` is held, inaccessible, or lock state is uncertain, cleanup skips the directory.

---

## 4. Idempotent Filesystem / Database Reconciliation Procedure

StudyReg AI provides a repeatable, administrative/scheduled CLI/service reconciliation procedure (`reconcile_storage()`, supporting `--dry-run`) designed to be safe on repeated runs and concurrent invocations without Redis or external coordinators (reconciliation acquires a lightweight local runner lock or uses PostgreSQL `FOR UPDATE SKIP LOCKED` on lease rows so concurrent cleanup runs never race):

1. **Snapshot Database State (Read-Only Query):** Fetch `SourceDocument` records (`page_count`, `storage_key`, `sha256_checksum`, `processing_status`, and future `active_ingestion_job_id` / `last_committed_status` / `active_preview_generation`), per-page `DocumentPage.extraction_metadata` (`preview_generation`, `preview_storage_key`, `preview_sha256`), chunk existence baseline, and `IngestionJob` states/leases (`status`, `worker_id`, `lease_expires_at`).
2. **Verify Committed Documents (`'completed'`, `'partial'`, or `'degraded'`) & Source PDFs:**
   - Confirm `DOCUMENT_STORAGE_DIR/{storage_key}` exists inside the validated root (`validate_storage_key`) and verify its SHA-256 matches `sha256_checksum` (**Scenario B** PDF check).
   - For documents with valid committed derived content, verify each page `1..page_count` referenced by committed `DocumentPage.extraction_metadata["preview_storage_key"]` inside `DATA_DIR/pages/{source_document_id}/generations/{job_id}/` exists, is non-empty, and matches `preview_sha256`. On mismatch, mark `'degraded'` + `PREVIEW_REPAIR` event (preserving valid committed derived rows so text search stays available, while preview reads return safe errors and repair is scheduled). If derived content itself is missing/inconsistent or the source PDF fails checksum verification, mark unusable (`'failed'` / corpus-invalid) and exclude from retrieval.
3. **Detect Unreferenced Preview Generations (**Scenario A & Superseded Retries**):** Scan `DATA_DIR/pages/{doc_id}/generations/{gen_job_id}/`. Delete a generation directory only if **all** hold: (a) it is **not** referenced by any committed `DocumentPage.extraction_metadata` (or future `active_preview_generation`), (b) `gen_job_id` has no active unexpired `IngestionJob` (`pending` or `processing` with `lease_expires_at > func.now()`), (c) directory `mtime` exceeds the conservative grace window (e.g., `>= 1 hour`), **and (d) non-blocking exclusive lock acquisition on `TEMP_STORAGE_DIR/jobs/{gen_job_id}.lock` succeeds** (protecting against a live stalled writer process; release `.lock` without immediately unlinking sentinel). Legacy/unrecognized directories lacking UUID generation layout are preserved with a sanitized warning rather than auto-deleted.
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
     - If `IngestionJob` is `'processing'` AND DB lease is **expired** (`lease_expires_at <= func.now()`): immediately reclaim/fail the job via `fail_job(reclaim_expired=True, error_code='WORKER_LEASE_EXPIRED')` (setting `SourceDocument.processing_status = 'failed'` in Flow A only; preserving `'completed'`/`'partial'`/`'degraded'` in Flow B/C). Delete `TEMP_STORAGE_DIR/jobs/{job_id}/` only if directory `mtime >= grace_threshold` (e.g., `>= 1 hour`) **and** non-blocking exclusive lock acquisition on `TEMP_STORAGE_DIR/jobs/{job_id}.lock` succeeds.
     - If `IngestionJob` is `'completed'` or `'failed'`: delete `TEMP_STORAGE_DIR/jobs/{job_id}/` only when `TEMP_STORAGE_DIR/jobs/{job_id}.lock` acquires non-blockingly (respecting grace age if recovering post-crash).
     - If `IngestionJob` is missing in DB AND directory `mtime >= 1 hour` AND `jobs/{job_id}.lock` acquires non-blockingly: delete orphan `jobs/{job_id}/`.
     - If `IngestionJob` is `'pending'` or has an unexpired `'processing'` lease (`lease_expires_at > func.now()`), **OR** `jobs/{job_id}.lock` is contended/inaccessible/uncertain: **skip completely**. **Neither age nor DB state alone authorizes deleting while a live writer lock is held.** Reclaim obsolete zero-byte `.lock` sentinels only in a delayed cold sweep (e.g., `>= 24 hours`) after both `jobs/{job_id}/` and any unreferenced `generations/{job_id}/` are absent and the job is terminal.
5. **Preserve Protected Artifacts:** Never delete validated source PDFs referenced by any `SourceDocument` (or unverified PDFs lacking an abandoned `upload_intents` match), never delete historical `RegulationVersion` rows, and never delete `IngestionJob` or `IngestionEvent` records.
6. **Sanitized Audit Trail:** Persist summary counts and sanitized findings (`reconciliation` / sanitized metadata via `sanitize_event_metadata()`, zero secrets or full host paths) cleanly; re-running immediately produces zero changes.

---

## 5. Schema Status, Required Future Enhancements, and Implementation Gaps

### 5.1 Implemented Database Schema (Verified Phase 0 + Phase 1B Stage 1)
Migrations `fc5fc3b6f6dc`, `84a9e3cf0a71`, and `864b337b90e9` already provide:
1. Worker lease/heartbeat columns (`worker_id`, `heartbeat_at`, `lease_expires_at`, `ix_ingestion_jobs_status_lease_expires`) and `attempt_number` uniqueness (`uq_ingestion_jobs_doc_attempt`) on `studyreg.ingestion_jobs`.
2. Durable pre-registration table `studyreg.upload_intents` with lease/worker check constraints.
3. `'degraded'` on `SourceDocument.processing_status` (`ck_source_documents_processing_status_valid`).
4. `'reconciliation'` and `'preview_repair'` on `IngestionEvent.event_type` (`ck_ingestion_events_event_type_valid`), plus `DocumentPage.extraction_metadata` (`JSONB`).

### 5.2 Future Schema Changes Required Before Full Worker & Degraded-Retrieval Rollout
Inspecting `src/studyreg/models/source_document.py`, `document_page.py`, and `ingestion_job.py` confirms that no ORM changes are made now, while explicit Alembic migrations are **required prerequisites** before worker implementation:
1. **Same-Document Committed-Corpus & Active Preview Generation Pointers (`studyreg.source_documents` & `studyreg.ingestion_jobs`):**
   - *Why `processing_status` and a simple FK are insufficient:* Currently, `SourceDocument.processing_status` (`pending | processing | completed | partial | degraded | failed`) does not distinguish whether a `'degraded'` document still holds a valid committed corpus vs. never-completed/unusable content. Moreover, a single-column FK from `source_documents.active_ingestion_job_id -> ingestion_jobs.id` does **not** prevent a `SourceDocument` from pointing to an `IngestionJob` belonging to a *different* `SourceDocument`.
   - *Required future migration (matching existing composite FK style in `Paragraph` / `Chunk`):*
     1. Add `UniqueConstraint("id", "source_document_id", name="uq_ingestion_jobs_id_source_doc")` on `studyreg.ingestion_jobs` (one does not exist yet in Phase 0/1B).
     2. Add nullable committed-state columns on `studyreg.source_documents`:
        - `active_ingestion_job_id UUID NULL` (`NULL` proves never-completed / invalid corpus; non-`NULL` identifies the active committed corpus job),
        - `last_committed_status VARCHAR(16) NULL` (`CHECK (last_committed_status IN ('completed', 'partial'))`),
        - `active_preview_generation VARCHAR(64) NULL`,
        - Paired consistency `CheckConstraint` requiring `(active_ingestion_job_id IS NULL AND last_committed_status IS NULL AND active_preview_generation IS NULL) OR (active_ingestion_job_id IS NOT NULL AND last_committed_status IS NOT NULL AND active_preview_generation IS NOT NULL)`.
     3. Add composite nullable foreign key on `studyreg.source_documents`:
        `ForeignKeyConstraint(["active_ingestion_job_id", "id"], ["studyreg.ingestion_jobs.id", "studyreg.ingestion_jobs.source_document_id"], ondelete="RESTRICT", name="fk_source_documents_active_job_same_doc", use_alter=True)`.
        Under PostgreSQL default `MATCH SIMPLE`, a `NULL` `active_ingestion_job_id` remains valid (`(NULL, doc_id)` skips FK check), while any non-`NULL` `active_ingestion_job_id` enforces at database level that the referenced job exists and belongs to **that exact same `SourceDocument`**.
   - *Circular DDL & ORM Implementation Notes:*
     - **Migration ordering:** Upgrade creates `uq_ingestion_jobs_id_source_doc` and adds the nullable columns on `source_documents` **before** creating `fk_source_documents_active_job_same_doc` (`use_alter=True` / explicit `op.create_foreign_key`); downgrade drops `fk_source_documents_active_job_same_doc` first, then the columns, then `uq_ingestion_jobs_id_source_doc`.
     - **Runtime insert ordering:** Transaction A creates `SourceDocument` with `active_ingestion_job_id = NULL` first and then creates `IngestionJob(source_document_id=doc.id)`, avoiding insert cycles; Transaction C sets `active_ingestion_job_id` after the job row exists.
     - **ORM mapping (`src/studyreg/models/`):** Configure `use_alter=True` on the circular `ForeignKeyConstraint` and configure any bidirectional active-job relationship with explicit `foreign_keys="[SourceDocument.active_ingestion_job_id, SourceDocument.id]"`, `post_update=True` (plus `overlaps` where `SourceDocument.id` is shared) so SQLAlchemy topological sorting handles creation, updates, and `ON DELETE RESTRICT` cleanly.
2. **Explicit Durable Job Purpose (`job_type`) and Single-Active-Job Index on `studyreg.ingestion_jobs` (Required Schema Prerequisite):**
   - *Why `processing_status` cannot choose Flow B vs. Flow C:* When `SourceDocument.processing_status = 'degraded'` and `active_ingestion_job_id IS NOT NULL`, both Re-Ingestion (Flow B) and Preview Repair (Flow C) match the document state. Silently picking a flow from `processing_status` is ambiguous and unsafe.
   - *Required future migration:*
     - Add `job_type VARCHAR(32) NOT NULL DEFAULT 'initial_ingestion'` with SQL constraint `CHECK (job_type IN ('initial_ingestion', 'reingestion', 'preview_repair'))` (and matching `StrEnum IngestionJobType` + `@validates("job_type")` in ORM). Upload Transaction A creates `'initial_ingestion'`; retry allocation preserves `job_type` unless escalated; admin re-ingest creates `'reingestion'`; Scenario B repair creates `'preview_repair'`. Workers select Flow A/B/C strictly from `job.job_type` and reject mismatched `(job_type, SourceDocument)` states.
     - Add partial unique index `uq_ingestion_jobs_one_active_per_doc` on `ingestion_jobs (source_document_id) WHERE status IN ('pending', 'processing')` so single-active-job exclusion does not depend solely on `SourceDocument` `FOR UPDATE` locking (preserving `uq_ingestion_jobs_doc_attempt`).

### 5.3 Non-Schema Code, Storage & Retrieval Gaps (Current `src/studyreg/`)
1. **No Worker Scratch, Preview-Generation, or Per-Job Writer-Lock Storage API:** `DocumentStorage` / `LocalDocumentStorage` currently implements `uploads/` staging (`SentinelFileLock` on `uploads/{upload_uuid}.lock`) and `documents/{version_id}/{doc_id}.pdf` only. Future storage API extensions are required for:
   - Job scratch directories `TEMP_STORAGE_DIR/jobs/{job_id}/`,
   - Attempt-specific immutable generation directories `DATA_DIR/pages/{source_document_id}/generations/{job_id}/`, and
   - Per-job exclusive non-blocking `SentinelFileLock` writer exclusion (`TEMP_STORAGE_DIR/jobs/{job_id}.lock`, kept external to `{job_id}/` and not immediately unlinked on release to preserve POSIX inode / Windows handle safety).
2. **Starvation-Free Candidate Batch Query Without Reservation (`IngestionJobRepository`):** `IngestionJobRepository` currently offers `claim_next_pending()` (which reserves via `FOR UPDATE SKIP LOCKED` before returning `job_id`) and `claim_by_id()`. To allow acquiring `TEMP_STORAGE_DIR/jobs/{job_id}.lock` **before** committing a DB lease without starving newer jobs behind contended older ones, add a read-only keyset-paginated `list_pending_candidate_batch(after_created_at=..., after_id=..., limit=...)` query (`ORDER BY created_at ASC, id ASC`, no `FOR UPDATE`, no reservation) paired with bounded per-worker contention backoff and existing `claim_by_id(..., reclaim_expired=False)`.
3. **Retrieval Eligibility Update for Degraded Documents (`src/studyreg/retrieval/` & `docs/RAG_PIPELINE_DESIGN.md`):** Planned retrieval filtering currently specifies `processing_status IN ('completed', 'partial')` (`docs/RAG_PIPELINE_DESIGN.md` Section 2 Stage 4–5). Future retrieval queries must allow `(processing_status IN ('completed', 'partial')) OR (processing_status = 'degraded' AND active_ingestion_job_id IS NOT NULL)` so preview-only `'degraded'` documents stay searchable while unusable/never-completed documents remain strictly excluded.
4. **No Derived-Content Repositories or Reverse-FK Cleanup Helper:** Repositories do not yet exist for `DocumentPage`, `Section`, `Paragraph`, `Table` (`document_tables`), `Chunk`, `ChunkElement`, or `ChunkEmbedding`.
5. **DB-Relative Lease Calculation Helper:** `_require_aware_lease()` (`src/studyreg/services/upload_intent_service.py`) checks `lease_expires_at <= _db_now(session)` (PostgreSQL time), but callers still construct the `datetime`. Adding a duration-based PostgreSQL server computation (`SELECT func.now() + make_interval(...)`) inside `IngestionJobLeaseService` avoids host clock skew entirely.
6. **Expired-Job Reclaim Sweep Separation:** `IngestionJobRepository.claim_next_pending()` selects only `status = 'pending'` (`reclaim_expired=False`); explicit sweep logic using `list_expired_jobs()` + `fail_job(reclaim_expired=True)` is not yet wired.
7. **No Worker/Retry Configuration Fields in `Settings`:** `Settings` currently exposes `MAX_WORKERS=2` and `CPU_THREAD_LIMIT=4`, without worker lease, heartbeat, poll interval, or max-attempt settings.
8. **No Extraction, OCR, Chunking, or Local Embedding Modules Yet:** `src/studyreg/ingestion/` contains only `__init__.py`, and local `EmbeddingProvider` (`intfloat/multilingual-e5-small`) is deferred.

---

## 6. Resource & Historical Versioning Guarantees

- **16 GB RAM / 2 GB VRAM / CPU-First:** Run Docling and E5 embeddings sequentially or with `MAX_WORKERS=2`, `CPU_THREAD_LIMIT=4`; never load multiple large models simultaneously; cap total local model/storage footprint under **10 GB**.
- **Historical Regulation Integrity:** `RegulationVersion` rows and their `SourceDocument`s are never overwritten on upload or re-ingestion of newer cohorts (`RESTRICT` FKs prevent orphaned history; `is_current` identifies the active cohort version without deleting prior ones).

---

## 7. Worker Execution, Lease Recovery, Retry Policy, and Reconciliation

This specification defines how the planned ingestion worker consumes `IngestionJob` rows created by `UploadOrchestrationService`, reuses `IngestionJobLeaseService` (`src/studyreg/services/lease_service.py`) and `IngestionEventAuditService` (`src/studyreg/services/ingestion_audit.py`), maintains strict filesystem/PostgreSQL isolation, and handles crashes without Redis or Celery.

### 7.1 Implemented Foundation vs. Planned Worker Stages

| Capability | Current Codebase Status | Primary Module / Artifact |
| --- | --- | --- |
| Upload staging, immutable PDF promotion, SHA-256 verification | **Implemented** | `src/studyreg/storage/local.py`, `permanent.py`, `staging.py` |
| Durable `upload_intents`, Transaction A (`SourceDocument` + `IngestionJob` #1), ambiguous commit recovery | **Implemented** | `src/studyreg/services/upload_orchestration.py`, `document_registration.py` |
| Protected upload route (`POST /api/v1/admin/documents/upload`) | **Implemented** | `src/studyreg/api/routes/documents.py` |
| Atomic job lease claim (`SKIP LOCKED`), renewal, completion, failure, expiry listing | **Implemented** | `src/studyreg/services/lease_service.py`, `repositories/ingestion_job.py` |
| `SourceDocument` conditional status update & append-only sanitized audit events | **Implemented** | `src/studyreg/repositories/source_document.py`, `services/ingestion_audit.py` |
| Job scratch (`jobs/{job_id}/`), immutable preview generations, per-job `.lock`, keyset candidate batch query, DB-clock lease helpers, & worker `Settings` | **Implemented (Stage 2C-C2)** | `src/studyreg/storage/job_scratch.py`, `preview_generations.py`, `locking.py`, `repositories/ingestion_job.py`, `services/lease_service.py`, `config/settings.py` |
| Worker runner loop, lease heartbeat, Flows A/B/C cutover, `RetryAllocationService`, & `ReconciliationService` (`--dry-run` CLI) | **Implemented (Stage 2C-C3)** | `src/studyreg/worker/` (`executor.py`, `heartbeat.py`, `runner.py`, `retry.py`, `reconciliation.py`), `scripts/reconcile_storage.py` |
| Page classification, PyMuPDF/Tesseract OCR/Docling gate, chunking, local E5 embeddings, derived repositories | **Planned (Later)** | `src/studyreg/ingestion/`, `providers/embeddings/`, `repositories/` |

### 7.2 Worker Lifecycle Diagram

```mermaid
flowchart TD
    Poll["1. Read-Only Keyset Batch Candidate Lookup over created_at, id"] --> Found{"Unbacked-Off Candidate Left in Bounded Scan?"}
    Found -- "No" --> Reclaim["Reclaim Expired DB Leases via func.now()"]
    Reclaim --> Sleep["Sleep Poll Interval"] --> Poll
    Found -- "Yes" --> LockJob["2a. Non-Blocking Acquire TEMP_STORAGE_DIR/jobs/job_id.lock"]
    LockJob -- "Lock Held" --> SkipCache["Record Bounded Local Backoff; Advance Cursor/Candidate"] --> Found
    LockJob -- "Locked" --> TxB["2b. Transaction B: Conditional claim_by_id + Validate job_type & Same-Doc State"]
    TxB -- "Claim Race Lost" --> RelRace["Release .lock Without Writes; Advance Candidate"] --> Found
    TxB -- "State Mismatch" --> TxFInvalid["Fail Job INVALID_JOB_DOCUMENT_STATE + Release .lock"] --> Poll
    TxB -- "Claimed" --> VerifyPDF["3. Begin Physical Writes & Verify Immutable Source PDF SHA-256"]
    VerifyPDF --> Compute["4. Off-Transaction Compute or Preview Repair + Stage Previews"]
    Compute --> Heartbeat["Periodic Short DB-Clock Lease Renewal + Stop Check"]
    Heartbeat -- "Lease Lost" --> Abort["Abort Compute, Purge Job Scratch, Release .lock, Preserve DB"]
    Heartbeat -- "OK" --> Compute
    Compute -- "Compute Error" --> TxF["Transaction F: Fail Job + Purpose-Safe Document Status + Audit"]
    Compute -- "Success" --> Promote["5. Write Immutable Generation DATA_DIR/pages/doc_id/generations/job_id/"]
    Promote -- "Promotion Error" --> TxF
    Promote -- "Promoted" --> TxC["6. Transaction C: Fence Job, Apply Flow A/B/C Cutover, Activate Same-Doc Job & Complete"]
    TxC -- "Rollback" --> TxF
    TxC -- "Ambiguous Commit" --> VerifyCommit["Fresh Session Inspect: Completed -> PostCheck; Active Lease -> TxF; Else Preserve"]
    TxC -- "Committed" --> PostCheck["7. Verify Active Generation Previews & Purge TEMP_STORAGE_DIR/jobs/job_id"]
    PostCheck -- "Missing/Corrupt Preview" --> Degrade["Flag Document degraded & Emit PREVIEW_REPAIR Event"]
    PostCheck -- "Verified" --> ReleaseLock["8. Release Per-Job .lock Without Unlinking"] --> Done["9. Ready for Next Job"]
    TxF --> CleanupScratch["Purge Job Scratch & Release .lock"] --> Done
```

### 7.3 Explicit Job Purposes (`job_type`), Degraded Retrieval Policy, and State-Transition Table

Every `IngestionJob` carries a required, durable purpose **`job_type`** (`'initial_ingestion' | 'reingestion' | 'preview_repair'`, Section 5.2 prerequisite). Workers determine Flow A/B/C **strictly from `job.job_type`** and validate the parent `SourceDocument` state explicitly—**never** inferring a flow from `processing_status` alone, and **rejecting** invalid `(job_type, SourceDocument)` combinations (failing the misconfigured job cleanly with `INVALID_JOB_DOCUMENT_STATE` without altering committed corpus rows):

1. **Flow A — `job_type = 'initial_ingestion'` (Never-Completed Document):**
   - **Valid Parent Precondition:** `active_ingestion_job_id IS NULL AND processing_status IN ('pending', 'failed')`. (Rejected if `active_ingestion_job_id IS NOT NULL`.)
   - **Transaction B (Claim):** Claims `job_id` conditionally (`claim_by_id`) and updates `SourceDocument` (`expected_statuses=('pending', 'failed')` AND `active_ingestion_job_id IS NULL` → `processing_status = 'processing'`).
   - **Transaction C (Completion):** Requires `complete_job()` + `job.job_type == 'initial_ingestion'` + `SourceDocument` (`processing_status == 'processing' AND active_ingestion_job_id IS NULL`); inserts all derived rows + preview generation metadata; sets `active_ingestion_job_id = job.id`, `active_preview_generation = str(job.id)`, `last_committed_status = 'completed' | 'partial'`, and `processing_status = 'completed' | 'partial'`.
   - **Transaction F (Failure):** Requires `fail_job()` + `update_processing_status(..., processing_status='failed', expected_statuses=('processing',))` (leaving `active_ingestion_job_id IS NULL`).

2. **Flow B — `job_type = 'reingestion'` (Replacing an Existing Committed Corpus):**
   - **Valid Parent Precondition:** `active_ingestion_job_id IS NOT NULL AND processing_status IN ('completed', 'partial', 'degraded')`. (Rejected if `active_ingestion_job_id IS NULL` — re-parse of a never-completed document must use `'initial_ingestion'`.)
   - **Transaction B (Claim):** Claims **only** `job_id` (`'pending' -> 'processing'`), verifying parent satisfies `active_ingestion_job_id IS NOT NULL AND processing_status IN ('completed', 'partial', 'degraded')`. **Never changes `SourceDocument.processing_status`**; committed corpus and active preview generation remain intact during compute.
   - **Off-Transaction Compute & Generation:** Writes only into `TEMP_STORAGE_DIR/jobs/{new_job_id}/` and new immutable `DATA_DIR/pages/{source_document_id}/generations/{new_job_id}/`.
   - **Transaction C (Atomic Replacement Cutover):** Inside one transaction: fences with `complete_job()`, verifies `job.job_type == 'reingestion'` and `active_ingestion_job_id IS NOT NULL AND processing_status IN ('completed', 'partial', 'degraded')`, deletes prior derived child rows in reverse FK order, inserts replacement `DocumentPage`..`ChunkEmbedding` referencing `new_job_id`, sets `active_ingestion_job_id = new_job.id`, `active_preview_generation = str(new_job.id)`, `last_committed_status = 'completed' | 'partial'`, and `processing_status = 'completed' | 'partial'`, then commits.
   - **Transaction F (Failed Re-Ingestion):** Transitions **only** `IngestionJob` (`'processing' -> 'failed'`) + appends `IngestionEvent(FAILED, 'failed')`. **Never changes `SourceDocument.processing_status` to `'failed'`** and never deletes prior committed rows or the active preview generation.

3. **Flow C — `job_type = 'preview_repair'` (Degraded Recovery for Missing/Corrupted Previews Only):**
   - **Valid Parent Precondition:** `active_ingestion_job_id IS NOT NULL AND processing_status == 'degraded' AND last_committed_status IN ('completed', 'partial')`. (Rejected if `active_ingestion_job_id IS NULL` or `processing_status != 'degraded'`.)
   - **Transaction B (Claim):** Claims **only** `job_id` (`'pending' -> 'processing'`), verifying parent satisfies `active_ingestion_job_id IS NOT NULL AND processing_status == 'degraded'` **without modifying `SourceDocument.processing_status`**.
   - **Off-Transaction Preview Repair:** Verifies immutable source PDF SHA-256, checks committed `DocumentPage` count/corpus validity (escalating to invalid-corpus handling if derived text itself is corrupted), renders 150 DPI PNGs from the PDF into a fresh repair generation `DATA_DIR/pages/{source_document_id}/generations/{repair_job_id}/`, and hashes every PNG.
   - **Transaction C (Preview Restoration Cutover):** Fences with `complete_job()`, verifies `job.job_type == 'preview_repair'` and `active_ingestion_job_id IS NOT NULL AND processing_status == 'degraded'`, preserves existing `Section`/`Paragraph`/`Table`/`Chunk`/`ChunkEmbedding` rows intact, updates ONLY `DocumentPage.extraction_metadata` (`preview_generation`, `preview_storage_key`, `preview_sha256`) + `active_preview_generation = str(repair_job.id)`, restores `SourceDocument.processing_status = last_committed_status` (`'completed'` or `'partial'`), and appends `IngestionEvent(PREVIEW_REPAIR, 'succeeded')`.
   - **Transaction F (Failed Preview Repair):** Transitions **only** `IngestionJob` (`'processing' -> 'failed'`) + appends `IngestionEvent(PREVIEW_REPAIR, 'failed')` & `IngestionEvent(FAILED, 'failed')`. **Preserves `SourceDocument.processing_status = 'degraded'`, committed derived rows, and any remaining valid previews—never downgrades to `'failed'`.**

#### Degraded-Document Retrieval and Preview Policy
- **Searchable Text When Preview-Degraded:** When a document transitions to `'degraded'` solely because preview PNGs are missing or corrupted (Scenario B), its committed `Paragraph`/`Table`/`Chunk`/`ChunkEmbedding` corpus remains valid and **remains searchable**. When `src/studyreg/retrieval/` is implemented, retrieval queries must filter by `(processing_status IN ('completed', 'partial')) OR (processing_status = 'degraded' AND active_ingestion_job_id IS NOT NULL)` (future update aligned with [RAG_PIPELINE_DESIGN.md](./RAG_PIPELINE_DESIGN.md)).
- **Independent Preview Failure Handling:** Even when text retrieval succeeds on a `'degraded'` document, `GET /api/v1/documents/{id}/pages/{p}/preview` independently validates the resolved committed generation PNG and returns safe `404` / `503` without serving corrupted/empty bytes, while Q&A citations report `page_preview_available = false`.
- **Normal State Restoration:** Completing **Flow C** restores `SourceDocument.processing_status` from `'degraded'` back to `'completed'` (or `'partial'`).
- **Invalid / Unusable Derived Content:** If verification discovers derived rows (`DocumentPage`..`ChunkEmbedding`) or the source PDF are genuinely invalid/incomplete/unusable, clear `active_ingestion_job_id = NULL` / set `processing_status = 'failed'` (removing the document from retrieval eligibility) rather than serving corrupted evidence as `'degraded'`.

| Entity, Flow & Current State | Target State | Trigger / Actor | Required DB Fencing Predicate | Side Effects & Constraints |
| --- | --- | --- | --- | --- |
| `IngestionJob` (any `job_type`): `'pending'` (`worker_id IS NULL`) | `'processing'` | Worker `claim_job(..., reclaim_expired=False)` after acquiring `jobs/{job_id}.lock` | `id = :job_id AND status = 'pending' AND worker_id IS NULL AND lease_expires_at IS NULL` | Sets `worker_id`, `started_at = COALESCE(started_at, now())`, `heartbeat_at = now()`, `lease_expires_at > now()`. |
| `SourceDocument` (Flow A `initial_ingestion`): `'pending'` \| `'failed'` (`active_ingestion_job_id IS NULL`) | `'processing'` | Worker Tx B | `id = source_document_id AND processing_status IN ('pending', 'failed') AND active_ingestion_job_id IS NULL` | Fails claim/Tx B cleanly if `active_ingestion_job_id IS NOT NULL`. |
| `SourceDocument` (Flow B `reingestion`): committed corpus | Unchanged (`'completed'` \| `'partial'` \| `'degraded'`) | Worker Tx B | `id = source_document_id AND processing_status IN ('completed', 'partial', 'degraded') AND active_ingestion_job_id IS NOT NULL` | Verifies parent committed state without hiding live corpus; rejects if `active_ingestion_job_id IS NULL`. |
| `SourceDocument` (Flow C `preview_repair`): `'degraded'` | Unchanged (`'degraded'`) | Worker Tx B | `id = source_document_id AND processing_status = 'degraded' AND active_ingestion_job_id IS NOT NULL` | Keeps valid corpus searchable during PNG repair; rejects if `active_ingestion_job_id IS NULL` or status != `'degraded'`. |
| `IngestionJob`: `'processing'` | `'processing'` (renewed) | Worker `renew_job_lease()` | `status = 'processing' AND worker_id = :wid AND lease_expires_at > now()` | Updates `heartbeat_at = now()` and DB-relative `lease_expires_at`; raises `LeaseOwnershipError` on expiry/loss. |
| `IngestionJob`: `'processing'` | `'completed'` | Worker `complete_job()` (Tx C) | `status = 'processing' AND worker_id = :wid AND lease_expires_at > now()` | Sets `completed_at = greatest(now(), started_at)`, clears `worker_id` & `lease_expires_at`. |
| `SourceDocument` (Flow A `initial_ingestion`): `'processing'` | `'completed'` \| `'partial'` | Worker Tx C | `id = source_document_id AND processing_status = 'processing' AND active_ingestion_job_id IS NULL` | Commits first corpus; composite FK `fk_source_documents_active_job_same_doc` enforces `active_ingestion_job_id` belongs to this `SourceDocument`; sets `last_committed_status`, `active_preview_generation`, `page_count`. |
| `SourceDocument` (Flow B `reingestion`): committed corpus | `'completed'` \| `'partial'` | Worker Tx C | `id = source_document_id AND processing_status IN ('completed', 'partial', 'degraded') AND active_ingestion_job_id IS NOT NULL` | Atomically swaps derived rows, same-document `active_ingestion_job_id`, `last_committed_status`, and `active_preview_generation`. |
| `SourceDocument` (Flow C `preview_repair`): `'degraded'` | Restored `last_committed_status` (`'completed'` \| `'partial'`) | Worker Tx C | `id = source_document_id AND processing_status = 'degraded' AND active_ingestion_job_id IS NOT NULL` | Updates preview generation metadata (`DocumentPage.extraction_metadata` + `active_preview_generation`) while preserving existing same-document `active_ingestion_job_id` & derived text/chunks. |
| `IngestionJob`: `'processing'` | `'failed'` | Worker `fail_job(worker_id=...)` (Tx F) | `status = 'processing' AND worker_id = :wid AND lease_expires_at > now()` | Records sanitized `error_code`/`sanitized_error_message`; clears lease ownership. |
| `IngestionJob`: `'processing'` (expired) | `'failed'` | Reconciler `fail_job(reclaim_expired=True)` | `status = 'processing' AND lease_expires_at IS NOT NULL AND lease_expires_at <= now()` | Immediate DB lease recovery (`error_code = 'WORKER_LEASE_EXPIRED'`); Flow B/C leaves `SourceDocument` committed state intact. |
| `SourceDocument` (Flow A `initial_ingestion`): `'processing'` | `'failed'` | Worker Tx F / Reconciler | `id = source_document_id AND processing_status = 'processing' AND active_ingestion_job_id IS NULL` | Flow A only; Flow B/C **never** downgrade committed docs to `'failed'`. |
| `SourceDocument`: `'completed'` \| `'partial'` (`active_ingestion_job_id IS NOT NULL`) | `'degraded'` | Post-commit check / Reconciler (Scenario B) | `id = source_document_id AND processing_status IN ('completed', 'partial')` | Preview-only degradation preserving valid derived corpus; emits `PREVIEW_REPAIR`. |
| Any eligible doc with zero active jobs | New `IngestionJob` (`attempt_number + 1`, explicit `job_type`, `'pending'`) | Bounded auto-retry or admin re-ingest | Parent `SourceDocument` locked `FOR UPDATE`; zero jobs with `status IN ('pending', 'processing')` (plus future partial unique index) | Preserves historical failed jobs, `ingestion_events`, and any committed Flow B/C corpus. |

### 7.4 Transaction Boundary Table

| Execution Phase | DB Transaction Open? | Operations Allowed | Fencing / Safety Rule |
| --- | --- | --- | --- |
| **1. Keyset Candidate Lookup** | Short read-only batch | Keyset query `(created_at, id) > (:after_ts, :after_id)` over unleased `'pending'` jobs (`LIMIT 10`, up to `MAX_SCAN_BATCHES_PER_POLL` batches per poll), filtering locally backed-off contended IDs | Zero `FOR UPDATE` row locks, zero job reservation, and closes immediately between batches so older contended jobs never starve newer jobs. |
| **2. Per-Job Lock Acquisition** | **No** | Acquire non-blocking exclusive `SentinelFileLock` on `TEMP_STORAGE_DIR/jobs/{job_id}.lock` | On lock failure, skips candidate with local backoff and performs zero DB mutations; protects physical directories once claimed. |
| **3. Transaction B (Claim & Purpose Check)** | Yes (short, single commit) | `claim_job(job_id, reclaim_expired=False)`, validate `(job.job_type, SourceDocument)` precondition, conditional `SourceDocument` update (Flow A → `'processing'`; Flow B/C unchanged), `record_event(..., 'started')` | Atomic `UPDATE ... WHERE status='pending' AND worker_id IS NULL`; if race lost, releases `.lock` without disk writes and retries next candidate. |
| **4. Off-Transaction Compute & Staging** | **No** (DB sessions closed) | Create `TEMP_STORAGE_DIR/jobs/{job_id}/`, verify PDF SHA-256 (`verify_permanent_file()`), Flow A/B triage/OCR/chunk/embed or Flow C page check + 150 DPI PNG staging | Zero PostgreSQL locks held during slow CPU/GPU work; protected physically by `jobs/{job_id}.lock`. |
| **Lease Heartbeat Transaction** | Yes (short, periodic) | Compute `new_lease_expires_at` relative to DB `func.now()`, call `renew_job_lease()` | Short dedicated session; any `LeaseOwnershipError` triggers immediate cooperative abort. |
| **5. Generation Promotion** | **No** (DB sessions closed) | Write staged PNGs into immutable `DATA_DIR/pages/{source_document_id}/generations/{job_id}/page_{p:04d}.png` | Executed while holding `jobs/{job_id}.lock`; never writes into another job's generation or deletes prior active generations. |
| **6. Transaction C (Completion)** | Yes (atomic commit) | Fence via `complete_job()`; enforce `job_type` + `SourceDocument` precondition; Flow A/B swap/insert `DocumentPage`..`ChunkEmbedding` (reverse FK delete on Flow B); Flow C update page preview metadata only; update `SourceDocument` status & active pointers; append `IngestionEvent`; `commit()` | `complete_job()` fences stale workers in SQL (`worker_id` + `lease_expires_at > func.now()`), rolling back all writes if ownership was lost. |
| **7. Post-Commit Verification & Purge** | Short read/audit only if degraded | Confirm newly activated generation PNGs exist/readable/non-empty; purge `TEMP_STORAGE_DIR/jobs/{job_id}/`; release `jobs/{job_id}.lock` | Missing preview after commit triggers Scenario B `'degraded'` transition without claiming Transaction C rolled back. |
| **Transaction F (Failure Recording)** | Yes (short, separate commit) | `fail_job(worker_id=..., error_code=..., error_message=...)`; Flow A sets `'processing' -> 'failed'`; Flow B/C preserve committed status, corpus rows, & active generation; append `IngestionEvent` | Runs only if worker still owns active lease; omits secrets/paths/PII. |
| **Ambiguous Commit Outcome** | Fresh read-only check | Open fresh `db_session()` and inspect `IngestionJob.status` & `lease_expires_at` (`populate_existing=True`) | **Never blindly repeat Transaction C.** See Section 7.5(7) & Section 7.7. |

### 7.5 Lease Ownership, Clock Authority, Candidate Locking, and Ambiguous Commit Fencing

1. **Worker Identity & Generation:** Each worker process generates one startup identity formatted as `worker-{sanitized_host}-{pid}-{uuid4_hex_8}` (`validate_optional_worker_id()`, `<= 128` printable ASCII chars, zero secrets). Process restarts generate fresh IDs.
2. **Proposed Lease & Heartbeat Cadence (Not Yet in `Settings`):** `WORKER_LEASE_SECONDS = 300`, `WORKER_HEARTBEAT_INTERVAL_SECONDS = 60` (`<= lease_duration / 3`), `WORKER_POLL_INTERVAL_SECONDS = 2` (with jitter).
3. **Database Clock Authority (`func.now()` vs. Host Clock):**
   - Inspecting `IngestionJobRepository` and `_require_aware_lease()` (`src/studyreg/services/upload_intent_service.py`) confirms PostgreSQL server time (`func.now()`) governs all lease predicates (`lease_expires_at > func.now()`, `<= func.now()`, `heartbeat_at = func.now()`, `started_at`, `completed_at`). `_require_aware_lease()` validates `tzinfo`/`utcoffset` and checks `lease_expires_at > _db_now(session)`.
   - **Required rule:** Worker claim and renewal calls must compute `new_lease_expires_at` relative to a timestamp queried from PostgreSQL (`SELECT func.now()`) rather than trusting local Windows 11 clock alignment, and Python-side validators must never compare a DB-relative expiry against host `datetime.now()` to reject valid leases. All renewal, reclaim (`fail_job(reclaim_expired=True)`), completion (`complete_job()`), and failure transitions enforce consistent SQL `func.now()` boundary predicates.
4. **Starvation-Free Candidate Selection, Lock-Before-Claim, and Bounded Contention Backoff:**
   - Because `TEMP_STORAGE_DIR/jobs/{job_id}.lock` requires a `job_id` and older contended jobs must never starve newer pending jobs, the worker uses **keyset-paginated read-only scanning + bounded local backoff**:
     1. Prune expired entries from a bounded in-memory `contended_backoff` map (`MAX_CONTENDED_BACKOFF_CACHE = 256` entries with FIFO/oldest-expiry eviction; jittered exponential cooldown e.g. `1s -> 2s -> 4s -> 8s`, capped at `30s`).
     2. Iterate deterministic keyset batches using short, immediately closed read-only queries `list_pending_candidate_batch(after_created_at, after_id, limit=10)` ordered by `(created_at ASC, id ASC)` (`WHERE status = 'pending' AND worker_id IS NULL AND lease_expires_at IS NULL AND (created_at, id) > (:after_ts, :after_id)`), bounded to at most `MAX_SCAN_BATCHES_PER_POLL = 10` batches (up to 100 candidates) per poll cycle with **no `FOR UPDATE` lock and no job reservation**. **Cross-cycle cursor preservation:** If a poll cycle stops at `MAX_SCAN_BATCHES_PER_POLL` without claiming a job and before reaching end-of-queue (`len(batch) == limit`), the worker **retains `(cursor_created_at, cursor_id)` for the next poll cycle** rather than resetting to `(None, None)`, wrapping back to `(None, None)` once end-of-queue is reached (`len(batch) < limit` or empty batch) so candidates beyond the first scan window are never starved.
     3. Skip any returned candidate still cooling down in `contended_backoff`; for each remaining candidate, attempt non-blocking `SentinelFileLock` on `TEMP_STORAGE_DIR/jobs/{job_id}.lock`.
     4. If `.lock` fails, record/refresh bounded backoff in `contended_backoff` without altering DB state and **continue to the next candidate / next keyset batch** within the poll cycle (so contended head-of-line jobs never block subsequent pending jobs).
     5. If `.lock` succeeds, execute Transaction B `claim_job(job_id, reclaim_expired=False)`. If another worker claimed it first (`LeaseOwnershipError`/`InvalidStateTransitionError`), roll back Transaction B cleanly, release `.lock` without unlinking, and continue advancing through the remaining candidates/batches (sleeping with jitter only after scanning available batches with no successful claim).
   - **Why all concurrency and liveness guarantees hold:** (a) *Two workers cannot process the same job* because conditional `UPDATE ... WHERE status = 'pending' AND worker_id IS NULL` succeeds for at most one worker before any disk writes occur; (b) *a worker cannot hold a DB lease while blocked on a filesystem lock* because `.lock` acquisition is non-blocking and finishes **before** Transaction B grants a lease; (c) *reconciliation cannot delete files while a live worker writes* because the winning worker holds `jobs/{job_id}.lock` before creating `jobs/{job_id}/` or `generations/{job_id}/`; (d) *older contended jobs cannot starve newer jobs* because keyset pagination advances smoothly past contended batches within bounded scan & memory limits.
   - **Expiry vs. cleanup grace separation:** Lease expiration (`lease_expires_at <= func.now()`) authorizes **immediate** DB fencing and job reclaim via `list_expired_jobs()` + `fail_job(reclaim_expired=True)`. Conversely, deleting scratch directories and unreferenced preview generations waits for **all three** of: terminal/missing DB state (no active lease), filesystem grace window (`mtime >= grace_threshold`), **and** non-blocking lock acquisition on `TEMP_STORAGE_DIR/jobs/{job_id}.lock`. No retry job may start while any prior job for `source_document_id` remains `'pending'` or `'processing'`.
5. **Per-Job Filesystem Writer-Exclusion Lock (`SentinelFileLock` Role Separation):** DB leases (`IngestionJobLeaseService`) govern logical job ownership and DB mutations; per-job OS locks (`TEMP_STORAGE_DIR/jobs/{job_id}.lock`, released without unlinking the sentinel inode) prevent physical deletion races when a live OS process outlives an expired DB lease or stalls during writes. Reconcilers acquire `{job_id}.lock` non-blockingly before deleting `jobs/{job_id}/` or unreferenced `generations/{job_id}/` and skip immediately if held, inaccessible, or uncertain; zero-byte `.lock` files are reclaimed only in a delayed cold sweep (`>= 24 hours`) after artifacts are removed.
6. **Heartbeat Failure & Cooperative Cancellation:** If `renew_job_lease()` raises `LeaseOwnershipError` (`LOST_LEASE_OWNERSHIP` or `LEASE_EXPIRED`), `InvalidStateTransitionError`, or `EntityNotFoundError`, the worker immediately sets a stop flag, aborts extraction/embedding cleanly, skips preview generation promotion and Transaction C, purges only its own `TEMP_STORAGE_DIR/jobs/{job_id}/` (while still holding `{job_id}.lock`), and releases `{job_id}.lock` without altering another worker's reclaimed DB state or preview generation. (SQL `complete_job()` fencing also rolls back Transaction C if ownership was lost.)
7. **Ambiguous Transaction C Commit Outcome:** If `session.commit()` raises `SQLAlchemyError` on Transaction C:
   - **Never blindly repeat Transaction C.** Open a fresh `db_session()` and inspect `IngestionJob` (`populate_existing=True`):
     - If `IngestionJob.status == 'completed'`: Transaction C committed—proceed with post-commit preview verification and `TEMP_STORAGE_DIR/jobs/{job_id}/` cleanup, then release `{job_id}.lock`.
     - If `IngestionJob.status == 'processing'`, `worker_id == self.worker_id`, and `lease_expires_at > func.now()`: execute Transaction F (`fail_job(..., error_code='AMBIGUOUS_COMMIT_OUTCOME')`, honoring Flow A vs. Flow B/C `SourceDocument` preservation), purge scratch, and release `{job_id}.lock`.
     - If lease ownership was lost, lease expired, or the fresh DB check errors: **do not** run Transaction F, **do not** modify/activate/delete any preview generation, release `{job_id}.lock` cleanly after exiting writers stop, and defer recovery to lease-based reconciliation.

### 7.6 Retry Policy Proposal

Because no retry columns/settings exist yet on `Settings` or `IngestionJob`, the following explicit policy is proposed for implementation in the worker/retry stage:

1. **Bounded Attempt Limit:** `INGESTION_MAX_ATTEMPTS = 3` (initial upload creates `attempt_number = 1`; at most 2 automatic retries for `attempt_number = 2, 3`). Manual admin retries via future `POST /api/v1/admin/documents/{id}/reingest` increment `attempt_number` explicitly beyond automatic bounds only when triggered by an administrator.
2. **Error Classification (Automatic Retry Eligibility):**
   - **Retryable (Transient Infrastructure/Worker Faults):** `WORKER_LEASE_EXPIRED`, `DB_TRANSIENT_ERROR`, `STORAGE_IO_TRANSIENT`, `PROVIDER_TIMEOUT`, `PROVIDER_UNAVAILABLE`.
   - **Non-Retryable (Permanent Content/Integrity/Configuration Faults):** `SOURCE_PDF_MISSING`, `SOURCE_PDF_CHECKSUM_MISMATCH`, `CORRUPT_OR_ENCRYPTED_PDF`, `PDF_TOO_LARGE_FOR_BUDGET`, `UNSUPPORTED_PDF_STRUCTURE`, `INVALID_JOB_DOCUMENT_STATE`. Non-retryable failures move immediately to terminal `'failed'` (preserving committed Flow B/C corpus if applicable) without spending remaining auto-retry attempts.
3. **Immutable History & Explicit-Purpose Retry Creation:**
   - Retries **never** mutate historical failed `IngestionJob` rows or delete append-only `IngestionEvent` records.
   - Retry creation locks the parent `SourceDocument` (`for_update=True`), verifies no job exists for `source_document_id` with `status IN ('pending', 'processing')`, queries `MAX(attempt_number)`, validates the parent state against the explicit `job_type`, and inserts `IngestionJob(attempt_number = max_attempt + 1, job_type=..., status='pending')`:
     - In **Flow A** (`job_type = 'initial_ingestion'`, `active_ingestion_job_id IS NULL`), transitions `SourceDocument` to `'pending'` (or keeps `'failed'` until Tx B claims `'processing'`).
     - In **Flow B** (`job_type = 'reingestion'`, `active_ingestion_job_id IS NOT NULL`), preserves `SourceDocument.processing_status`, committed derived rows, and active preview generation until replacement Transaction C succeeds.
     - In **Flow C** (`job_type = 'preview_repair'`, `active_ingestion_job_id IS NOT NULL`, `processing_status == 'degraded'`), preserves `'degraded'`, committed derived rows, and remaining valid previews until repair Transaction C succeeds.
   - Inside Transaction C of **Flow B** only, existing committed derived rows are deleted in reverse FK dependency order (`chunk_embeddings` → `chunk_elements` → `chunks` → `document_tables` → `paragraphs` → `sections` → `document_pages`) before inserting replacement rows so `ON DELETE RESTRICT` stays satisfied. (**Flow C** leaves derived prose/table/chunk rows untouched.)

### 7.7 Worker Failure and Recovery Matrix

| Scenario | Database & Filesystem Outcome | Required Recovery Behavior |
| --- | --- | --- |
| **Candidate lock held during selection (head-of-line contention)** | Candidate `jobs/{job_id}.lock` held by another live writer or reconciler; later pending jobs queued behind it. | Worker skips candidate immediately with **zero** DB writes/leases, records bounded local backoff (capped cache size & TTL), and advances its read-only keyset cursor `(created_at, id)` to inspect subsequent pending batches without starving newer jobs. |
| **Candidate claim race lost after locking `.lock`** | Worker acquired `.lock` for a candidate, but another worker claimed `job_id` in Transaction B first. | Conditional `claim_job()` fails cleanly before creating any job files; worker rolls back Tx B, releases `.lock` without unlinking, and advances to the next keyset candidate. |
| **Invalid `(job_type, SourceDocument)` precondition** | Mismatched `job_type` vs. `active_ingestion_job_id` / `processing_status` encountered at Transaction B or Transaction C. | Reject explicitly (never silently fall back from `processing_status`): fail job with `INVALID_JOB_DOCUMENT_STATE` without overwriting any committed corpus, release `.lock`. |
| **Worker crashes after claiming a job** | `IngestionJob` stays `'processing'` with non-null `worker_id` & `lease_expires_at`; OS releases `jobs/{job_id}.lock`; no derived DB writes committed. | Once `lease_expires_at <= func.now()`, recovery lists expired job via `list_expired_jobs()`, calls `fail_job(reclaim_expired=True, error_code='WORKER_LEASE_EXPIRED')` (Flow A sets `'failed'`; Flow B/C keep committed status), and allocates `attempt_number + 1` preserving `job_type`; reconciler cleans `jobs/{job_id}/` after grace window + `.lock` verification. |
| **Worker crashes during extraction / OCR / embedding** | Immutable PDF & any committed corpus/generation untouched; partial scratch in `jobs/{job_id}/`; OS releases `jobs/{job_id}.lock`. | Reclaim expired DB lease immediately via `func.now()`, preserve committed corpus/generations, and delete `jobs/{job_id}/` only after `.lock` acquires + grace window elapses. |
| **Live stalled worker keeps writing after DB lease expires** | `IngestionJob` lease expired/reclaimed in DB; stalled local process still holds `TEMP_STORAGE_DIR/jobs/{job_1_id}.lock` and may write `generations/{job_1_id}/`. | Reconciliation checks `jobs/{job_1_id}.lock` non-blockingly, sees it is held, and **skips physical cleanup** even if lease expired and `mtime` is old. SQL `complete_job()` blocks stale Transaction C, and generation isolation prevents harming any other attempt or active generation. |
| **Worker loses lease during processing or promotion** | `job_1_id` reclaimed by another worker; stale worker writes only to `generations/{job_1_id}/`. | `renew_job_lease()` raises `LeaseOwnershipError` and `complete_job()` fences Transaction C (`rowcount != 1`). Slow worker aborts compute, cleans only its own `jobs/{job_1_id}/` under `.lock`, releases `.lock`, and leaves `generations/{job_1_id}/` unreferenced. |
| **Transaction C fails deterministically** | PostgreSQL rolls back Transaction C; prior commits & prior active generation stay intact; `generations/{job_id}/` stays unreferenced. | Worker executes short **Transaction F** (`fail_job` + `IngestionEvent(FAILED)`: Flow A → `'failed'`; Flow B → stays `'completed'`/`'partial'`/`'degraded'`; Flow C → stays `'degraded'`), cleans `jobs/{job_id}/`, and releases `.lock`. Unreferenced `generations/{job_id}/` is reconciled after grace + `.lock` check. |
| **Transaction C commit acknowledgment is ambiguous (`SQLAlchemyError`)** | DB commit may or may not have landed; `generations/{job_id}/` exists on disk. | **Never blindly repeat Transaction C.** Open fresh `db_session()` and inspect `IngestionJob`: (a) `'completed'` → verify active generation & purge scratch; (b) `'processing'` with own unexpired lease → run Transaction F (`AMBIGUOUS_COMMIT_OUTCOME`, honoring Flow A/B/C rules); (c) lost ownership or uncertain → leave DB & generation untouched and release `.lock` for reconciliation. |
| **Transaction C commits, worker crashes before cleanup** | DB shows `completed`; active `generations/{job_id}/` live; `jobs/{job_id}/` leftover; OS releases `.lock`. | Reconciler verifies active generation + PDF, preserves them, acquires `.lock` non-blockingly, purges `jobs/{job_id}/`, and may purge older superseded generations past grace + `.lock` check. |
| **Preview promotion partially succeeds** | Scenario A: Tx C failed (`generations/{job_id}/` unreferenced). Scenario B: Tx C committed while active generation files are missing/corrupt. | Scenario A: preview reads resolve only committed generation pointers, never unreferenced directories. Scenario B: valid derived corpus remains searchable under degraded-retrieval policy while previews return `404`/`503`; reconciliation flags `'degraded'`, preserves derived rows, and enqueues **`job_type = 'preview_repair'` (Flow C)** into `generations/{repair_job_id}/`. |
| **Flow C (`preview_repair`) fails** | `active_ingestion_job_id` & derived corpus remain valid; repair `IngestionJob` transitions to `'failed'`. | **Never downgrades `SourceDocument` to `'failed'`** and never deletes committed derived rows or remaining valid previews. Document stays `'degraded'` for subsequent repair retry while valid text stays searchable. |
| **Worker crashes during Transaction F (failure recording)** | `IngestionJob` stays `'processing'` until `lease_expires_at <= func.now()`; OS releases `.lock`. | Immediate DB expiry recovery executes `fail_job(reclaim_expired=True)` cleanly (preserving Flow A/B/C rules). |
| **Crash during unreferenced generation cleanup** | Partial deletion inside unreferenced `generations/{old_job_id}/`; active committed generation untouched. | Idempotent across runs; next reconciliation re-acquires `.lock`, confirms non-active & zero active jobs, and finishes cleanup without touching active generation. |
| **Repeated processing failure** | Multiple `'failed'` `IngestionJob` rows (`1..N`) + full `IngestionEvent` trace. | Stop auto-retries at `INGESTION_MAX_ATTEMPTS` or non-retryable `error_code`; keep committed Flow B/C corpus intact, or leave never-completed Flow A doc `'failed'` for admin intervention. |

### 7.8 Filesystem Reconciliation Rules (Worker, Preview Generations & Lock Protection)

- **Immutable Original PDFs:** Source PDFs in `DOCUMENT_STORAGE_DIR/documents/{regulation_version_id}/{source_document_id}.pdf` are **immutable evidence** and must **never** be deleted by worker retry, failure handling, or job cleanup.
- **Attempt-Scoped Immutable Preview Generations:** Every job writes previews exclusively into `DATA_DIR/pages/{source_document_id}/generations/{job_id}/page_{p:04d}.png` (never overwriting an existing generation directory or writing into another job's generation). Preview reads resolve solely from committed generation metadata (`DocumentPage.extraction_metadata` / future `active_preview_generation`).
- **Per-Job Filesystem Writer Exclusion (`TEMP_STORAGE_DIR/jobs/{job_id}.lock`):** Required extension of `SentinelFileLock` (`src/studyreg/storage/locking.py`): workers hold `{job_id}.lock` exclusively across scratch writes and generation promotion; reconcilers acquire `{job_id}.lock` non-blockingly before deleting `jobs/{job_id}/` or unreferenced `generations/{job_id}/`, skipping immediately if contended, inaccessible, or uncertain.
- **Job-Scoped Temporary Isolation & Bounded OCR Scratch:** Each job uses `TEMP_STORAGE_DIR/jobs/{job_id}/` (`ocr_scratch/` deleted immediately per page after Tesseract finishes; `pages_staging/` deleted after completion or failure).
- **Safe vs. Conservative Automation:**
  - *Safe to automate idempotently:* (a) purging `TEMP_STORAGE_DIR/jobs/{job_id}/` once `IngestionJob` is terminal/missing, past grace age, **and** `{job_id}.lock` acquires non-blockingly; (b) purging unreferenced `DATA_DIR/pages/{doc_id}/generations/{gen_job_id}/` only when unreferenced by any committed generation, free of `'pending'`/`'processing'` leases, past grace age (`mtime >= grace_threshold`), **and** `{gen_job_id}.lock` acquires non-blockingly; (c) verifying committed generation PNGs and flagging mismatches `'degraded'` (while validating corpus integrity separately).
  - *Conservative preservation (no auto-delete):* Never delete files when DB job is `'pending'` or unexpired `'processing'`, when `{job_id}.lock` cannot be acquired non-blockingly, or when a directory matches the active committed generation; never auto-delete unrecognized/non-UUID directories; and **never let age alone authorize deletion**. Support `--dry-run` on all reconciliation commands.

### 7.9 Security & Resource Safeguards

- **Host Envelope & Worker Identity Separation:** Designed strictly for Python 3.11 on Windows 11, 16 GB RAM, NVIDIA MX330 (2 GB VRAM), <= 10 GB total AI storage, and CPU-first local development. PostgreSQL remains the durable ingestion-job store (Celery and Redis-as-job-broker are excluded; optional Redis Stack is used solely for `SemanticCache` and Stage 2 rate limiting). PostgreSQL role `studyreg_app` governs DB connection/DML privileges only and is **never** used as a worker service identity or human identity; workers carry their own restricted service identity (`worker_service_id` / client credentials for any machine calls + per-process `worker_id` lease fencing).
- **Concurrency, Worker Isolation & Multi-Host Storage Evolution:** Enforce conservative defaults (`MAX_WORKERS <= 2`, `CPU_THREAD_LIMIT <= 4`, embedding `batch_size <= 32`) and sequential heavy model loading so FastAPI + PostgreSQL 15 + worker fit safely within 16 GB RAM. In Stage 1 single-host mode, `LocalDocumentStorage` pairs `SentinelFileLock` with PostgreSQL lease fencing; in Stage 2 multi-host scaling, `S3DocumentStorage` stores immutable PDFs and attempt-scoped `generations/{job_id}/` previews in shared S3-compatible object storage while keeping `TEMP_STORAGE_DIR/jobs/{job_id}/` on fast worker-local disk and relying exclusively on PostgreSQL atomic claims, DB lease fencing, and conditional object puts (`If-None-Match: *`) rather than cross-host file locks.
- **PII, Error & Logging Hygiene:**
  - Never modify or scrub verbatim extracted legal text persisted in `DocumentPage.extracted_text` / `Paragraph.text` (regulation text is public legal evidence).
  - Never persist raw tracebacks, filesystem paths, DB URLs, SQL statements, tokens, or PII in `IngestionJob.sanitized_error_message` or `IngestionEvent`: always pass through `IngestionEventAuditService.record_event()` / `sanitize_error_message()` / `sanitize_event_metadata()` and structured fixed `error_code` values.
  - Keep PDF parsing isolated from JavaScript/embedded launch actions when PyMuPDF/Docling adapters are introduced.

### 7.10 Recommended Implementation Sequence for Next Tasks

1. **Schema Prerequisite Migration (`f942459f5664` — Completed):** `uq_ingestion_jobs_id_source_doc`, `job_type`, `uq_ingestion_jobs_one_active_per_doc`, `active_ingestion_job_id`, `last_committed_status`, `active_preview_generation`, and `fk_source_documents_active_job_same_doc` applied in PostgreSQL 15.
2. **Stage 2C-C2 (Completed):** `DocumentStorage` / `LocalDocumentStorage` job scratch, preview generations, per-job `SentinelFileLock`, keyset candidate query, DB-clock lease helpers, and worker `Settings`.
3. **Stage 2C-C3 (Completed):** `RetryAllocationService`, `ReconciliationService` (`dry_run=True|False`) + `scripts/reconcile_storage.py`, `LeaseHeartbeatController`, `SingleJobExecutor` (Flows A/B/C + Tx B/C/F + reverse-FK replacement purge + ambiguous commit check), `IngestionWorker` keyset runner + contention backoff, and `NoOpPlaceholderProcessor` verified via unit + live PostgreSQL tests.
4. **Phase 1D (Completed):** multi-program applicability, RBAC foundation and security audit infrastructure are implemented.
5. **Phase 1E-A (Completed):** PDF extraction benchmark completed; PyMuPDF + Tesseract retained only as the provisional baseline and remains subject to licensing approval.
6. **Phase 1E-B (Implemented; approval pending corrections review):** normalized parser provider, extraction schemas, mock provider and database-free orchestration boundary are implemented. Do not integrate extraction into the production worker until this contract is approved.
7. **Phase 1E-C (Deferred):** embedding generation and indexing begin only after Phase 1E-B source review approval.

---

## 8. Phase 1E-B Parser Contract (Implemented)

### 8.1 Provider and extraction boundary

`src/studyreg/providers/document_parser/` defines the engine-independent `DocumentParserProvider` port. A provider receives only a PDF `Path` and immutable `ExtractionConfiguration`, computes/returns normalized Pydantic v2 data, and has no SQLAlchemy session or transaction access. It must not modify or delete the source PDF.

`DocumentExtractionService` in `src/studyreg/services/document_extraction.py` is the only orchestration boundary for this stage. It verifies the source file and SHA-256 before and after the injected provider call, validates source identity/version/page count and the normalized result, and returns a frozen typed outcome. It does not commit or roll back database transactions and is not integrated into `IngestionWorker` in this phase.

The explicit factory may construct only named implemented providers. The mock is test-only, is forbidden in `production`, and is never used as a fallback.

### 8.2 Normalized output and provenance

`DocumentExtractionResult` carries source identity and checksum, provider name/version, extraction config, source and extracted page counts, processing status, missing/failed page lists, warnings/errors, and ordered pages. Each `ExtractedPage` carries 1-based page number, point dimensions, rotation, status, content blocks, tables and figures.

Content block types are heading, paragraph, list item, caption, footnote, table reference, figure reference and unknown. Every block has a document-unique stable ID, reading-order index, 1-based page number, extraction method, optional confidence and optional parent section context.

All bounding boxes use `pdf_points_top_left`: coordinates are PDF points (`72` points per inch), `(0, 0)` is the top-left of the original page, x increases right and y increases down. Page width/height use the same declared coordinate system. Rotation is reported explicitly; providers must not silently normalize or mix top-left PDF points with another coordinate system.

Tables retain table ID, page, page-level reading-order index, bounding box, row/column dimensions, 0-based cells and row/column spans, header rows/cell flags, optional caption and Markdown derived representation. Markdown is not authoritative. Figures retain region metadata, page-level reading-order index and optional caption; no image understanding or diagram interpretation is claimed. Table-reference and figure-reference blocks carry explicit element IDs so downstream reconstruction can reconstruct blocks, tables and figures in one page reading order.

### 8.3 Partial success and failures

Pending document and pending page statuses are lifecycle-invalid in provider output. Final document results use completed, partial, degraded or failed. A completed document has every source page as a completed entry and no missing/failed pages. Partial/degraded requires at least one usable completed or partial page and at least one partial, failed or missing page. A partial page counts in `extracted_page_count`; a failed page does not. Failed extraction requires zero usable pages and accounts for every source page as either an explicit failed page entry or an absent page in `missing_page_numbers`. `missing_page_numbers` refers only to absent entries; `failed_page_numbers` refers only to failed entries, and the two sets are disjoint.

Validation rejects duplicate pages/IDs, invalid page references, duplicate reading-order indexes, non-finite or out-of-page boxes, invalid table dimensions/cells/spans, checksum or source identity mismatch, and invalid status/coverage combinations. Provider exceptions are typed and propagate; no catch-and-mock fallback exists.

### 8.4 ORM mapping and genuine gaps

- `SourceDocument`: source identity, checksum, source page count and document processing status.
- `DocumentPage`: can store page text, extraction method and existing page metadata. Page dimensions, rotation, parser provenance, warnings, and missing/failed page outcome can fit `extraction_metadata`; no dedicated page status or bbox column exists.
- `Section`: heading hierarchy, section path and display order. It has no extraction-metadata JSONB field, so parser block IDs, bboxes, confidence and page provenance cannot be stored directly on `Section` in the current schema.
- `Paragraph`: verbatim block text and reading order via `display_order`. It has no extraction-metadata JSONB field, so stable block IDs, bboxes, confidence, extraction method and table/figure element references have no dedicated/JSONB paragraph persistence field. These remain mapped/intermediate provenance until a later persistence mapper resolves the storage decision.
- `DocumentTable`: page/section/caption, `structured_data` for authoritative cells/spans/headers and `markdown_text`; table bboxes, page-level reading order, parser warnings and provider metadata fit `extraction_metadata`.
- `Chunk` and `ChunkElement`: later-only; map chunk page ranges and paragraph/table provenance. Extraction and chunking remain separate phases.

The existing ORM `ExtractionMethod` values are `native_text`, `ocr`, `mixed` and `pending`. The normalized contract's `unknown` extraction method has no direct valid ORM mapping and must not be written to `DocumentPage.extraction_method` without an explicit later mapping decision. Figure regions also have no dedicated ORM table or JSONB field outside parser intermediate data. These genuine persistence limitations are intentionally not resolved by migration or speculative fields in 1E-B.

No migration is introduced. The existing `structured_data` validator is sufficient to accept the existing JSONB envelope but any future 1E-C mapper must populate it explicitly. Missing/failed page lists and stable block/figure/bbox metadata are extraction outcome data, not duplicated or speculative database tables.

## 9. Phase 1E-C Mock-Driven Ingestion Pipeline

### 9.1 Implemented scope

The Phase 1E-C implementation adds deterministic reconstruction and chunking behind the existing parser contract:

- `src/studyreg/ingestion/reconstruction.py` converts normalized blocks and tables into stable section, paragraph and table records without rewriting source text.
- `src/studyreg/ingestion/chunking.py` creates ordered, bounded retrieval chunks and exact paragraph/table `ChunkElement` provenance.
- `src/studyreg/repositories/derived_content.py` inserts reconstructed sections, paragraphs, tables, chunks, chunk elements and 384-dimensional embeddings in the caller-owned SQLAlchemy transaction.
- `MockDocumentProcessor` executes extraction, reconstruction, chunking, mock embedding and preview promotion under the existing `DocumentProcessor`/`SingleJobExecutor` lifecycle.
- `Transaction C` persists the reconstructed corpus for initial/re-ingestion flows and leaves preview repair text/vector data untouched.

### 9.2 Explicit blockers

No production PDF parser adapter is integrated: PyMuPDF/Docling are neither installed nor licensing-approved. No real embedding model runtime or weights are available locally. `LocalEmbeddingProvider` is implemented as a lazy CPU-first, no-download adapter and fails explicitly with typed provider errors when the runtime or model is unavailable.

The mock-driven pipeline is the executable acceptance path. It does not claim production PDF extraction or real E5 embedding generation.

### 9.3 Persistence gaps

The existing schema stores tables and paragraphs but has no dedicated block-bbox, confidence or figure metadata columns. Figure regions remain extraction/intermediate data until a later persistence mapper is approved. `unknown` extraction method has no direct `DocumentPage.extraction_method` mapping. No migration or speculative field is added in this phase.

### 9.5 Phase 1E-A licensing gate

The Phase 1E-A benchmark retained the PyMuPDF baseline provisionally: approximately 123 seconds median runtime, 4.18% mean WER and 100% page coverage. Docling was slower and less accurate on the corpus; table quality was unacceptable for both. The benchmark license scan identified PyMuPDF as AGPL-3.0/commercial dual licensed and did not clear all related packages.

This is a provisional parser choice only. PyMuPDF, Docling, pymupdf4llm and OCR/table engines are not production dependencies in this phase, and no vendor adapter or licensing clearance is claimed.
