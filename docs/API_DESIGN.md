# StudyReg AI — REST API Design & Planned Contracts

- **Document Status:** Draft v1.1 (Phase 1 Backend Blueprint)
- **Implementation Status:** Currently implemented routes are `GET /health/live`, `GET /health/ready` (`src/studyreg/api/routes/health.py`), and `POST /api/v1/admin/documents/upload` (`src/studyreg/api/routes/documents.py`). All other `/api/v1/*` domain endpoints documented below remain **planned Phase 1 contracts** and are not yet implemented.
- **API Consumer:** Standalone React + TypeScript + Vite + Tailwind CSS SPA (future external clients optional).

---

## 1. Cross-Cutting API Conventions

### 1.1 Standard Error Envelope
Existing global handlers (`src/studyreg/api/main.py`) and planned domain routes return sanitized, predictable JSON payloads without stack traces, SQL, DB URLs, filesystem paths, or raw student PII:

```json
{
  "detail": "Human-readable safe error message.",
  "error_code": "OPTIONAL_STABLE_CODE"
}
```

- HTTP `404` → `{"detail": "Not Found"}`
- HTTP `405` → `{"detail": "Method Not Allowed"}`
- HTTP `422` → `{"detail": "Request validation failed."}`
- HTTP `500` → `{"detail": "Internal server error."}`
- Domain `HTTPException` responses must use fixed safe codes/messages so internal state never leaks.

### 1.2 Endpoint Groups Overview

| Group | Base Path | Auth Model (MVP) | Implementation Status |
| :--- | :--- | :--- | :--- |
| **Health & Readiness** | `/health/*` | Public | **Implemented (Phase 0)** |
| **Regulations & Versions** | `/api/v1/regulations*`, `/api/v1/versions*` | Public read / Admin write | Planned (Phase 1) |
| **Documents & Page Previews** | `/api/v1/documents*`, `/api/v1/admin/documents/upload` | Public read / Admin bearer upload & manage | **Upload implemented (`POST /api/v1/admin/documents/upload`)**; read, preview & delete remain planned |
| **Admin Ingestion & Jobs** | `/api/v1/admin/*` | Bearer token / Admin API key | Planned (Phase 1) |
| **Student Q&A & Citations** | `/api/v1/query`, `/api/v1/citations/*` | Public anonymous + Rate limit | Planned (Phase 1) |
| **Feedback** | `/api/v1/feedback` | Public anonymous + Rate limit | Planned (Phase 1) |

> **Conversation History Design Decision:** In MVP, multi-turn conversation history is **client-session-scoped** in React and passed as a bounded `conversation_history` array inside `POST /api/v1/query` (max e.g. 6 prior turns, scrubbed before external LLM egress). No server-side student conversation DB tables are added in Phase 1, preserving anonymous no-login GDPR data minimization.

---

## 2. Health & Readiness Contracts (Implemented Phase 0)

| Method & Route | Purpose | Auth | Request Schema | Response Schema |
| :--- | :--- | :--- | :--- | :--- |
| `GET /health/live` | Process responsiveness without DB I/O | Public | None | `LivenessResponse` (`status`, `app_name`, `environment`) |
| `GET /health/ready` | Verify PostgreSQL 15 connectivity, schema `studyreg`, `pgvector`, `Vector(384)` | Public | None | `ReadinessResponse` (`200` healthy / `503` unhealthy or mismatch; no internal diagnostics) |

---

## 3. Regulations & Versions (Planned Phase 1)

### 3.1 `GET /api/v1/regulations`
- **Purpose:** List available university regulations for React program selector dropdowns.
- **Auth:** Public.
- **Request:** Query params `institution: str | None`, `q: str | None`, `limit: int = 50 (1..100)`, `offset: int = 0 (>=0)`.
- **Response (`200 OK`):** `RegulationListResponse` (`items: list[RegulationSummary]`, `total: int`). Each item exposes `id`, `title`, `institution`, `regulation_code`, `description`.
- **Errors:** `422` invalid pagination/filter types; `500` unexpected error.

### 3.2 `GET /api/v1/regulations/{regulation_id}`
- **Purpose:** Fetch regulation metadata and its dated versions.
- **Auth:** Public.
- **Request:** Path `regulation_id: UUID`.
- **Response (`200 OK`):** `RegulationDetailResponse` (`id`, `title`, `institution`, `regulation_code`, `description`, `versions: list[RegulationVersionSummary]`).
- **Errors:** `404` regulation not found; `422` invalid UUID.

### 3.3 `POST /api/v1/admin/regulations`
- **Purpose:** Register a new canonical `Regulation`.
- **Auth:** Admin Bearer token (`401`/`403`).
- **Request:** `RegulationCreateRequest` (`title: str (1..500)`, `institution: str (1..255)`, `regulation_code: str | None (<=100)`, `description: str | None`).
- **Response (`201 Created`):** `RegulationSummary`.
- **Validation & Errors:** Strips/rejects blank `title`/`institution`; `401`/`403` auth failure, `409` duplicate code+institution (if enforced), `422` validation error.

### 3.4 `GET /api/v1/regulations/{regulation_id}/versions` & `GET /api/v1/versions/{version_id}`
- **Purpose:** List historical/current versions (`PO 2019`, `PO 2022`) or retrieve version details and linked source documents.
- **Auth:** Public.
- **Request:** Path `regulation_id: UUID` / `version_id: UUID`, optional `include_historical: bool = True`.
- **Response (`200 OK`):** `list[RegulationVersionSummary]` / `RegulationVersionDetailResponse` (`id`, `regulation_id`, `version_label`, `valid_from`, `valid_to`, `publication_date`, `is_current`, `documents: list[SourceDocumentSummary]`).
- **Errors:** `404` not found; `422` invalid UUID.

### 3.5 `POST /api/v1/admin/regulations/{regulation_id}/versions`
- **Purpose:** Create a new immutable `RegulationVersion` without overwriting historical versions.
- **Auth:** Admin Bearer token.
- **Request:** `RegulationVersionCreateRequest` (`version_label: str (1..100)`, `valid_from: date`, `valid_to: date | None`, `publication_date: date | None`, `is_current: bool = False`).
- **Response (`201 Created`):** `RegulationVersionSummary`.
- **Validation & Errors:** `valid_to > valid_from` when `valid_to` is present; unique `(regulation_id, version_label)`; setting `is_current=True` demotes any prior current version atomically inside the transaction or fails with `409` depending on `demote_previous` flag; `404` regulation missing; `409` duplicate label; `422` date inversion.

### 3.6 `POST /api/v1/admin/versions/{version_id}/activate`
- **Purpose:** Atomically mark an existing `RegulationVersion` as `is_current=True` (demoting any prior active version for the same regulation so partial unique index `uq_regulation_versions_single_current` stays satisfied).
- **Auth:** Admin Bearer token.
- **Request:** Path `version_id: UUID`, optional empty JSON body.
- **Response (`200 OK`):** `RegulationVersionSummary`.
- **Errors:** `401`/`403`, `404` version not found, `409` concurrent state conflict.

---

## 4. Document Upload, Management & Controlled Page Previews (Partial Phase 1)

### 4.1 `POST /api/v1/admin/documents/upload` *(Implemented)*
- **Purpose:** Upload a PDF for a `RegulationVersion`, delegate staging, durable `upload_intents`, immutable PDF promotion, and Transaction A (`source_documents` + `ingestion_jobs` (`pending`) + `ingestion_events`) to `UploadOrchestrationService` without holding DB transactions open during file I/O.
- **Auth:** Fail-closed Admin Bearer token (`Depends(require_admin)` verifying `ADMIN_API_TOKEN` in constant time):
  - `401 Unauthorized` (`{"detail": "Request failed."}` + `WWW-Authenticate: Bearer`) when the `Authorization` header is missing, non-`Bearer`, malformed, or invalid.
  - `503 Service Unavailable` (`{"detail": "Request failed."}`) when `ADMIN_API_TOKEN` is unset or empty.
- **Request (`multipart/form-data`):**
  - `file: UploadFile` (PDF binary; route reads in 64 KiB chunks into `UploadOrchestrationService`, though Starlette's multipart parser spools the incoming request body via `SpooledTemporaryFile` prior to handler invocation)
  - `regulation_version_id: UUID`
  - `language: Literal["de", "en"]`
  - `document_type: Literal["original", "translation", "appendix", "supplementary"]`
- **Response (`202 Accepted`):** `DocumentUploadResponse` (`document_id: UUID`, `ingestion_job_id: UUID`, `sha256_checksum: str`, `processing_status: "pending"`). Internal fields such as `storage_key`, filesystem paths, `upload_id`, worker IDs, and leases are never returned.
- **Validation & Error Contract (Fixed Safe Messages, Zero Internal Detail Leakage):**
  - `UploadOrchestrationService` and `LocalDocumentStorage` enforce the configured `max_upload_bytes` cap (`<= 50 MiB` default), `%PDF-` magic header, SHA-256 checksum, and filename normalization (`Content-Type` and extension are never trusted as proof of PDF validity).
  - `404` (`REGULATION_VERSION_NOT_FOUND`): unknown `regulation_version_id`.
  - `409` (`DUPLICATE_DOCUMENT`): duplicate `(regulation_version_id, sha256_checksum)` or conflicting permanent target.
  - `413` (`UPLOAD_SIZE_LIMIT_EXCEEDED`): payload exceeds configured size limit.
  - `415` (`UNSUPPORTED_MEDIA_TYPE`): missing `%PDF-` header or invalid upload structure.
  - `422` (`Request validation failed.` via global handler for invalid multipart fields, or `INVALID_UPLOAD_METADATA` for invalid `original_filename`).
  - `503` (`AMBIGUOUS_COMMIT_OUTCOME` / `UPLOAD_SERVICE_UNAVAILABLE`): ambiguous Transaction A commit outcome, storage I/O/lock/configuration issue, or missing session factory.
  - `500` (`DOCUMENT_UPLOAD_FAILED` / `"Internal server error."`): internal integrity/checksum failure or unexpected server exception.

### 4.2 `GET /api/v1/versions/{version_id}/documents` & `GET /api/v1/documents/{document_id}`
- **Purpose:** Retrieve document metadata, page count, processing status, and language without exposing `storage_key` or server paths.
- **Auth:** Public.
- **Response (`200 OK`):** `SourceDocumentPublicResponse` (`id`, `regulation_version_id`, `language`, `document_type`, `original_filename`, `page_count`, `processing_status`, `created_at`).
- **Errors:** `404`, `422`.

### 4.3 `GET /api/v1/documents/{document_id}/pages/{page_number}/preview`
- **Purpose:** Stream the rendered 150 DPI PNG page preview through a controlled backend endpoint for the React Citation & Page Inspector.
- **Auth:** Public (or scoped when internal drafts exist).
- **Request:** Path `document_id: UUID`, `page_number: int (>= 1)`.
- **Response (`200 OK`):** `image/png` binary stream with `Content-Disposition: inline`, `X-Content-Type-Options: nosniff`, `Cache-Control`.
- **Validation & Errors:** Verifies `(document_id, page_number)` exists in `document_pages` and validates relative preview path via `validate_storage_key`; never accepts raw client file paths. `404` missing document/page/preview, `422` invalid `page_number <= 0` or UUID.

### 4.4 `PATCH /api/v1/admin/documents/{document_id}` & `DELETE /api/v1/admin/documents/{document_id}`
- **Purpose:** Administrative lifecycle control. Because DB FKs enforce `ON DELETE RESTRICT` to preserve historical regulations and audit trails, `DELETE` archives/marks obsolete or only removes an unindexed failed upload cleanly, never silently destroying cited historical provenance.
- **Auth:** Admin Bearer token (`401`/`403`).
- **Response:** `200 OK` status summary (or `204` when unused failed artifact deleted).
- **Errors:** `401`/`403`, `404`, `409` referenced by active chunks/audit records (`RESTRICT` guard).

---

## 5. Ingestion Jobs & Diagnostics (Planned Phase 1)

### 5.1 `POST /api/v1/admin/documents/{document_id}/reingest`
- **Purpose:** Retry/re-run ingestion by creating a new `IngestionJob` with incremented `attempt_number` while preserving previous job & event audit history.
- **Auth:** Admin Bearer token.
- **Request:** Path `document_id: UUID`, optional `force_ocr: bool = False`.
- **Response (`202 Accepted`):** `IngestionJobSummary`.
- **Errors:** `401`/`403`, `404` document missing, `409` job already `pending` or `processing`.

### 5.2 `GET /api/v1/admin/ingestion-jobs/{job_id}` & `GET /api/v1/admin/ingestion-jobs/{job_id}/events`
- **Purpose:** Inspect ingestion status, timing, sanitized failure reason, quality diagnostics (native vs. OCR page counts, table counts, low-confidence page warnings < 70%), and chronological append-only stage events.
- **Auth:** Admin Bearer token.
- **Response (`200 OK`):** `IngestionJobDetailResponse` (`id`, `source_document_id`, `status`, `attempt_number`, `started_at`, `completed_at`, `error_code`, `sanitized_error_message`, `quality_summary`) / `list[IngestionEventResponse]`.
- **Errors:** `401`/`403`, `404` job missing, `422` invalid UUID.

---

## 6. Student Questions, Citations & Feedback (Planned Phase 1)

### 6.1 `POST /api/v1/query`
- **Purpose:** Answer a bilingual (DE/EN) student regulation question with verified citations, verbatim evidence excerpts, and safe abstention.
- **Auth:** Public anonymous + IP rate limit (`429`).
- **Request (`QueryRequest`):**
  - `question: str` (`min_length=3`, `max_length=2000`, non-blank)
  - `regulation_version_id: UUID` (explicit version scope; mandatory in MVP or resolved from `regulation_id` + `is_current=True`)
  - `language_preference: Literal["auto", "de", "en"] = "auto"`
  - `conversation_history: list[ConversationTurn] = []` (`max_length=6`, sanitized user turns if sent to `eu_api`)
- **Response (`200 OK` — `QueryResponse`):**
  - `query_id: UUID`
  - `answer: str` (with validated `[C1]..[Cn]` markers or standardized abstention text)
  - `abstained: bool`
  - `abstention_reason: str | None`
  - `answer_language: Literal["de", "en"]`
  - `regulation_scope: RegulationScopeSummary` (`regulation_title`, `version_label`, `effective_date`)
  - `citations: list[VerifiedCitation]` (`citation_tag`, `chunk_id`, `document_id`, `document_title`, `section_path`, `page_start`, `page_end`, `extraction_methods`, `verbatim_excerpt`, `page_image_url`, `page_preview_available`)
  - `disclaimer: str`
- **Validation & Errors:** `404` unknown `regulation_version_id`; `422` blank/oversized question or invalid history; `429` rate limit exceeded; `503` DB/provider unavailable; `504` LLM/embedding timeout (`ProviderTimeoutError`). Raw internal exceptions or PII never appear in error payloads.

### 6.2 `GET /api/v1/citations/{chunk_id}`
- **Purpose:** Fetch full verifiable source provenance for a single citation (`chunk`, linked `chunk_elements` paragraphs and structured tables, `section_path`, page range, and preview URL).
- **Auth:** Public + rate limit.
- **Request:** Path `chunk_id: UUID`.
- **Response (`200 OK`):** `CitationDetailResponse` (`chunk_id`, `source_document_id`, `document_title`, `version_label`, `section_path`, `page_start`, `page_end`, `paragraphs: list[VerbatimParagraph]`, `tables: list[StructuredTableEvidence]`, `page_image_urls: list[str]`).
- **Errors:** `404` chunk not found, `422` invalid UUID.

### 6.3 `POST /api/v1/feedback`
- **Purpose:** Record non-PII quality feedback linked to a prior `query_id` (requires Phase 1 `feedback` + `query_logs` Alembic migration).
- **Auth:** Public anonymous + rate limit.
- **Request (`FeedbackCreateRequest`):**
  - `query_id: UUID`
  - `rating: Literal["helpful", "unhelpful"]`
  - `category: Literal["accurate", "wrong_citation", "hallucination", "missing_info", "ocr_or_table_error", "other"]`
  - `comment: str | None` (`max_length=1000`, scrubbed with `scrub_pii` before storage)
- **Response (`201 Created`):** `FeedbackResponse` (`id: UUID`, `query_id: UUID`, `recorded_at: datetime`).
- **Errors:** `404` `query_id` missing, `422` invalid enum/oversized comment, `429` rate limit exceeded.
