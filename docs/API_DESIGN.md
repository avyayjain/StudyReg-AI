# StudyReg AI — REST API Design & Planned Contracts

- **Document Status:** Revised v2.0 (Phase 1C Multi-Program, RBAC & Semantic Cache Contracts)
- **Implementation Status:** Currently implemented routes are `GET /health/live`, `GET /health/ready` (`src/studyreg/api/routes/health.py`), and `POST /api/v1/admin/documents/upload` (`src/studyreg/api/routes/documents.py`). All multi-program, OIDC auth, catalog, Q&A, citation, and page preview `/api/v1/*` contracts below are **planned blueprints** staged across **Phase 1D–2A**.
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
| **Current Principal & Programs** | `/api/v1/me`, `/api/v1/programs*` | **Login-required default (`401` if unauthenticated)**; optional guest public view only if `AUTH_ALLOW_ANONYMOUS_PUBLIC=True`; writes restricted by role | Planned (Phase 1D-D) |
| **Regulations & Versions** | `/api/v1/regulations*`, `/api/v1/versions*` | Program/visibility-scoped read (authenticated default); Coordinator (assigned) or Platform Admin write | Planned (Phase 1D–1E) |
| **Documents & Page Previews** | `/api/v1/documents*`, `/api/v1/admin/documents/upload` | **Upload implemented** (bootstrap `ADMIN_API_TOKEN` → upgraded in Phase 1D-D to Coordinator/Admin OIDC RBAC); read & PNG preview enforce auth & program/visibility AuthZ | **Partial (Upload Done)** |
| **Platform & Coordinator Admin** | `/api/v1/admin/programs*`, `/api/v1/admin/users*`, `/api/v1/admin/audit-logs` | `Platform Administrator` (global/programs/memberships) or scoped `Program Coordinator` | Planned (Phase 1D-D) |
| **Program-Aware Q&A, Citations & Feedback** | `/api/v1/query`, `/api/v1/citations/*`, `/api/v1/feedback` | **Login-required default (`AUTH_ALLOW_ANONYMOUS_PUBLIC=False`)** + authorized `study_program_id` + rate limit | Planned (Phase 1E) |

---

## 2. Health & Readiness Contracts (`GET /health/live`, `GET /health/ready`)

- `GET /health/live`: Process liveness without DB/Redis network I/O.
- `GET /health/ready`: Checks PostgreSQL 15 connectivity, `studyreg` schema, `pgvector`, and `Vector(384)` readiness strictly (`503` on failure). Once `SemanticCacheProvider` and `DocumentStorage` health hooks land, optional dependencies (`cache_status`: `"ok" | "degraded" | "disabled"`) report status cleanly without marking `/health/ready` unhealthy on Redis cache loss (preserving fail-open SLA).

---

## 3. Identity & Multi-Program Catalog Contracts (Planned Phase 1D)

### 3.1 `GET /api/v1/me`
- **Auth:** Authenticated Bearer JWT (`OIDC` / dev).
- **Response (`200 OK`):** `PrincipalSummaryResponse` (`user_id`, `global_role`, `program_memberships: list[{study_program_id, institution_id, program_code, title, role, status}]`).

### 3.2 `GET /api/v1/programs` & `GET /api/v1/programs/{program_id}`
- **Purpose:** List study programs the caller is authorized to browse/query (zero hardcoded MPMD/MBS lists in UI).
- **Query Params:** `institution_id: UUID | None`, `q: str | None`, `include_inactive: bool = False`, `limit`, `offset`.
- **Response (`200 OK`):** `StudyProgramListResponse` (`id`, `institution_id`, `institution_name`, `program_code`, `title`, `degree_type`, `faculty`, `default_language`, `is_active`) and detail including applicable `RegulationSummary` records (`applicability_scope`, `is_primary`, current version).

### 3.3 `POST /api/v1/admin/institutions`, `POST /api/v1/admin/programs` & `PATCH /api/v1/admin/programs/{program_id}`
- **Auth:** `Platform Administrator` only (`403` for Coordinator/Faculty/Student).
- **Request:** `InstitutionCreateRequest` (`name: str`, `is_active: bool = True`); `StudyProgramCreateRequest` (`institution_id: UUID`, `program_code` unique within `institution_id`, `title`, `degree_type`, `faculty`, `default_language`).
- **Audit:** Records `INSTITUTION_CREATED` / `PROGRAM_CREATED` / `PROGRAM_UPDATED` in `security_audit_logs`.

### 3.4 `POST /api/v1/admin/programs/{program_id}/regulations` & `DELETE .../regulations/{regulation_id}`
- **Purpose:** Link/unlink a same-institution `Regulation` to a `StudyProgram` via `ProgramRegulationApplicability` (`is_primary`, `effective_from`, `effective_to`), updating affected `study_programs.corpus_fingerprint` **within the same PostgreSQL transaction** while holding a row lock on the parent `Regulation` (`FOR UPDATE`) so prior semantic cache entries become immediately unreachable (async best-effort Redis cleanup follows commit).
- **Applicability & Cardinality Rules:**
  - `program_specific`: requires explicit link (`== 1` program; DB partial unique index `uq_pra_single_program_specific` + lock-guarded check reject a second program with `409`/`422`).
  - `shared`: requires explicit links (`>= 2` programs before activation/publishing; `422` on invalid cardinality).
  - `institution_wide`: cannot be added to `program_regulation_applicability` (`422` rejected; DB `CHECK` + composite FK enforces `0` links).
  - Cross-institution links rejected by composite same-institution FK (`422`/`409`).
- **Auth:** `Platform Administrator` OR assigned `Program Coordinator` for `program_id` (excluding `institution_wide` regulations, which remain `Platform Administrator`-only).

### 3.5 `PUT /api/v1/admin/programs/{program_id}/memberships/{user_id}` & `GET /api/v1/admin/audit-logs`
- **Auth:** `Platform Administrator` only. Upserts current `UserProgramMembership` (`role`: `student | faculty | program_coordinator`, `status`: `active | suspended | revoked`, `expires_at`) and queries `security_audit_logs` indexed by `occurred_at`, `actor_type`, `actor_user_id`, `action`, `institution_id`, and `study_program_id`.

---

## 4. Regulations, Versions, Documents & Previews

### 4.1 `POST /api/v1/admin/regulations`, `POST .../versions`, `POST .../activate`
- **Extended Fields:** `RegulationCreateRequest` includes `institution_id: UUID`, `applicability_scope: Literal["program_specific", "shared", "institution_wide"]`, `visibility: Literal["public", "program_members", "staff_only", "admin_only"]`, and optional initial `study_program_ids: list[UUID]`.
- **Auth:** `Platform Administrator` for `institution_wide` or multi-program `shared` regulations; assigned `Program Coordinator` allowed for their `program_specific` regulations. Version activation locks parent `Regulation`, validates cardinality (`program_specific == 1`, `shared >= 2`, `institution_wide == 0`), updates `is_current=True`, and bumps affected `study_programs.corpus_fingerprint` (`program_specific`/`shared`) or `institutions.corpus_fingerprint` (`institution_wide`) inside the same transaction.

### 4.2 `POST /api/v1/admin/documents/upload` *(Implemented; RBAC Upgrade Planned Phase 1D)*
- **Current Implemented Contract (`src/studyreg/api/routes/documents.py`):** Protected by fail-closed `require_admin` (`ADMIN_API_TOKEN` bearer token, `401` / `503`), accepting `multipart/form-data` (`file`, `regulation_version_id`, `language`, `document_type`), returning `202 Accepted` (`DocumentUploadResponse`) via `UploadOrchestrationService`.
- **Phase 1D Upgrade:** Accepts OIDC `Platform Administrator` or authorized `Program Coordinator` for every program linked to `regulation_version_id` (while retaining `ADMIN_API_TOKEN` strictly for explicit break-glass setup/recovery, logged in `security_audit_logs`). No existing field names or `UploadOrchestrationService` invariants break.

### 4.3 `GET /api/v1/versions/{version_id}/documents`, `GET /api/v1/documents/{document_id}`, `GET .../pages/{page_number}/preview`
- **Authorization:** Verifies the caller has visibility access to at least one `StudyProgram` linked to the document's `Regulation` (or `institution_wide` match) before returning metadata or streaming `image/png` (`403` / `404` otherwise). Never returns raw `storage_key`s or S3 internal keys.

### 4.4 `POST /api/v1/admin/documents/{document_id}/reingest`, `GET /api/v1/admin/ingestion-jobs/{job_id}*`
- **Auth:** `Platform Administrator` or assigned `Program Coordinator` for the document's program scope. Re-ingestion creates a new `IngestionJob` (`job_type="reingestion"`), preserving prior history and refreshing `corpus_fingerprint` on Transaction C.

---

## 5. Program-Aware Q&A, Citations & Feedback (Planned Phase 1E–2A)

### 5.1 `POST /api/v1/query`
- **Auth & Rate Limit:** **Login-required default (`AUTH_ALLOW_ANONYMOUS_PUBLIC=False`)** — requires verified Bearer JWT principal authorized for `study_program_id` (`401` if unauthenticated, `403` if unauthorized; anonymous guest access to `public` regulations requires explicit `AUTH_ALLOW_ANONYMOUS_PUBLIC=True`) + per-user/IP rate limit (`429`).
- **Request (`QueryRequest`):**
  - `study_program_id: UUID` *(required program context — no hardcoded default)*
  - `question: str` (`3..2000` chars, non-blank)
  - `regulation_version_id: UUID | None = None` *(optional specific historical cohort version within that program's applicable regulations; defaults to current active versions)*
  - `language_preference: Literal["auto", "de", "en"] = "auto"`
  - `conversation_history: list[ConversationTurn] = []` (`max_length=6`; disables semantic cache storage when non-empty)
  - `bypass_cache: bool = False` *(optional for admin/verification use)*
- **Response (`200 OK` — `QueryResponse`):**
  - `query_id: UUID`
  - `study_program_id: UUID`
  - `answer: str`, `abstained: bool`, `abstention_reason: str | None`, `answer_language: Literal["de", "en"]`
  - `cache_hit: bool` *(observability flag; false on miss/NoOp/fail-open)*
  - `applied_regulations: list[AppliedRegulationScope]` *(shows which `program_specific`, `shared`, and `institution_wide` regulations were searched)*
  - `citations: list[VerifiedCitation]` (`citation_tag`, `chunk_id`, `document_id`, `document_title`, `section_path`, `page_start`, `page_end`, `extraction_methods`, `verbatim_excerpt`, `page_image_url`, `page_preview_available`)
  - `disclaimer: str`
- **Errors:** `401`/`403` unauthorized program/visibility, `404` unknown program/version, `422` validation error, `429` rate limit, `503`/`504` DB or AI provider timeout/unavailable (never failing on Redis cache error).

### 5.2 `GET /api/v1/citations/{chunk_id}` & `POST /api/v1/feedback`
- **`GET /api/v1/citations/{chunk_id}`:** Re-verifies caller's program/visibility permission over the chunk's `Regulation` before returning verbatim paragraphs, tables, and preview links (`403` on cross-program unauthorized probe).
- **`POST /api/v1/feedback`:** Records PII-scrubbed feedback (`helpful`/`unhelpful`, category, comment) linked to `query_id` in PostgreSQL.
