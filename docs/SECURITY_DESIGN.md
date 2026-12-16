# StudyReg AI — Security, Identity, Authorization & Reliability Design

- **Document Status:** Revised v2.2 (Phase 1D-D Security Audit Trail, Membership Administration & Protected API Cutover)
- **Implemented Baseline (Phase 0 – Phase 1D-D):** Secrets/Settings guardrails, dormant fail-closed `ADMIN_API_TOKEN` dependency (`require_admin`, never accepted on ordinary endpoints), least-privilege DB role separation (`studyreg_app` vs. `studyreg_migrator`) with `SELECT, INSERT`-only append-only privileges on `studyreg.security_audit_logs`, `validate_storage_key`, `validate_sha256_checksum`, `scrub_pii`, `is_valid_iban`, `PIISafeLoggingFilter`, `OutboundLLMRequest`, sanitized FastAPI error handlers, sentinel lock exclusion, bounded storage reconciliation, configurable `AUTH_PROVIDER` (`OIDCJWKSIdentityProvider` + non-prod `DevTokenIdentityProvider`), `OIDCWorkerIdentityProvider`, `UserRepository`/`UserProgramMembershipRepository`, `IdentityResolutionService`, `AuthorizationPolicy`, `SecurityAuditLogRepository`/`SecurityAuditService`, `MembershipAdministrationService`, `/api/v1/me`, `/api/v1/programs*`, `/api/v1/admin/*` management APIs, and `POST /api/v1/admin/documents/upload` OIDC/RBAC cutover.
- **Planned Stage 2 Extensions:** Distributed rate limiting and S3-compatible IAM boundary (Stage 2).

---

## 1. Identity, Authentication & Authorization Separation

StudyReg AI strictly separates **Authentication** (*who is calling?*) from **Authorization** (*which programs, visibilities, and actions may they perform?*):

1. **Configurable `IdentityProvider` (OIDC / OAuth2 — No Vendor Lock-In):**
   - Production authentication verifies `Authorization: Bearer <jwt>` against configurable `OIDC_ISSUER_URL`, `OIDC_AUDIENCE`, and cached remote JWKS keys without assuming HTW SSO or any fixed university vendor.
   - **Initial Pilot Policy (Login Required by Default):** `AUTH_ALLOW_ANONYMOUS_PUBLIC=False` is the strict default for the initial pilot; unauthenticated requests to domain endpoints fail closed with `401 Unauthorized`. Anonymous access must be **explicitly enabled** via institutional configuration (`AUTH_ALLOW_ANONYMOUS_PUBLIC=True`). **`Regulation.visibility == 'public'` alone NEVER grants anonymous query permission.**
   - Validates signature, `iss`, `aud`, `exp`, and `nbf` (clock skew `<= 60s`). Missing/invalid/expired tokens fail closed with `401 Unauthorized` (`WWW-Authenticate: Bearer`) and sanitized JSON (`{"detail": "Request failed."}`).
   - Local development supports an explicit signed-token `DevTokenIdentityProvider` configured solely via the canonical `AUTH_PROVIDER="dev"` setting (`DEV_AUTH_SECRET`), **rejected at Settings validation when `APP_ENV="production"`** and never accepted for worker service authentication.
2. **Strict Identity Separation (`User` vs. `Worker Service` vs. `DB Roles` vs. `ADMIN_API_TOKEN`):**
   - **PostgreSQL Database Roles (`studyreg_app`, `studyreg_migrator`):** Connection-layer SQL roles governing table/schema privileges only. **`studyreg_app` must never be treated or used as a worker or user authentication identity.**
   - **Human User Identity (`HumanPrincipal`, `actor_type="human_user"`):** Authenticated via `IdentityProvider` `(issuer, external_subject)` mapped authoritatively against PostgreSQL `users` (`global_role`, `is_active`) and `user_program_memberships` (`role`, `status`, `expires_at`). External JWT role claims are never trusted as application grants, and initial `platform_admin` assignment strictly requires an explicit trusted operator bootstrap action (the first authenticated user is never auto-promoted).
   - **Worker Service Identity (`WorkerServicePrincipal`, `actor_type="worker_service"` / `"reconciler_job"`):** Workers authenticate internal machine-to-machine calls via `WorkerIdentityProvider` (`OIDCWorkerIdentityProvider` verifying client-credentials OIDC JWTs against dedicated `WORKER_OIDC_AUDIENCE`, `WORKER_ALLOWED_CLIENT_IDS`, and narrow `WORKER_ALLOWED_SCOPES` behind a replaceable protocol so mTLS can be added later), distinct from human users and DB roles, while carrying per-process `worker_id` for PostgreSQL job lease fencing and connecting to PostgreSQL via least-privilege `studyreg_app`. Workers can never acquire human roles (`platform_admin`, coordinator, faculty, student) or invoke `ADMIN_API_TOKEN` privileges.
   - **Bootstrap `ADMIN_API_TOKEN`:** Retained strictly as a dormant fail-closed **bootstrap / break-glass mechanism** (`require_admin`, `actor_type="break_glass_token"`), excluded from `POST /api/v1/admin/documents/upload` and all ordinary user/admin REST routes after Phase 1D-D cutover. Never converted into a `HumanPrincipal` or `Platform Administrator`.

---

## 2. User Roles & Program-Level Access Matrix

Authorization resolves from `users` (`global_role`, nullable — `'platform_admin'` only) + `user_program_memberships` (`role`: `'student' | 'faculty' | 'program_coordinator'`, `status`: `'active' | 'suspended' | 'revoked'`, `expires_at` per `(user_id, study_program_id)`), supporting users enrolled or employed in **multiple programs simultaneously** while keeping `platform_admin` strictly global:

| Capability / Action | Public Guest *(Optional Config)* | `Student` | `Faculty / Lecturer` | `Program Coordinator` *(Assigned Programs)* | `Platform Administrator` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **List / Select Authorized Programs** | Only if `AUTH_ALLOW_ANONYMOUS_PUBLIC=True` (`public` only) | Assigned + `public` programs | Assigned + `public` programs | Assigned + `public` programs | All programs |
| **Query RAG (`POST /api/v1/query`) & View Citations/Previews** | Denied by default (`401`); `public` only if `AUTH_ALLOW_ANONYMOUS_PUBLIC=True` | `public` + `program_members` docs for enrolled program(s) | `public` + `program_members` + `staff_only` docs for affiliated program(s) | Up to `staff_only` for **assigned programs only** *(`admin_only` stays Platform Admin-only; draft-read rules deferred)* | All visibilities across all programs |
| **Submit Answer Feedback** | Only if anonymous public Q&A explicitly enabled | Yes (for authorized queries) | Yes | Yes | Yes |
| **View Ingestion Jobs / OCR Warnings** | No (`401`/`403`) | No (`403`) | Read-only status for affiliated programs | Full diagnostics for **assigned programs** | Full system diagnostics |
| **Upload / Re-Ingest / Activate Versions (`program_specific` & `shared`)** | No | No | No | **Assigned programs only** (`institution_wide` forbidden unless Platform Admin) | All programs & `institution_wide` |
| **Create/Archive `StudyProgram`, Assign Coordinators, Reconcile Storage** | No | No | No | No (`403`) | **Yes** |

**Cross-Program Enforcement Guarantees:**
1. **`Program Coordinator` Isolation & Conservative Draft Handling:** Coordinating `MPMD` grants **zero** authority over `MBS` or `institution_wide` regulations. Modifying a `shared` regulation requires coordinator membership on **all** linked programs (or `Platform Administrator` approval). `admin_only` content remains strictly `Platform Administrator`-only; explicit coordinator draft-read access is deferred until a dedicated regulation draft lifecycle marker and authorization rule are introduced.
2. **Every Endpoint Enforces AuthZ:** `POST /api/v1/query`, `GET /api/v1/citations/{chunk_id}`, `GET /api/v1/documents/{id}/pages/{page}/preview`, and all `/admin/*` endpoints independently re-check `AuthorizationPolicy` before reading PostgreSQL rows, Redis cache hits, or PNG previews.

---

## 3. Preventing Cross-Program Leakage & Cache Poisoning

- **SQL Pre-Filtering (`RetrieverProvider`):** Retrieval joins `chunks → source_documents → regulation_versions → regulations` and enforces `program_regulation_applicability` (`program_specific` + linked `shared`, constrained to the same `institution_id`) or `institution_wide` (`r.institution_id == program.institution_id`) **plus** `r.visibility IN caller_permitted_visibilities`. Unrelated programs or other institutions never enter vector or FTS candidate sets.
- **Scoped RedisVL Cache Keys (`SemanticCacheProvider`):** Every lookup/store binds exact pre-filters for `(program_id, effective_scope_hash, permission_scope_hash, language, corpus_fingerprint, embedding_model, llm_model, prompt_version)` where `corpus_fingerprint` combines `sha256(f"program:{study_program.corpus_fingerprint}|institution:{institution.corpus_fingerprint}")`.
  - A `Student` and `Faculty` querying different visibility scopes receive distinct `permission_scope_hash` partitions.
  - A cache hit returns citation IDs whose document/program visibility is re-verified against the caller's principal before returning.
  - Personalized/PII queries, multi-turn history requests, `admin_only`/draft documents, and failed citation verifications are **never cached** (`is_cacheable = False`).
- **Instant Version Invalidation (No Cross-System 2PC):** Document commits (Transaction C), version activations, and applicability updates update affected `study_programs.corpus_fingerprint` (`program_specific`/`shared`) or `institutions.corpus_fingerprint` (`institution_wide`) **inside the same ACID PostgreSQL transaction**. Because every cache lookup includes the effective committed fingerprint, old cache entries immediately become unreachable (`O(1)`); active Redis deletion executes asynchronously as best-effort cleanup, and Redis outage falls back cleanly to PostgreSQL RAG.

---

## 4. Security Audit Logging (`security_audit_logs`)

Persist append-only audit records (`id`, `occurred_at`, `actor_type`, `actor_user_id` FK `RESTRICT`, `actor_identifier`, `action`, `resource_type`, `resource_id`, `institution_id` FK `RESTRICT`, `study_program_id` FK `RESTRICT`, `outcome` `'succeeded' | 'denied' | 'failed'`, `request_id`, `metadata` JSONB) enforced by **both** application design (`SecurityAuditLogRepository` + `SecurityAuditService` expose insert/query only, never update/delete) **and PostgreSQL privileges** (`studyreg_app` granted `SELECT, INSERT` only with `UPDATE, DELETE, TRUNCATE` revoked from `studyreg_app` and `PUBLIC`; `studyreg_migrator` retains table ownership) plus DB `CHECK` constraint requiring `human_user` => `actor_user_id IS NOT NULL AND actor_identifier IS NULL` and non-human => `actor_user_id IS NULL AND actor_identifier IS NOT NULL`:
- Authentication rejections (sampled/rate-limited against log flooding) and break-glass token invocations.
- `UserProgramMembership` role/status grants, suspensions, revocations, and expiries (`membership.granted`, `membership.role_changed`, `membership.expiry_changed`, `membership.suspended`, `membership.revoked`, `membership.reactivated` committed atomically in the same transaction as the membership mutation).
- `Institution` and `StudyProgram` creation (`program.created`) and `ProgramRegulationApplicability` links.
- PDF upload (`document.uploaded`, committed atomically inside Transaction A on success, plus sanitized `denied`/`failed` outcomes), version creation/activation, Flow B re-ingestion, document archive/deletion attempts, and reconciliation runs.
- Strictly filter/sanitize `metadata` via an explicit operational key allowlist and `scrub_pii()`; never store bearer tokens, credentials, raw secrets, IdP claims, or personal PII inside `actor_identifier` or `metadata`.

---

## 5. Preserved Core Database, Upload, PII & Resilience Safeguards

- **PostgreSQL Role Separation & Pool Safety:** Runtime `studyreg_app` (`USAGE`, DML only, zero DDL) vs. `studyreg_migrator` (schema owner) vs. prohibited `postgres`. Keep `DB_POOL_SIZE + DB_MAX_OVERFLOW <= 10` per process; use PgBouncer transaction pooling (`prepare_threshold=None`) when scaling multi-replica deployments.
- **Untrusted PDF Storage Boundary:** Chunked upload streaming, configurable size cap (`413`), `%PDF-` magic byte verification (`415` at both staging finalization and permanent promotion), server-generated UUID `storage_key`s (`validate_storage_key()` + `ck_source_documents_storage_key_safe`), `DOCUMENT_STORAGE_DIR` / `DATA_DIR` traversal checks, disabled PDF JS execution, and S3 IAM least-privilege prefix isolation (`If-None-Match: *`) in Stage 2.
- **PII Protection & Outbound LLM Boundary:** `scrub_pii()` (`[REDACTED_EMAIL]`, `[REDACTED_PHONE]`, strict MOD-97 `[REDACTED_IBAN]`, `[REDACTED_STUDENT_ID]`), `PIISafeLoggingFilter` across `studyreg` and `studyreg.api` descendant/ancestor handlers, `_scrub_provider_message()`, and `prepare_outbound_llm_request()` before `eu_api` network calls (leaving `<regulation_context>` un-scrubbed). Consolidate duplicated header-redaction patterns under `studyreg.security` in Phase 1D/1E.
- **CORS & Rate Limiting:** Explicit React origin allowlist (never wildcard `*` on auth routes); per-IP/per-user sliding-window rate limits (in-process in Stage 1, Redis-backed in Stage 2) returning `429` with `Retry-After`.
- **Reconciliation & Crash Safety:** Idempotent `ReconciliationService` (`--dry-run`) with single-host sentinel `.lock` safety in Stage 1 and PostgreSQL lease-fenced `generations/{job_id}/` cleanup in Stage 2 S3 mode; never deletes historical PDFs or `ON DELETE RESTRICT` audit history.
