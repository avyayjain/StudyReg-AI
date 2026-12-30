# StudyReg AI — Authentication & Session Architecture

**Mode:** Hybrid Option C — **Local Email/Password + HttpOnly Revocable Cookie Sessions + CSRF**, with optional institutional **OIDC Bearer JWT** compatibility preserved.

---

## 1. Architecture Overview

- **Existing OIDC / Bearer path (preserved):** `Authorization: Bearer <JWT>` verified via `OIDCJWKSIdentityProvider` (remote JWKS) or `DevTokenIdentityProvider` (non-production HS256). Existing `users`, `user_program_memberships`, `HumanPrincipal`, and `AuthorizationPolicy` remain unchanged.
- **New Local Auth tables (Alembic `3c02b2c3d4e5`, applied to `studyreg_test` only — NOT `studyreg_ai`):**
  - `studyreg.local_credentials`: 1:1 with `users`, stores lowercased `email` (unique), `full_name`, `scrypt` `password_hash`, nullable `email_verified_at`, and `terms_accepted_at`.
  - `studyreg.auth_sessions`: stores only `SHA-256(session_token)` (`token_hash`, unique), session-bound `csrf_token`, `remember_me`, `expires_at`, and `revoked_at`.
- **Password hashing:** Python stdlib `hashlib.scrypt` (`n=16384, r=8, p=1, dklen=32`, random 16-byte salt per hash, constant-time `hmac.compare_digest()`). Zero new packages.
- **Session cookies & CSRF:**
  - `studyreg_session`: `HttpOnly`, `SameSite=Lax`, `Secure=(APP_ENV == "production")`, `Path=/` (`24h` DB expiry or `14d` with `remember_me`).
  - `studyreg_csrf`: `SameSite=Lax`, `Secure=(APP_ENV == "production")`; required in `X-CSRF-Token` header on all state-changing cookie-authenticated requests (`POST`, `PUT`, `PATCH`, `DELETE`).
  - Frontend stores **zero** tokens or credentials in `localStorage` or `sessionStorage`.

---

## 2. Endpoints

| Method & Path | Purpose | Auth / Rate Limit |
| --- | --- | --- |
| `GET /api/v1/auth/config` | Returns boolean capability flags (`local_auth_enabled`, `oidc_enabled`, `email_verification_enabled`, `password_reset_enabled`) | Public |
| `GET /api/v1/auth/programs` | Returns active `StudyProgram` options for registration picker (zero regulation/doc data) | Public |
| `POST /api/v1/auth/register` | Creates least-privilege `student` account (`global_role=None`; rejects extra fields such as `role` with `422`; `409` on duplicate email) | Public (`10/60s` per client IP) |
| `POST /api/v1/auth/login` | Verifies credentials (timing-safe dummy scrypt check on unknown email; generic `401 "Invalid email or password."`), sets HttpOnly session + CSRF cookies | Public (`10/60s` per IP+email) |
| `GET /api/v1/auth/session` | Restores authenticated user + CSRF token on browser refresh | Cookie |
| `GET /api/v1/auth/csrf` | Returns CSRF token for the active cookie session | Cookie |
| `POST /api/v1/auth/logout` | Sets `revoked_at` in `auth_sessions` and clears both cookies | Cookie (CSRF enforced if active) |

---

## 3. Roles, Provisioning & Limitations

- Self-registration **never** grants `platform_admin`, `program_coordinator`, or `faculty` roles. Optional selected programme grants `role='student'` only (cannot view `staff_only` pilot regulations).
- Staff and admin roles must be assigned via `POST /api/v1/admin/users/{user_id}/memberships` (platform admin only).
- **Not yet implemented (explicitly disclosed):**
  - **Email verification:** No SMTP service configured; `email_verified_at` remains `NULL` (`email_verification_enabled: false`).
  - **Password reset:** Deferred until SMTP/token delivery is configured (`password_reset_enabled: false`; no fake *Forgot password* link shown).
  - **OIDC browser redirect callback (PKCE):** `OIDC` Bearer JWT verification is preserved; institutional SSO notice appears on `/sign-in` only when `OIDC_ISSUER_URL` and `OIDC_AUDIENCE` are configured.
  - **Rate limiter:** Single-process in-memory (`InMemoryRateLimiter`); enforce upstream reverse-proxy limits in multi-worker production.

---

## 4. Environment & Running Locally

- **Backend (against `studyreg_test` — do NOT modify `.env`):**
  ```powershell
  $env:DATABASE_DB = "studyreg_test"
  .venv\Scripts\uvicorn.exe studyreg.api.main:app --host 127.0.0.1 --port 8000 --reload
  ```
- **Frontend (Vite proxies `/api` and `/health` same-origin to `127.0.0.1:8000`):**
  ```powershell
  Push-Location frontend
  npm run dev
  ```
- **Production requirements:** Set `APP_ENV=production` (enables `Secure` cookies & HSTS on HTTPS), run behind TLS reverse proxy with `--proxy-headers --forwarded-allow-ips=<PROXY_IP>`, apply migration `3c02b2c3d4e5` only after explicit approval & backup.
