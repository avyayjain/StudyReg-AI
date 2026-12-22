# StudyReg AI — REST API Design & Planned Contracts

- **Document Status:** Revised v2.0 (Phase 1C Multi-Program, RBAC & Semantic Cache Contracts)
- **Implementation Status:** Implemented routes include `GET /health/live`, `GET /health/ready`, `GET /api/v1/me`, `GET /api/v1/programs*`, `GET /api/v1/programs/{program_id}/regulations`, `GET /api/v1/programs/{program_id}/documents/{document_id}/status`, `POST /api/v1/programs/{program_id}/qa`, platform-admin membership/audit/catalog routes, and `POST /api/v1/admin/documents/upload`. Citation lookup, page previews, and feedback remain planned.
- **API Consumer:** Standalone React + TypeScript + Vite + Tailwind CSS SPA (future authorized API clients optional).

---

## 1. Cross-Cutting API Conventions

### 1.1 Standard Error Envelope
Global handlers (`src/studyreg/api/main.py`) return sanitized, predictable JSON payloads without stack traces, SQL, DB URLs, filesystem paths, tokens, or PII:

```json
{
  "detail": "Human-readable safe error message.",
  "error_code": "OPTIONAL_STABLE_CODE"
}
```

- HTTP `401` → `{"detail": "Request failed."}` (`WWW-Authenticate: Bearer`)
- HTTP `403` → `{"detail": "Forbidden."}`
- HTTP `404` → `{"detail": "Not Found"}`
- HTTP `405` → `{"detail": "Method Not Allowed"}`
- HTTP `422` → `{"detail": "Request validation failed."}`
- HTTP `429` → `{"detail": "Rate limit exceeded."}` (`Retry-After`)
- HTTP `500` → `{"detail": "Internal server error."}`
- HTTP `503` / `504` → Sanitized unavailable / provider timeout responses (`detail` stripped of secrets/URLs).

### 1.2 Endpoint Groups & Authorization Overview

| Group | Base Path | Auth & RBAC Requirement | Status |
| :--- | :--- | :--- | :--- |
| **Health & Readiness** | `/health/*` | Public (`503` if mandatory PG fails; optional Redis status reported non-fatally) | **Implemented** |
| **Current Principal & Programs** | `/api/v1/me`, `/api/v1/programs*` | **Login-required (`401` if unauthenticated)**; program list/detail scoped by active memberships/admin role | **Implemented (Phase 1D-D)** |
| **Regulations & Versions** | `/api/v1/programs/{program_id}/regulations` | Program membership + SQL-filtered regulation visibility; only current, applicable regulations with retrievable committed documents | **Catalog read implemented (Phase 1F API readiness); admin writes remain planned** |
| **Documents & Page Previews** | `/api/v1/programs/{program_id}/documents/{document_id}/status`, `/api/v1/admin/documents/upload`, `/api/v1/documents*` | Status read enforces program applicability and regulation visibility; upload remains Platform Admin or authorized Program Coordinator; page preview remains planned | **Partial (upload + status implemented)** |
| **Platform & Coordinator Admin** | `/api/v1/admin/institutions`, `/api/v1/admin/programs*`, `/api/v1/admin/users*`, `/api/v1/admin/audit-logs` | `Platform Administrator` (`require_platform_admin`) for institution/program/membership/audit management | **Implemented (Phase 1D-D)** |
| **Program-Aware Q&A, Citations & Feedback** | `POST /api/v1/programs/{program_id}/qa`, `/api/v1/citations/*`, `/api/v1/feedback` | Q&A requires authenticated program access and returns verified evidence citations with safe abstention; citation lookup and feedback remain planned | **Q&A implemented (Phase 1E-F); citation lookup and feedback planned** |

---

## 2. Health & Readiness Contracts (`GET /health/live`, `GET /health/ready`)

- `GET /health/live`: Process liveness without DB/Redis network I/O.
- `GET /health/ready`: Checks PostgreSQL 15 connectivity, `studyreg` schema, `pgvector`, and `Vector(384)` readiness strictly (`503` on failure). Once `SemanticCacheProvider` and `DocumentStorage` health hooks land, optional dependencies (`cache_status`: `"ok" | "degraded" | "disabled"`) report status cleanly without marking `/health/ready` unhealthy on Redis cache loss (preserving fail-open SLA).

---

## 3. Identity & Multi-Program Catalog Contracts (Implemented Phase 1D-D)

### 3.1 `GET /api/v1/me`
- **Auth:** Authenticated Bearer JWT (`OIDC` / non-prod `dev`).
- **Response (`200 OK`):** `MeResponse` (`user_id`, `global_role`, `is_active`, `memberships: list[{study_program_id, institution_id, role, status, expires_at}]` containing active unexpired grants only; never returns `external_subject`, raw claims, or bearer tokens).

### 3.2 `GET /api/v1/programs` & `GET /api/v1/programs/{program_id}`
- **Purpose:** List study programs the caller is authorized to browse/query (zero hardcoded MPMD/MBS lists in UI).
- **Visibility Scoping:** `Platform Administrator` sees all active programs; non-admin authenticated callers see only active programs for which they hold an active unexpired membership. `GET /api/v1/programs/{program_id}` enforces `require_program_access` (`403` when unauthorized, `404` when missing or inactive for non-admins).
- **Query Params (`GET /api/v1/programs`):** `institution_id: UUID | None`, `limit: int = 100`, `offset: int = 0`.
- **Response (`200 OK`):** `ProgramListResponse` / `ProgramSummaryResponse` (`id`, `institution_id`, `program_code`, `title`, `degree_type`, `faculty`, `default_language`, `corpus_fingerprint`, `is_active`, `created_at`, `updated_at`).

### 3.3 `GET /api/v1/admin/institutions`, `GET /api/v1/admin/programs` & `POST /api/v1/admin/programs`
- **Auth:** `Platform Administrator` only (`require_platform_admin`, `403` for Coordinator/Faculty/Student).
- **Request (`POST /api/v1/admin/programs`):** `CreateProgramRequest` (`institution_id: UUID`, `program_code` unique within `institution_id`, `title`, `degree_type`, `faculty`, `default_language`, `is_active`).
- **Audit:** Records `program.created` in `security_audit_logs` within the same PostgreSQL transaction.

### 3.4 `POST /api/v1/admin/programs/{program_id}/regulations` & `DELETE .../regulations/{regulation_id}` *(Planned)*
- **Purpose:** Link/unlink a same-institution `Regulation` to a `StudyProgram` via `ProgramRegulationApplicability` (`is_primary`, `effective_from`, `effective_to`), updating affected `study_programs.corpus_fingerprint` **within the same PostgreSQL transaction** while holding a row lock on the parent `Regulation` (`FOR UPDATE`) so prior semantic cache entries become immediately unreachable (async best-effort Redis cleanup follows commit).
- **Applicability & Cardinality Rules:**
  - `program_specific`: requires explicit link (`== 1` program; DB partial unique index `uq_pra_single_program_specific` + lock-guarded check reject a second program with `409`/`422`).
  - `shared`: requires explicit links (`>= 2` programs before activation/publishing; `422` on invalid cardinality).
  - `institution_wide`: cannot be added to `program_regulation_applicability` (`422` rejected; DB `CHECK` + composite FK enforces `0` links).
  - Cross-institution links rejected by composite same-institution FK (`422`/`409`).
- **Auth:** `Platform Administrator` OR assigned `Program Coordinator` for `program_id` (excluding `institution_wide` regulations, which remain `Platform Administrator`-only).

### 3.5 `GET/POST /api/v1/admin/users/{user_id}/memberships`, `PATCH /api/v1/admin/users/{user_id}/memberships/{membership_id}` & `GET /api/v1/admin/audit-logs`
- **Auth:** `Platform Administrator` only (`require_platform_admin`).
- **Membership Mutations:** Creates (`201 Created`, `409` on duplicate `(user_id, study_program_id)`) or updates (`PATCH`: role, status transitions `active` / `suspended` / `revoked`, `expires_at`) `UserProgramMembership` (`student | faculty | program_coordinator`; `platform_admin` rejected), persisting corresponding `membership.*` audit events atomically inside the same transaction.
- **Audit Query (`GET /api/v1/admin/audit-logs`):** Paginated, newest-first sanitized query over `security_audit_logs` supporting `action`, `outcome`, `actor_type`, `actor_user_id`, `resource_type`, `resource_id`, `institution_id`, `study_program_id`, `limit` (`1..100`, default `50`), and `offset`.

---

## 4. Regulations, Versions, Documents & Previews

### 4.1 `POST /api/v1/admin/regulations`, `POST .../versions`, `POST .../activate` *(Planned)*
- **Extended Fields:** `RegulationCreateRequest` includes `institution_id: UUID`, `applicability_scope: Literal["program_specific", "shared", "institution_wide"]`, `visibility: Literal["public", "program_members", "staff_only", "admin_only"]`, and optional initial `study_program_ids: list[UUID]`.
- **Auth:** `Platform Administrator` for `institution_wide` or multi-program `shared` regulations; assigned `Program Coordinator` allowed for their `program_specific` regulations. Version activation locks parent `Regulation`, validates cardinality (`program_specific == 1`, `shared >= 2`, `institution_wide == 0`), updates `is_current=True`, and bumps affected `study_programs.corpus_fingerprint` (`program_specific`/`shared`) or `institutions.corpus_fingerprint` (`institution_wide`) inside the same transaction.

### 4.2 `POST /api/v1/admin/documents/upload` *(Implemented; Phase 1D-D OIDC/RBAC Cutover)*
- **Implemented Contract (`src/studyreg/api/routes/documents.py`):** Requires authenticated human OIDC/Dev Bearer JWT (`get_current_human_principal`) — `ADMIN_API_TOKEN` is rejected (`401`). Resolves `regulation_version_id` -> `Regulation` -> `program_regulation_applicability` server-side from PostgreSQL (never trusting client program IDs) and enforces `AuthorizationPolicy`: `Platform Administrator`, or active unexpired `program_coordinator` for the linked program (`program_specific`) or **all** linked programs (`shared`), while keeping `institution_wide` strictly `Platform Administrator`-only (`403` for students, faculty, non-linked coordinators, and non-admin `institution_wide`).
- **Audit & Registration:** Accepts `multipart/form-data` (`file`, `regulation_version_id`, `language`, `document_type`), returns `202 Accepted` (`DocumentUploadResponse`) via `UploadOrchestrationService`, commits `document.uploaded` (`succeeded`) inside Transaction A without holding DB transactions during file I/O, and records sanitized `denied`/`failed` audit events separately when actor identity is known.

### 4.3 `GET /api/v1/versions/{version_id}/documents`, `GET /api/v1/documents/{document_id}`, `GET .../pages/{page_number}/preview`
- **Authorization:** Verifies the caller has visibility access to at least one `StudyProgram` linked to the document's `Regulation` (or `institution_wide` match) before returning metadata or streaming `image/png` (`403` / `404` otherwise). Never returns raw `storage_key`s or S3 internal keys.

### 4.4 `POST /api/v1/admin/documents/{document_id}/reingest`, `GET /api/v1/admin/ingestion-jobs/{job_id}*`
- **Auth:** `Platform Administrator` or assigned `Program Coordinator` for the document's program scope. Re-ingestion creates a new `IngestionJob` (`job_type="reingestion"`), preserving prior history and refreshing `corpus_fingerprint` on Transaction C.

---

## 4.5 Program Regulation Catalog & Document Processing Status (Implemented Phase 1F API Readiness)

### `GET /api/v1/programs/{program_id}/regulations`

- **Auth:** Authenticated human principal with active access to `program_id`; unauthenticated requests return `401`, unauthorized program access returns `403`.
- **Scope:** Uses the existing `ProgramAdminService` / `ProgramApplicabilityRepository` eligibility query. The database query filters by active program and institution, current regulation version, committed retrievable source document, effective applicability date, and the exact visibility levels allowed for the caller. Students cannot receive `staff_only` or `admin_only` regulations; `admin_only` remains Platform Administrator-only.
- **Response (`200 OK`):** `RegulationCatalogResponse` containing `study_program_id`, UTC `as_of_date`, `total`, and sanitized regulation items (`id`, `title`, `regulation_code`, `description`, `applicability_scope`, timestamps). Storage keys, source filenames, and internal job metadata are not returned.
- **Empty catalog:** Returns `200 OK` with `items: []` and `total: 0` when no eligible visible regulations exist.

### `GET /api/v1/programs/{program_id}/documents/{document_id}/status`

- **Auth:** Authenticated human principal with active program access. The document must belong to a regulation in the same institution and be applicable to the requested program on the current UTC date; regulation visibility is checked before returning status.
- **Response (`200 OK`):** `DocumentProcessingStatusResponse` with document/regulation/version IDs, language, document type, processing status, page count, timestamps, and a nullable latest-job summary (`id`, `status`, `job_type`, `attempt_number`, `started_at`, `completed_at`).
- **Not exposed:** Storage keys, original filenames, worker IDs, lease/heartbeat data, raw exceptions, and sanitized internal error text are deliberately omitted.
- **Errors:** `401` unauthenticated; `403` unauthorized program or visibility; `404` for missing, cross-program, cross-institution, or non-applicable documents.

## 5. Program-Aware Q&A, Citations & Feedback

### 5.1 `POST /api/v1/programs/{program_id}/qa` *(Implemented Phase 1E-F)*

- **Auth:** Authenticated human principal with active access to `program_id`; `401` if unauthenticated and `403` if the caller lacks program access. The route rejects inactive/missing programs with `404`.
- **Request (`QARequest`):**
  - `question: str` (`3..2000` characters; non-blank)
  - `regulation_version_id: UUID | None = None`
  - `effective_on: date | None = None`
- **Response (`200 OK` — `QAResponse`):**
  - `status: "answered" | "abstained`
  - `abstained: bool`, `abstention_reason: str | None`
  - `answer: str`
  - `citations: list[QACitationResponse]` with `chunk_id`, `source_document_id`, `regulation_id`, `regulation_version_id`, `section_id`, `page_start`, `page_end`, `language`, `excerpt`, `rrf_score`, and `rerank_score`
  - `reranked: bool`, `retrieval_fallback_reason: str | None`, `provider_id: str | None`, `model_id: str | None`
- **Safe abstention reasons:** `insufficient_evidence`, `conflicting_evidence`, `retrieval_failed`, `generation_unavailable`, `malformed_provider_output`, and `ungrounded_generation`. Citations are reconstructed from retrieved evidence, not trusted from generated model output.

### 5.2 Citation lookup & feedback *(Planned)*

- A future `GET /api/v1/citations/{chunk_id}` must re-verify the caller's program and regulation visibility permissions before returning any additional source material.
- A future `POST /api/v1/feedback` will record PII-scrubbed feedback linked to a Q&A interaction.
