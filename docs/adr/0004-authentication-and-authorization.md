# ADR-0004: Authentication, Role-Based Authorization, and Program Access Control

- **Status:** Accepted (Phase 1C Revision)
- **Date:** 2026-12-16
- **Related Deliverables:** [SECURITY_DESIGN.md](../SECURITY_DESIGN.md), [API_DESIGN.md](../API_DESIGN.md), [REQUIREMENTS.md](../REQUIREMENTS.md)

---

## 1. Context

Phase 1B implemented `require_admin()` (`ADMIN_API_TOKEN` bearer secret) solely to fail closed on `POST /api/v1/admin/documents/upload`, while planning anonymous unauthenticated read access for student queries. Evolution into a multi-program institutional platform with `Student`, `Faculty / Lecturer`, `Program Coordinator`, and `Platform Administrator` roles, program-scoped permissions, draft/restricted documents, and coordinator-managed uploads requires proper user authentication and fine-grained authorization.

Crucially:
- A single shared `ADMIN_API_TOKEN` cannot distinguish individual actors, audit who uploaded or modified a program, or enforce per-program permissions (`Program Coordinator` for MPMD must not alter MBS).
- Institutional OIDC/OAuth2 SSO availability varies (some pilots cannot immediately integrate HTW SSO), so identity verification must sit behind a configurable `IdentityProvider` port.

---

## 2. Decision

Separate **Authentication (`IdentityProvider`)**, **Authorization (`AuthorizationPolicy` / RBAC + Program Membership)**, and **Service-to-Service Auth**:

1. **Configurable `IdentityProvider` Port & Login-Required Pilot Default:**
   - Production authentication validates signed OIDC/OAuth2 JWT access tokens via configurable `OIDC_ISSUER_URL`, `OIDC_AUDIENCE`, and remote/cached JWKS keys (`IdentityProvider` protocol returning a verified `AuthenticatedPrincipal`: `external_subject`, `issuer`, `token_roles`, `token_expires_at`).
   - Supports configurable local/dev OIDC-compatible mock token verification (`DEV_AUTH_MODE`, forbidden when `APP_ENV="production"`) and does **not** hardcode HTW SSO or any single IdP vendor.
   - **Initial Pilot Authentication Policy:** Login-required (`AUTH_ALLOW_ANONYMOUS_PUBLIC=False`) is the default. Anonymous unauthenticated queries must be **explicitly enabled** by institutional configuration; `Regulation.visibility == 'public'` alone **never** grants anonymous query permission.
   - Tokens are strictly validated (`exp`, `nbf`, `iss`, `aud`, signature); clock skew is bounded (e.g., `<= 60s`).
2. **Database User & Program Membership Model (Authoritative Authorization Source):**
   - `users`: `id` (UUID PK), `issuer` (`VARCHAR(512)`), `external_subject` (`VARCHAR(512)`), unique `(issuer, external_subject)`, `global_role` (`VARCHAR(32)`, nullable; `CHECK (global_role IS NULL OR global_role = 'platform_admin')`), `is_active` (`BOOLEAN`, default `TRUE`), `created_at`, `updated_at`. No email or display name stored in this phase.
   - `user_program_memberships`: current active/suspended/revoked membership state per `(user_id, study_program_id)` (`id`, `user_id` FK `RESTRICT`, `study_program_id` FK `RESTRICT`, `role` `('student', 'faculty', 'program_coordinator')`, `status` `('active', 'suspended', 'revoked')`, `granted_by_user_id` nullable FK `SET NULL`, `granted_at`, `expires_at` with `expires_at IS NULL OR expires_at > granted_at`, timestamps). Allows users to hold distinct roles across multiple programs while keeping `platform_admin` strictly global. Membership change history lives in `security_audit_logs`.
3. **Strict Separation of Human Identity, Worker Service Identity, DB Roles, and `ADMIN_API_TOKEN`:**
   - **PostgreSQL Database Roles (`studyreg_app`, `studyreg_migrator`):** Connection-layer SQL transport roles only—**never** used as an application worker or user authentication identity.
   - **Worker Service Identity (`actor_type="worker_service"`):** Ingestion workers and reconcilers carry a dedicated service identity (`worker_service_id`, e.g., OIDC client-credentials `sub` / scoped machine credential with minimal service permissions when calling internal service endpoints, plus per-process `worker_id` for DB lease fencing), completely distinct from human users and DB roles. Workers have zero human admin privileges and must never use shared human `ADMIN_API_TOKEN` or impersonate users.
   - **Bootstrap `ADMIN_API_TOKEN`:** Narrowed strictly to emergency break-glass/bootstrap setup (auditable, optionally disabled in production via setting), never used for general human user authentication or multi-program administration.
4. **Role & Program-Level Enforcement Across Every Boundary:**
   - **Q&A (`POST /api/v1/query`), Citations (`GET /api/v1/citations/{chunk_id}`), Previews (`GET /api/v1/documents/{document_id}/pages/{page}/preview`), and Cache Lookups (`SemanticCacheProvider`):** All enforce `(user_program_memberships, permitted_visibilities)` consistently. Cache keys embed `permission_scope_hash` + `program_id` so a hit can never cross program or visibility boundaries.
   - **Coordinator Write Endpoints (`upload`, `reingest`, `versions`, `program_regulation_applicability`):** Verify `platform_admin` OR active `program_coordinator` membership for **every** affected `study_program_id` (and restrict `institution_wide` regulations solely to `platform_admin` so a single-program coordinator cannot alter university-wide policies).
5. **Security Audit Trail (`security_audit_logs`):** Append-only audit records (`id`, `occurred_at`, `actor_type`, `actor_user_id`, `actor_identifier`, `action`, `resource_type`, `resource_id`, `institution_id`, `study_program_id`, `outcome`, `request_id`, `metadata` JSONB) enforcing mutually exclusive human (`actor_user_id NOT NULL, actor_identifier NULL`) vs. non-human (`actor_user_id NULL, actor_identifier NOT NULL`) attribution via DB `CHECK` constraint and `ON DELETE RESTRICT` for `actor_user_id`.

---

## 3. Why Needed, Trade-offs & Timing

- **Why needed:** Prevents privilege escalation and cross-program data leakage while enabling delegation of document curation to departmental `Program Coordinator`s and preserving GDPR auditability.
- **Trade-offs:**
  - *Pros:* Works seamlessly with external institutional OIDC (Keycloak, Entra ID, Shibboleth-OIDC bridge) or local dev tokens; zero IdP vendor lock-in; strict separation of authn and authz.
  - *Cons:* Adds `users`, `user_program_memberships`, and `security_audit_logs` schema tables plus JWKS caching/auth middleware complexity.
- **Timing:**
  - *Immediate (Phase 1C):* Finalize RBAC matrix, login-required default, worker vs. DB role separation, token validation rules, and schema specification.
  - *Staged Rollout:* Implement in **Phase 1D-A** (schema), **1D-C** (`IdentityProvider` + `AuthorizationPolicy` + worker service identity), and **1D-D** (audit logging + protected APIs); keep strict fail-closed `ADMIN_API_TOKEN` on `/api/v1/admin/documents/upload` until 1D-D cutover completes.
