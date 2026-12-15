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
6. Native Extraction / OCR (Docling/PyMuPDF + Tesseract deu+eng @ 300 DPI + PNG @ 150 DPI)
   │
7. Layout & Table Extraction (reading order, structured JSONB cells + Markdown tables, figures)
   │
8. Section & Paragraph Reconstruction (Section tree + verbatim Paragraph rows)
   │
9. Structure- & Table-Aware Chunking (Chunk + ChunkElement provenance links)
   │
10. Embedding Generation (batch embed_documents() via EmbeddingProvider, Vector(384))
   │
11. Database Persistence (transactional commit per stage/document + IngestionEvent trail)
   │
12. Ingestion Quality Report (page counts, OCR confidence stats, tables, warnings)
```

---

## 2. Detailed Stage Responsibilities

### Stage 1–3: Upload, Validation, Deduplication & Secure Storage
- **Input Rules:** Uploaded PDFs are untrusted binary payloads (`docs/SECURITY_DESIGN.md`).
- **Validation (`FILE_VALIDATION`):**
  1. Enforce byte size limit (e.g. `<= 50 MB`) before full memory buffering.
  2. Verify `%PDF-` magic header and open via PyMuPDF safely to reject corrupted/encrypted/bomb PDFs and strip/ignore active scripts.
  3. Compute streaming SHA-256 hex digest (`64` lowercase hex chars validated by `validate_sha256_checksum`).
- **Duplicate Handling:** `SourceDocument` enforces `uq_source_documents_version_checksum` on `(regulation_version_id, sha256_checksum)`. Uploading the exact byte-identical PDF to the same regulation version fails deterministically with `409 Conflict` rather than creating duplicate chunks. Re-uploading the same PDF under a *new* `RegulationVersion` succeeds independently, preserving historical regulation versions.
- **Storage Isolation:** Server generates an immutable relative `storage_key` (e.g. `documents/{regulation_version_id}/{source_document_id}.pdf`) validated by `validate_storage_key()` (rejects absolute paths, drive prefixes, UNC paths, backslashes, `.` and `..` components). Raw `original_filename` is stored as sanitized metadata only, never used on disk.

### Stage 4: Metadata & Job Lifecycle Registration
- Persist `SourceDocument` (`processing_status = "pending"`) and `IngestionJob` (`attempt_number = 1`, `status = "pending"`) + `IngestionEvent(event_type="file_validation", event_status="succeeded")`.
- On job worker start, transition `SourceDocument.processing_status = "processing"` and `IngestionJob.status = "processing"`, recording `started_at`.
- **Retries:** Retrying a failed document creates a **new** `IngestionJob` (`attempt_number = previous + 1`, unique on `(source_document_id, attempt_number)`) after cleaning incomplete child staging rows or within an idempotent replacement pass, preserving all historical `IngestionJob` and append-only `IngestionEvent` records.

### Stage 5: Page-Level Classification (No Uniform Text Assumption)
Never assume every page has selectable text. PyMuPDF inspects every 1-based page $p \in [1, N]$:
- Measures selectable non-whitespace character count, valid Unicode vs. replacement/mojibake ratio, and image coverage fraction.
- Routes each page deterministically to `ExtractionMethod`:
  - `native_text`: rich clean selectable text, low full-page scan coverage.
  - `ocr`: < 50 meaningful characters, corrupted font mapping, or full-page scan image.
  - `mixed`: selectable text combined with embedded scanned regions, diagrams, or image tables.

### Stage 6: Native Extraction, Tesseract OCR (`deu+eng`), & Page Preview Rendering
- **Rendered Page Previews:** Regardless of extraction mode, PyMuPDF renders every page at **150 DPI** to a controlled PNG under `TEMP_STORAGE_DIR` / `DATA_DIR/pages/{source_document_id}/page_{p:04d}.png` (never serving raw PDF paths directly to browsers).
- **Scanned / Mixed OCR:** Pages needing OCR are rasterized at **300 DPI**, preprocessed (grayscale, deskew, contrast normalization), and processed by **Tesseract OCR** with `deu+eng` traineddata so German umlauts (`ä, ö, ü, ß`) and legal `§` symbols survive cleanly.
- **Per-Page Audit:** Persist `DocumentPage(page_number=p, extracted_text=..., extraction_method=..., extraction_metadata=...)` storing OCR mean confidence (`0–100`), DPI, image/table flags, and preview relative key. Pages with mean OCR confidence `< 70%` emit an `IngestionEvent(event_type="ocr", event_status="warning")` for admin review. Temporary high-res 300 DPI PNGs are deleted immediately after OCR to stay within the **10 GB storage budget**.

### Stage 7: Layout, Table & Diagram Extraction
- **Docling + PyMuPDF Hybrid:** Digital/mixed pages pass through Docling to reconstruct multi-column reading order, strip repetitive headers/footers, and identify table and figure blocks cleanly.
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
- **Database Persistence (`studyreg_app` role):** Save `ChunkEmbedding` rows (`model_name`, `dimensions=384`, `embedding`), update `DocumentPage.extracted_text` / `SourceDocument.page_count`, transition `SourceDocument.processing_status` (`completed` or `partial` if non-fatal page warnings occurred) and `IngestionJob.status = "completed"` (`completed_at = now()`), and commit cleanly via `db_session()`.
- **Failure Isolation:** On unrecoverable errors, roll back partial stage writes, clean temp scratch files, transition `IngestionJob.status = "failed"` (`completed_at = now()`, `error_code`, sanitized error via `sanitize_error_message`), append `IngestionEvent(event_type="failed", event_status="failed")`, and mark `SourceDocument.processing_status = "failed"` cleanly.
- **Quality Report:** Aggregates `total_pages`, `native_pages`, `ocr_pages`, `mixed_pages`, `tables_extracted`, `paragraphs_extracted`, `chunks_created`, `mean_ocr_confidence`, and `low_confidence_pages` for `GET /api/v1/admin/ingestion-jobs/{job_id}`.

---

## 3. Resource & Historical Versioning Guarantees

- **16 GB RAM / 2 GB VRAM / CPU-First:** Run Docling and E5 embeddings sequentially or with `MAX_WORKERS=2`, `CPU_THREAD_LIMIT=4`; never load multiple large models simultaneously; cap total local model/storage footprint under **10 GB**.
- **Historical Regulation Integrity:** `RegulationVersion` rows and their `SourceDocument`s are never overwritten on upload or re-ingestion of newer cohorts (`RESTRICT` FKs prevent orphaned history; `is_current` identifies the active cohort version without deleting prior ones).
