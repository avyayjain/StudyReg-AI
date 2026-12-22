# Phase 1G Inspection and Implementation Report — React Frontend Foundation

## Status

Phase 1G establishes the React + TypeScript + Vite + Tailwind CSS frontend foundation under `frontend/`, aligned with the approved Phase 1E/1F backend API contracts. No backend files, Python dependencies, `.venv`, or database migrations were modified.

## Architecture

- **Environment & Proxy (`frontend/src/config/env.ts`, `frontend/vite.config.ts`, `frontend/.env.example`):**
  - `getAppEnv()` / `normalizeBaseUrl()` resolve `VITE_API_BASE_URL` (empty by default in local dev so Vite proxies `/api` and `/health` to `http://127.0.0.1:8000`, avoiding unnecessary backend CORS changes).
- **Typed API Client (`frontend/src/types/api.ts`, `frontend/src/api/client.ts`):**
  - Exact TypeScript models matching `MeResponse`, `ProgramListResponse`, `RegulationCatalogResponse`, `DocumentProcessingStatusResponse`, and `QARequest`/`QAResponse`.
  - `StudyRegApiClient` injects `Authorization: Bearer <token>`, parses JSON error payloads into `ApiError(message, status, errorCode)`, triggers `onUnauthorized` on `401`, and normalizes network errors.
- **Authentication & Protected Routing (`frontend/src/auth/AuthContext.tsx`, `frontend/src/auth/ProtectedRoute.tsx`):**
  - Uses the existing backend Bearer JWT model (`GET /api/v1/me` verification, `sessionStorage` token persistence, `signInWithToken`, `signOut`, `refreshUser`).
  - `ProtectedRoute` redirects unauthenticated users to `/sign-in` while preserving intended destination and displays an accessible loading state during session verification.
- **Academic SaaS Shell & Reusable UI System (`frontend/src/components/`):**
  - `AppShell` provides skip-to-content link, sticky top header, responsive sidebar/mobile drawer navigation, active-membership indicator, and sign-out action.
  - Reusable Tailwind UI primitives: `Button`, `Card`, `Badge`, `Alert` (`role="alert"` / `role="status"`), and `Spinner`.
- **Pages & Routes (`frontend/src/pages/`, `frontend/src/App.tsx`):**
  - `/sign-in` (`SignInPage`), `/` (`FoundationOverviewPage`), `/programs` and `/qa` (`WorkspacePlaceholderPage` scoped for Phase 1H), and `*` (`NotFoundPage`).

## Changed & Added Files

- **Added under `frontend/`:**
  - `package.json`, `package-lock.json`, `tsconfig.json`, `tsconfig.app.json`, `tsconfig.node.json`, `vite.config.ts`, `eslint.config.js`, `index.html`, `.env.example`, `README.md`
  - `src/index.css`, `src/main.tsx`, `src/App.tsx`, `src/config/env.ts`, `src/types/api.ts`, `src/api/client.ts`
  - `src/auth/AuthContext.tsx`, `src/auth/ProtectedRoute.tsx`
  - `src/components/layout/AppShell.tsx`, `src/components/ui/{Alert,Badge,Button,Card,Spinner}.tsx`
  - `src/pages/{SignInPage,FoundationOverviewPage,WorkspacePlaceholderPage,NotFoundPage}.tsx`
  - `src/test/setup.ts`, `src/api/client.test.ts`, `src/auth/AuthAndRouting.test.tsx`, `src/components/ui/Components.test.tsx`
- **Backend files changed:** None (`0` files modified; existing security controls and `.venv` untouched).

## Dependencies Added (`frontend/package.json`)

- **Runtime:** `react` (`^19.0.0`), `react-dom` (`^19.0.0`), `react-router-dom` (`^7.1.5`)
- **Dev:** `typescript`, `vite`, `@vitejs/plugin-react`, `tailwindcss`, `@tailwindcss/vite`, `vitest`, `@testing-library/react`, `@testing-library/jest-dom`, `@testing-library/user-event`, `jsdom`, `@types/react`, `@types/react-dom`, `eslint`, `@eslint/js`, `typescript-eslint`, `eslint-plugin-react-hooks`, `eslint-plugin-react-refresh`, `globals` (`^15.15.0`)

## Validation Results

- **npm install:** `added 355 packages, and audited 362 packages in 20s` (exit code `0`)
- **Frontend unit tests (`npm test`):** `3` test files passed, `10 passed` (`client.test.ts` `4`, `Components.test.tsx` `4`, `AuthAndRouting.test.tsx` `2`)
- **TypeScript type-check (`npm run typecheck`):** Passed (`tsc --noEmit`, exit code `0`)
- **ESLint (`npm run lint`):** Passed (`0` errors, `1` `react-refresh/only-export-components` warning on `AuthContext.tsx`)
- **Production build (`npm run build`):** Passed (`tsc -b && vite build`, `✓ built in 1.32s`, `dist/index.html`, `dist/assets/*.css`, `dist/assets/*.js`)
- **Backend regression tests:** Not re-run because zero backend files were modified.

## Failures & Limitations

- **Failures:** None in final run.
- **Limitations:**
  - Full student dashboard, PDF upload workflow, and interactive Q&A chat UI are intentionally deferred to Phase 1H.
  - Cross-origin deployment without a reverse proxy requires setting `VITE_API_BASE_URL` and adding backend CORS configuration when deployed across separate origins.
