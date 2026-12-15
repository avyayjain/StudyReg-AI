# StudyReg AI — Document Ingestion Pipeline Design

- **Document Status:** Draft v1.0 (Phase 1 Backend Blueprint)
- **Implementation Status:** ORM schemas (`source_documents`, `document_pages`, `sections`, `paragraphs`, `document_tables`, `chunks`, `chunk_elements`, `chunk_embeddings`, `ingestion_jobs`, `ingestion_events`) and storage-key/SHA-256 validators exist in Phase 0. The executable ingestion modules under `src/studyreg/ingestion/` are **planned for Phase 1**.

---

## 1. End-to-End Ingestion Pipeline Flow

```text
1. PDF Upload (multipart/form-data to FastAPI admin endpoint)
   │
2. File Validation (size cap, %PDF- magic bytes, PDF header integrity, SHA-256)
   │
3. Secure Storage (UUID-named storage_key via validate_storage_key -> ./data/documents/)
   │
4. Metadata Registration (SourceDocument + IngestionJob attempt #1 + initial event)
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
11. Database Persistence & Artifact Promotion (explicit transaction stages + atomic PNG promotion)
   │
12. Ingestion Quality Report & Temp Scratch Cleanup (page counts, OCR stats, TEMP_STORAGE_DIR purge)
```

---

## 2. Detailed Stage Responsibilities

### Stage 1–3: Upload, Validation, Deduplication & Temporary vs. Permanent Storage

Storage uses three strictly separated scopes configured in `Settings`:

1. **Upload Staging (`TEMP_STORAGE_DIR/uploads/{upload_uuid}.tmp`):** Stream incoming multipart upload bytes here first. Enforce size limit (`<= 50 MB`), verify `%PDF-` magic bytes and PyMuPDF header sanity, compute SHA-256 checksum, and check `uq_source_documents_version_checksum` (`(regulation_version_id, sha256_checksum)`). If any check fails (`409`/`413`/`415`/`422`), delete the `.tmp` file immediately in `finally`—nothing enters permanent storage.
2. **Permanent Source PDF (`DOCUMENT_STORAGE_DIR/{regulation_version_id}/{source_document_id}.pdf`):** Only after validation passes and initial DB metadata (`SourceDocument`) is registered, promote the validated PDF atomically to its immutable server-generated `storage_key` (verified by `validate_storage_key()`, ignoring client `original_filename`). Re-uploading the same PDF under a *new* `RegulationVersion` gets a distinct `(regulation_version_id, source_document_id)` key so historical versions are never overwritten.
3. **Job Scratch (`TEMP_STORAGE_DIR/jobs/{job_id}/`) vs. Permanent Page Previews (`DATA_DIR/pages/{source_document_id}/`):** Transient 300 DPI OCR raster/preprocessed images live only inside `TEMP_STORAGE_DIR/jobs/{job_id}/ocr_scratch/` and are deleted **immediately per page** after Tesseract finishes. Rendered 150 DPI PNG page previews are written first to `TEMP_STORAGE_DIR/jobs/{job_id}/pages_staging/` and promoted atomically to permanent `DATA_DIR/pages/{source_document_id}/page_{p:04d}.png` **only after derived persistence succeeds**. On job failure or cancellation, `TEMP_STORAGE_DIR/jobs/{job_id}/` is deleted cleanly.

### Stage 4: Metadata, Per-Stage Transactions & Retry Recovery Strategy
Ingestion uses **short, explicit PostgreSQL transactions** (`studyreg_app`) rather than holding one long DB lock across slow OCR/Docling/embedding calls. Crucially, **a later transaction or rollback CANNOT undo an earlier committed transaction**, so state transitions and recovery follow strict rules:

1. **Transaction A (Registration):** Persist `SourceDocument(processing_status="pending")`, `IngestionJob(attempt_number=1, status="pending")`, and `IngestionEvent(FILE_VALIDATION, succeeded)` → `commit()`.
2. **Transaction B (Job Claim):** Transition `IngestionJob(status="processing", started_at=now())` and `SourceDocument(processing_status="processing")` → `commit()`.
3. **Off-Transaction Compute:** Run PyMuPDF triage, Docling/PyMuPDF extraction, Tesseract OCR, section/chunk construction, staging 150 DPI PNGs, and `EmbeddingProvider.embed_documents()` **outside open DB transactions**; progress `IngestionEvent` records may be committed in small milestone transactions.
4. **Transaction C (Atomic Derived Content Commit):** Inside one transaction, delete any stale partial child artifacts (if retrying), insert all `DocumentPage`, `Section`, `Paragraph`, `Table` (`document_tables`), `Chunk`, `ChunkElement`, and `ChunkEmbedding` rows, update `SourceDocument.page_count` and `processing_status` (`"completed"` or `"partial"`), transition `IngestionJob(status="completed", completed_at=now())`, and append `IngestionEvent(COMPLETED, succeeded)` → `commit()`. Promote staged 150 DPI PNG previews into `DATA_DIR/pages/{source_document_id}/`.
5. **Failure & Explicit Recovery (Not Cross-Transaction Rollback):**
   - If compute or Transaction C fails, Transaction C rolls back its own uncommitted writes, **preserving earlier Transaction A/B commits intact**.
   - A separate short **Transaction F (Failure Recording)** updates `IngestionJob(status="failed", completed_at=now(), error_code, sanitized_error_message)`, appends `IngestionEvent(FAILED, failed)`, and sets `SourceDocument(processing_status="failed")` → `commit()`. Retrieval queries ignore `failed`/`processing` documents, preventing partial visibility.
   - Temporary scratch (`TEMP_STORAGE_DIR/jobs/{job_id}/`) and unpromoted PNGs are purged in `finally`.
   - **Retries (`attempt_number + 1`):** Create a new `IngestionJob` preserving all previous failed jobs/events. Any previously committed derived rows for that `source_document_id` (if partial stage commits are ever introduced later) are explicitly cleaned in **reverse FK dependency order** (`chunk_embeddings` → `chunk_elements` → `chunks` → `document_tables` → `paragraphs` → `sections` → `document_pages`) before persisting the retry's clean extraction, respecting `ON DELETE RESTRICT`.

### Stage 5: Page-Level Classification (No Uniform Text Assumption)
Never assume every page has selectable text. PyMuPDF inspects every 1-based page $p \in [1, N]$:
- Measures selectable non-whitespace character count, valid Unicode vs. replacement/mojibake ratio, and image coverage fraction.
- Routes each page deterministically to `ExtractionMethod`:
  - `native_text`: rich clean selectable text, low full-page scan coverage.
  - `ocr`: < 50 meaningful characters, corrupted font mapping, or full-page scan image.
  - `mixed`: selectable text combined with embedded scanned regions, diagrams, or image tables.

### Stage 6: Native Extraction, Tesseract OCR (`deu+eng`), & Page Preview Rendering
- **Staging Page Previews:** Regardless of extraction mode, PyMuPDF renders every page at **150 DPI** into `TEMP_STORAGE_DIR/jobs/{job_id}/pages_staging/page_{p:04d}.png` and promotes them atomically to `DATA_DIR/pages/{source_document_id}/page_{p:04d}.png` only upon job completion (never serving raw PDF paths to browsers).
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

### Stage 10–12: Embedding Generation, Atomic Persistence & Quality Report
- **Batch Embeddings:** Call `EmbeddingProvider.embed_documents()` in CPU-safe batches (`batch_size <= 32`) using the active configured provider (`intfloat/multilingual-e5-small`, `384` dimensions). Future E5 adapters prepend `"passage: "` inside `_embed_documents_raw()`.
- **Database Persistence & Preview Promotion (`studyreg_app` role):** Commit derived content and terminal `completed`/`partial` state atomically in Transaction C (never holding locks across Stage 6–10 compute), then promote staged 150 DPI PNGs into `DATA_DIR/pages/{source_document_id}/` and delete `TEMP_STORAGE_DIR/jobs/{job_id}/`.
- **Quality Report:** Aggregates `total_pages`, `native_pages`, `ocr_pages`, `mixed_pages`, `tables_extracted`, `paragraphs_extracted`, `chunks_created`, `mean_ocr_confidence`, and `low_confidence_pages` for `GET /api/v1/admin/ingestion-jobs/{job_id}`.

---

## 3. Resource & Historical Versioning Guarantees

- **16 GB RAM / 2 GB VRAM / CPU-First:** Run Docling and E5 embeddings sequentially or with `MAX_WORKERS=2`, `CPU_THREAD_LIMIT=4`; never load multiple large models simultaneously; cap total local model/storage footprint under **10 GB**.
- **Historical Regulation Integrity:** `RegulationVersion` rows and their `SourceDocument`s are never overwritten on upload or re-ingestion of newer cohorts (`RESTRICT` FKs prevent orphaned history; `is_current` identifies the active cohort version without deleting prior ones).
