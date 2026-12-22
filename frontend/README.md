# StudyReg AI — Frontend

React 19 + TypeScript + Vite 6 + Tailwind CSS v4 student-facing web application for StudyReg AI.

## Prerequisites

- Node.js 20+ (verified on `v24.18.1`) and npm (`11.3.0`)
- Running StudyReg AI FastAPI backend + PostgreSQL (default `http://127.0.0.1:8000`)

## Installation

```bash
cd frontend
npm install
```

## Environment Configuration

Copy `.env.example` to `.env` if you need to override defaults:

- `VITE_API_BASE_URL` — Leave empty in local development or same-origin reverse-proxy deployments (Vite proxies `/api` and `/health` to `http://127.0.0.1:8000`). Set to an explicit backend origin (e.g., `https://api.example.edu`) when hosting frontend and API on separate origins (requires backend CORS configuration for that origin).
- `VITE_APP_ENV` — Optional environment label (`development`, `test`, `production`).

## Development & Operation

```bash
npm run dev
```

Vite serves the app on `http://localhost:5173` and proxies `/api` and `/health` (`GET /health/live`, `GET /health/ready`) to `http://127.0.0.1:8000`.

### Authentication & Access Model

- Users authenticate with an OIDC or development Bearer JWT via `/sign-in`, verified against `GET /api/v1/me`.
- The Bearer token is held in `sessionStorage` (`studyreg.auth.bearer_token`) and cleared automatically on sign-out or `401 Unauthorized` responses.
- Student accounts have read-only access to authorized programs, regulations, document processing status, and cited Q&A; PDF upload (`POST /api/v1/admin/documents/upload`) remains restricted to coordinators and platform administrators.

## Testing, Type-Checking, and Linting

```bash
npm test          # Run Vitest + React Testing Library suite
npm run typecheck # Run TypeScript strict type-checking (tsc --noEmit)
npm run lint      # Run ESLint across src/ and config files
```

## Production Build & Deployment

```bash
npm run build     # Runs tsc -b && vite build -> dist/
npm run preview   # Preview the production bundle locally
```

For production deployment:
1. Build the static bundle (`npm run build`) and serve `frontend/dist/` behind a reverse proxy (e.g., Nginx, Caddy, or Traefik) that routes `/api/*` and `/health/*` to the FastAPI backend on the same origin.
2. Ensure HTTPS/TLS termination is enabled in front of both the static frontend and the FastAPI API so Bearer tokens are never transmitted in cleartext.
3. Verify backend readiness via `GET /health/ready` before routing traffic.
