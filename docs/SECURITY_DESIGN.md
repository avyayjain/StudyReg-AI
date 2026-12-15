# StudyReg AI — Security, Privacy & Reliability Design

- **Document Status:** Draft v1.1 (Phase 1 Backend Blueprint)
- **Baseline Implemented in Phase 0 & Phase 1 Stage 2:** Secrets/Settings guardrails, fail-closed `ADMIN_API_TOKEN` bearer authentication (`require_admin`), least-privilege DB role separation (`studyreg_app` vs. `studyreg_migrator`), `validate_storage_key`, `validate_sha256_checksum`, `scrub_pii`, `is_valid_iban`, `PIISafeLoggingFilter`, `OutboundLLMRequest`, sanitized FastAPI error handlers, and safe local PDF upload orchestration/endpoint (`POST /api/v1/admin/documents/upload`).
- **Remaining Planned for Phase 1:** CORS allowlist, PDF parsing/PyMuPDF structure isolation, request rate limiting, and telemetry/feedback redaction.

---

## 1. Authentication & Authorization Boundaries

| Caller / Endpoint Scope | Phase 0 Implemented | Phase 1 Planned Control | Future (Phase 2/3) |
| :--- | :--- | :--- | :--- |
| **Health Probes** (`/health/live`, `/health/ready`) | Public, non-sensitive payloads only | Keep public without DB credentials/diagnostics | Same |
| **Student Read / Q&A** (`regulations`, `versions`, `documents`, `pages/*/preview`, `query`, `citations`, `feedback`) | Not yet implemented | Anonymous public read-only corpus access protected by rate limiting; strict no-write boundary on regulations/documents | Optional campus SSO / RBAC if internal draft regulations are hosted |
| **Admin Ingestion & Management** (`/api/v1/admin/*`) | Bearer auth implemented for `POST /api/v1/admin/documents/upload` | Centralized `Depends(require_admin)` (`src/studyreg/api/dependencies/admin.py`) reading app-scoped `ADMIN_API_TOKEN` (`SecretStr`, optional, no default): fails closed with `503` if unset/blank, accepts only `Authorization: Bearer <token>` via `secrets.compare_digest()`, returns `401` (`WWW-Authenticate: Bearer`) otherwise, never logs/exposes tokens, and rejects tokens in query/cookies/form fields | University OIDC / Shibboleth SSO with RBAC (`Student`, `Advisor`, `Admin`) |

- **CORS Policy (Planned Phase 1):** Explicit origin allowlist in backend settings matching the React/Vite origin (`http://localhost:5173` in local dev; HTTPS origin in deployment) — never wildcard `*` on credentialed/admin endpoints.

---

## 2. Database Role Separation & Transaction Ownership

- **PostgreSQL 15 Least-Privilege Roles (Implemented & Verified):**
  - `studyreg_app`: Runtime role used exclusively by FastAPI and background ingestion workers; permitted `USAGE` on schema `studyreg` and `SELECT, INSERT, UPDATE, DELETE` on application tables, **no `CREATE` DDL or table ownership**.
  - `studyreg_migrator`: Schema owner used exclusively by Alembic migrations (`for_migration=True`).
  - `postgres`: Prohibited in runtime/migration `.env` settings (`Settings` validator rejects `'postgres'`).
- **Transaction Boundaries (`src/studyreg/db/session.py`):**
  - FastAPI routes inject `Session` via `Depends(get_db_session)`; background tasks use `with db_session() as session:`.
  - Repositories execute queries and `session.flush()` only; Application Services explicitly call `session.commit()`. Any unhandled exception rolls back (`session.rollback()`) and closes cleanly.
  - Pool connections are strictly capped per process (`DB_POOL_SIZE + DB_MAX_OVERFLOW <= 10`, `pool_pre_ping=True`, `hide_parameters=True`).
- **Historical Data Protection:** Foreign keys use `ON DELETE RESTRICT` across `regulations`, `regulation_versions`, `source_documents`, `document_pages`, `sections`, `paragraphs`, `document_tables`, `chunks`, `chunk_elements`, `ingestion_jobs`, and `ingestion_events` so historical regulations and audit trails cannot be silently cascade-deleted.

---

## 3. Untrusted PDF Upload & File Storage Security

Every uploaded PDF is treated as untrusted input:
1. **Type & Size Enforcement:** `POST /api/v1/admin/documents/upload` reads `UploadFile` incrementally in fixed 64 KiB chunks into `UploadOrchestrationService` and closes the file stream in `finally` (note: Starlette's multipart parser spools the incoming request body into `SpooledTemporaryFile` before the route handler executes, so route chunking avoids reading the whole file into a single Python `bytes` buffer rather than preventing upstream multipart spooling). Enforce configurable size limit (`<= 50 MiB` default, `413` on excess) and `%PDF-` magic bytes (`415` on failure) inside `LocalDocumentStorage`; PyMuPDF parse inspection runs in subsequent ingestion stages. Never trust client `Content-Type` or filename extension alone.
2. **Filename & Path Traversal Prevention:** Never construct disk paths from client `original_filename`. Generate UUID-based relative `storage_key`s (`documents/{version_id}/{doc_id}.pdf` and `pages/{doc_id}/page_{p:04d}.png`) validated through `validate_storage_key()` and enforced in PostgreSQL by `ck_source_documents_storage_key_safe`. Resolve disk paths strictly inside configured `DOCUMENT_STORAGE_DIR` / `DATA_DIR` / `TEMP_STORAGE_DIR` and verify `.resolve().is_relative_to(base_dir)`.
3. **Active Content Isolation & Cleanup:** Disable/ignore PDF JavaScript/embedded launch actions during PyMuPDF/Docling extraction; delete scratch 300 DPI OCR images immediately in `finally` blocks to keep temp storage clean within the **10 GB** limit.
4. **Prompt Injection Boundary:** Extracted PDF text and tables are wrapped in XML delimiters (`<regulation_context>`) with system instructions treating regulation text strictly as untrusted data.

---

## 4. PII Protection Across Logs, Errors & External Providers

- **Single Source of Truth (`src/studyreg/security/pii.py`):**
  - `scrub_pii()` deterministically masks email addresses (`[REDACTED_EMAIL]`), German/international phone numbers (`[REDACTED_PHONE]`), strict ASCII supported-country MOD-97 IBANs (`[REDACTED_IBAN]`), and contextual student/matriculation IDs (`[REDACTED_STUDENT_ID]`) without mutating inputs or storing modified regulation text.
  - *Honest limitation:* Regex/checksum scrubbing reduces PII exposure risk significantly, **but does not guarantee complete anonymization** (e.g., free-form names or unstructured home addresses).
- **Logging (`src/studyreg/security/logging.py`):**
  - `PIISafeLoggingFilter` (installed idempotently on `studyreg`, `studyreg.api`, and active descendant/non-root ancestor handlers in `create_app()`) scrubs log messages, `args`, structured `extra` dicts/lists, `exc_info`, `exc_text`, and `stack_info` without recursive logging, replacing failed redactions with static fallback markers.
- **Outbound LLM Boundary (`src/studyreg/providers/boundary.py`):**
  - Any external LLM call (`eu_api`) must first construct an `OutboundLLMRequest` via `prepare_outbound_llm_request()`, scrubbing only `role == "user"` turns while leaving `system_prompt`, `system`/`assistant` turns, retrieved regulation `context_chunks`, and original internal student questions intact. Failure raises `ProviderExecutionError(..., error_code="OUTBOUND_SCRUB_ERROR") from None` with raw cause chaining suppressed.
- **Phase 1 Cleanup Note:** Consolidate `_BEARER_OR_HEADER_PATTERN` and `sanitize_error_message()` under `studyreg.security` (keeping backward-compatible re-exports in `studyreg.models.validators`) to remove current helper duplication.

---

## 5. Rate Limiting, Provider Reliability & Idempotent Ingestion

- **Rate Limiting Strategy (MVP Without Redis):** Apply lightweight ASGI/FastAPI in-process sliding-window or token-bucket rate limiting per client IP on expensive endpoints (`/api/v1/query`, `/api/v1/feedback`, `/api/v1/admin/*`), returning `429 Too Many Requests` with `Retry-After` cleanly.
- **Provider Timeouts & Error Scrubbing:** All provider calls honor `EMBEDDING_TIMEOUT_SECONDS` / `LLM_TIMEOUT_SECONDS` (`(0, 300.0]`). Timeouts and vendor HTTP errors translate into `ProviderTimeoutError` / `ProviderExecutionError`, whose messages pass through `_scrub_provider_message()` (stripping URLs, query secrets, bearer headers, paths, and PII). API handlers translate these to safe `503` / `504` JSON responses (`detail` without stack traces or internal URLs).
- **Idempotent Ingestion, Filesystem/DB Consistency & Reconciliation:**
  - PostgreSQL and the local filesystem do **not** share an atomic two-phase transaction; DB rollbacks never reverse filesystem writes.
  - Uploads assign a server-generated `upload_uuid`, hold an exclusive OS lock on a stable sentinel `{upload_uuid}.lock` (never unlinked while active to avoid POSIX inode races), stream/validate `{upload_uuid}.tmp`, commit a durable Phase 1 `upload_intents` record (`status='promoting'`, `expected_sha256`, `lease_expires_at`) **before** promoting to `DOCUMENT_STORAGE_DIR/`, fence Transaction A with `WHERE status='promoting'`, and release `.lock` only after Transaction A completes (reclaiming only `.tmp` payloads on failure). Duplicate byte-identical uploads within a `RegulationVersion` fail via `uq_source_documents_version_checksum` (`409`), and staged previews promote to `DATA_DIR/pages/{source_document_id}/` immediately before Transaction C completion.
  - Preview endpoints verify permanent PNG existence/readability before serving and never silently serve missing or corrupted artifacts.
  - Idempotent reconciliation (`docs/INGESTION_DESIGN.md` Sections 3–5, supporting `--dry-run` and concurrent-runner `SKIP LOCKED` safety) handles promoted-preview/Transaction-C-rollback orphans (Scenario A), missing/corrupted completed previews (`degraded` status + repair, Scenario B), crashed-worker scratch cleanup (Scenario C), and `'promoting' → 'cleanup_pending' → 'cleaned'` crash recovery for pre-Transaction-A promoted PDFs. Deletion requires **both** verified lack of active ownership/lease (`.lock` / `upload_intents` / `IngestionJob` DB lease) and a conservative grace threshold, verifies `expected_sha256` before any delete (stopping on mismatch), reconciles `upload_intents` back to `'registered'` if a `SourceDocument` exists, and **never auto-deletes** historical PDFs or unverified files lacking an abandoned `upload_intents` record (`ON DELETE RESTRICT` enforced).
  - Manual retries (`POST /api/v1/admin/documents/{id}/reingest`) allocate `attempt_number + 1` and clean previously committed derived rows in reverse FK dependency order (`chunk_embeddings` → `chunk_elements` → `chunks` → `document_tables` → `paragraphs` → `sections` → `document_pages`).
