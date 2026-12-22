# Phase 1H Inspection and Implementation Report — Student-Facing MVP

## Status

Phase 1H implements the student-facing MVP on top of the approved Phase 1G React + TypeScript + Vite + Tailwind CSS foundation under `frontend/`, integrated with the existing Phase 1E/1F FastAPI backend endpoints. No backend files, Python dependencies, `.venv`, or database migrations were modified.

## Architecture & Implemented Workflows

- **Formatting & Domain Display Helpers (`frontend/src/utils/formatters.ts`):**
  - Date/time formatting (`formatDate`, `formatDateTime`), processing/job status badge tone mapping (`getProcessingStatusTone`, `getJobStatusTone`), applicability scope and document type labels, and structured abstention display metadata (`getAbstentionInfo`) covering `insufficient_evidence`, `conflicting_evidence`, `retrieval_failed`, `generation_unavailable`, `malformed_provider_output`, and `ungrounded_generation`.
- **Student Dashboard (`frontend/src/pages/DashboardPage.tsx`, route `/`):**
  - Displays the authenticated user's profile and active program membership grants from `GET /api/v1/me`.
  - Lists accessible study programs from `GET /api/v1/programs` with interactive program selection, loading, empty, and error states.
  - Automatically loads and displays currently retrievable regulations for the selected program via `GET /api/v1/programs/{program_id}/regulations`, with direct navigation links to the Regulation Explorer (`/programs`) and Q&A Workspace (`/qa`).
- **Regulation Explorer & Document Status (`frontend/src/pages/ProgramsPage.tsx`, route `/programs`):**
  - Supports deep-linking via URL query parameters (`programId`, `regulationId`, `documentId`, `versionId`, `pageStart`, `pageEnd`).
  - Provides program selection, client-side regulation filtering by title/code/description, and full regulation metadata inspection (`title`, `regulation_code`, `description`, `applicability_scope`, `created_at`, `updated_at`, program default language, and cited version/page range when navigated from Q&A).
  - Implements authorized document processing status lookup via `GET /api/v1/programs/{program_id}/documents/{document_id}/status`, displaying `processing_status`, `language`, `document_type`, `page_count`, `regulation_version_id`, and `latest_job` details with safe error handling (`403`, `404`, network errors).
  - **Upload Permission Boundary:** Explicitly communicates that official PDF upload (`POST /api/v1/admin/documents/upload`) is restricted to program coordinators and platform administrators; ordinary students have read-only access and no administrative upload UI is exposed.
- **Bilingual Cited Q&A Workspace (`frontend/src/pages/QAWorkspacePage.tsx`, route `/qa`):**
  - Supports German (`Deutsch`) and English questions with bilingual sample prompts, validation (`3–2000` non-whitespace characters), and optional `effective_on` and `regulation_version_id` filters.
  - Calls `POST /api/v1/programs/{program_id}/qa` and cross-references returned `regulation_id` values with the program's regulation catalog to display human-readable regulation titles and codes alongside provenance metadata (`rrf_score`, `rerank_score`, `page_start`–`page_end`, `language`, `source_document_id`, `regulation_version_id`).
  - Renders clickable citations linking directly to `/programs?programId=...&regulationId=...&documentId=...&versionId=...&pageStart=...&pageEnd=...`, where the Regulation Explorer automatically loads the regulation metadata and document processing status.
  - Handles grounded answers, all backend safe abstention reasons (including `conflicting_evidence`, `insufficient_evidence`, and `generation_unavailable`), reranker fallback notices (`retrieval_fallback_reason`), and API error states (`ApiError`).

## Changed & Added Files

- **Added under `frontend/src/`:**
  - `utils/formatters.ts`
  - `pages/DashboardPage.tsx`
  - `pages/ProgramsPage.tsx`
  - `pages/QAWorkspacePage.tsx`
  - `pages/DashboardPage.test.tsx`
  - `pages/ProgramsPage.test.tsx`
  - `pages/QAWorkspacePage.test.tsx`
- **Modified under `frontend/src/`:**
  - `App.tsx` (wired `DashboardPage`, `ProgramsPage`, and `QAWorkspacePage` to `/`, `/programs`, and `/qa`)
  - `components/layout/AppShell.tsx` (updated primary nav label from `Overview` to `Dashboard`)
  - `auth/AuthAndRouting.test.tsx` (updated assertions for `Student Dashboard` and `Regulation Q&A Workspace` headings)
- **Backend files changed:** None (`0` files modified; `.venv`, database schema, and authorization policies untouched).

## Validation Results

- **Frontend unit & integration tests (`npm test`):** `6` test files passed, `15 passed`:
  - `src/api/client.test.ts` (`4` passed)
  - `src/components/ui/Components.test.tsx` (`4` passed)
  - `src/pages/DashboardPage.test.tsx` (`2` passed)
  - `src/auth/AuthAndRouting.test.tsx` (`2` passed)
  - `src/pages/ProgramsPage.test.tsx` (`1` passed)
  - `src/pages/QAWorkspacePage.test.tsx` (`2` passed)
- **TypeScript type-check (`npm run typecheck`):** Passed (`tsc --noEmit`, exit code `0`).
- **ESLint (`npm run lint`):** Passed (`0` errors, `1` pre-existing Phase 1G `react-refresh/only-export-components` warning on `src/auth/AuthContext.tsx`).
- **Production build (`npm run build`):** Passed (`tsc -b && vite build`, `57` modules transformed, `dist/index.html`, `dist/assets/index-mruVUeNa.css`, `dist/assets/index-DOH_Bv6U.js`, `✓ built in 1.72s`).
- **Backend regression tests:** Not re-run because zero backend files were modified.

## Limitations & Notes

- **Visual Evidence:** Headless browser screenshots were not captured in this terminal-only run; all user workflows are verified via Vitest + React Testing Library integration tests (`15/15` passing) and production `vite build`.
- **Upload Restriction:** Student document upload is intentionally not exposed because `POST /api/v1/admin/documents/upload` requires coordinator/admin authorization.
- **Next Steps:** Awaiting review and approval of Phase 1H before any Phase 1I or deployment work.
