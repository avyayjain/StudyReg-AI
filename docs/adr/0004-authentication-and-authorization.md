# ADR-0004: Authentication, Role-Based Authorization, and Program Access Control

- **Status:** Accepted (Phase 1D-D Cutover Complete)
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
   - Production authentication validates signed OIDC/OAuth2 JWT access tokens via configurable `OIDC_ISSUER_URL`, `OIDC_AUDIENCE`, and cached remote JWKS keys (`OIDCJWKSIdentityProvider` enforcing explicit asymmetric algorithms RS*/ES*/PS*, key rotation on `kid`, no `jku`/`x5u` trust, returning a verified `VerifiedExternalIdentity`).
   - Canonical provider selector is `AUTH_PROVIDER` (`"oidc" | "dev"`): local development supports signed `DevTokenIdentityProvider` (`AUTH_PROVIDER="dev"`, `DEV_AUTH_SECRET`), strictly forbidden when `APP_ENV="production"` and never accepted for worker authentication. HTW SSO or single-IdP lock-in is prohibited.
   - **Initial Pilot Authentication Policy:** Login-required (`AUTH_ALLOW_ANONYMOUS_PUBLIC=False`) is the default. Anonymous unauthenticated requests remain denied (`401`) unless explicitly enabled (`AUTH_ALLOW_ANONYMOUS_PUBLIC=True`); `Regulation.visibility == 'public'` alone **never** grants anonymous access, and invalid credentials never silently downgrade to anonymous.
   - Tokens are strictly validated (`exp`, `nbf`, `iss`, `aud`, `sub`, signature); clock skew (`OIDC_CLOCK_SKEW_SECONDS`) is bounded to `<= 60s`.
2. **Database User & Program Membership Model (Authoritative Authorization Source):**
   - `users`: `id` (UUID PK), `issuer` (`VARCHAR(512)`), `external_subject` (`VARCHAR(512)`), unique `(issuer, external_subject)`, `global_role` (`VARCHAR(32)`, nullable; `CHECK (global_role IS NULL OR global_role = 'platform_admin')`), `is_active` (`BOOLEAN`, default `TRUE`), `created_at`, `updated_at`. No email or display name stored. External IdP role claims never grant application roles; first-time logins provision atomically with `global_role=None`, and initial `platform_admin` assignment requires a trusted operator bootstrap action.
   - `user_program_memberships`: current active/suspended/revoked membership state per `(user_id, study_program_id)` (Phase 1D-C reads active unexpired rows; grant/suspend/revoke API mutations execute in Phase 1D-D; change history lives in `security_audit_logs`).
3. **Strict Separation of Human Identity, Worker Service Identity, DB Roles, and `ADMIN_API_TOKEN`:**
   - **PostgreSQL Database Roles (`studyreg_app`, `studyreg_migrator`):** Connection-layer SQL transport roles only—**never** used as an application worker or user authentication identity.
   - **Worker Service Identity (`WorkerServicePrincipal`, `actor_type="worker_service"`):** Authenticated via `OIDCWorkerIdentityProvider` against dedicated `WORKER_OIDC_AUDIENCE`, `WORKER_ALLOWED_CLIENT_IDS` (`client_id`/`azp`), and narrow `WORKER_ALLOWED_SCOPES` (abstracted behind `WorkerIdentityProvider` so mTLS can be added later), completely distinct from human users, `ADMIN_API_TOKEN`, DB roles, and lease-fencing `worker_id`. Rejects dev and human tokens cleanly.
   - **Bootstrap `ADMIN_API_TOKEN`:** Narrowed strictly to dormant emergency break-glass/bootstrap setup (`require_admin`), excluded from `/api/v1/admin/documents/upload` and all ordinary endpoints after Phase 1D-D cutover and never mapped to a `HumanPrincipal`.
4. **Role & Program-Level Enforcement (`AuthorizationPolicy`):**
   - Evaluates active `HumanPrincipal`, `WorkerServicePrincipal`, and explicit `AnonymousPrincipal` across `platform_admin`, `program_coordinator`, `faculty`, and `student` roles cleanly without DB queries inside policy checks.
   - **Conservative `admin_only` & Deferred Draft Rule:** `admin_only` visibility is restricted exclusively to `Platform Administrator` (never coordinators). Explicit coordinator draft-read permissions are deferred until a dedicated draft lifecycle marker exists.
   - **Coordinator Write Boundaries:** Coordinator write permissions are scoped strictly to assigned `study_program_id`s; `shared` writes require coordinator membership on **all** affected programs; `institution_wide` administration remains strictly `Platform Administrator`-only.
5. **Security Audit Trail (`security_audit_logs`) — Implemented (Phase 1D-D):** Implemented via append-only `SecurityAuditLogRepository` and `SecurityAuditService`, database-enforced runtime role privileges (`SELECT, INSERT` only for `studyreg_app`, with `UPDATE, DELETE, TRUNCATE` revoked from `studyreg_app` and `PUBLIC`), atomic single-transaction membership admin endpoints, protected `/api/v1/me`, `/api/v1/programs*`, `/api/v1/admin/*` routes, and `/api/v1/admin/documents/upload` OIDC/RBAC cutover.

---

## 3. Why Needed, Trade-offs & Timing

- **Why needed:** Prevents privilege escalation and cross-program data leakage while enabling delegation of document curation to departmental `Program Coordinator`s and preserving GDPR auditability.
- **Trade-offs:**
  - *Pros:* Works seamlessly with external institutional OIDC (Keycloak, Entra ID, Shibboleth-OIDC bridge) or local dev tokens; zero IdP vendor lock-in; strict separation of authn and authz.
  - *Cons:* Adds `users`, `user_program_memberships`, and `security_audit_logs` schema tables plus JWKS caching/auth middleware complexity.
- **Timing:**
  - *Immediate (Phase 1C):* Finalize RBAC matrix, login-required default, worker vs. DB role separation, token validation rules, and schema specification.
  - *Staged Rollout:* **Phase 1D-A** (schema, done), **Phase 1D-B** (program & applicability services, done), **Phase 1D-C** (`AUTH_PROVIDER`, `OIDCJWKSIdentityProvider`, `DevTokenIdentityProvider`, `OIDCWorkerIdentityProvider`, `UserRepository`/`UserProgramMembershipRepository`, `IdentityResolutionService`, `AuthorizationPolicy`, reusable FastAPI auth dependencies — done), and **Phase 1D-D** (`SecurityAuditLogRepository`/`SecurityAuditService`, DB-enforced append-only audit privileges, `MembershipAdministrationService`, protected `/api/v1/me`, `/api/v1/programs*`, `/api/v1/admin/*` endpoints, and `/api/v1/admin/documents/upload` RBAC cutover — done).
