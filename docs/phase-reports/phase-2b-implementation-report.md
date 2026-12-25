# StudyReg AI — Phase 2B Implementation Report

**Milestone:** Phase 2B — Bounded Multi-Regulation Reasoning, Cross-Reference Intelligence & Visual Citations
**Repository Root:** `C:\Users\avyay\Documents\code folder\StudyReg AI`
**Branch:** `main`
**Date:** 2026-12-22

---

## 1. Architecture & Data Model

- **Cross-Reference Intelligence (`src/studyreg/crossref/`):**
  - `CrossReferenceExtractor` (`extractor.py`): Deterministic German & English legal reference extraction (`§ X Abs. Y`, `Artikel`/`Article`, `Anlage`/`Appendix`, `Section X.Y of the examination regulations`, `Teil`/`Kapitel`/`Chapter`/`Part`) with `normalize_legal_identifier()` and conservative `classify_relationship_type()` (`REFERENCES`, `AMENDS`, `SUPERSEDES`, `REPEALS`, `TRANSITIONAL_RULE_FOR`, `IMPLEMENTS`, `SUPPLEMENTS`). Never infers `SUPERSEDES` or `REPEALS` from mere mention. Supports an optional `CrossReferenceDisambiguator` protocol without requiring an LLM.
  - `CrossReferenceResolver` (`resolver.py`): Resolves candidate targets against `Regulation`, `RegulationVersion`, and `Section` strictly within the same `institution_id`, separating `resolved`, `unresolved`, and `ambiguous` states and preserving `candidate_target_ids`.
- **Persistence & Migration:**
  - Added `RegulationCrossReference` (`src/studyreg/models/regulation_cross_reference.py`), `CrossReferenceRepository` (`src/studyreg/repositories/cross_reference.py`), and `CrossReferenceService` (`src/studyreg/services/cross_reference.py`).
  - Added minimal Alembic migration `alembic/versions/2b01a1b2c3d4_add_regulation_cross_references.py` (`down_revision = "1055a820011e"`) with safe `downgrade()`, unique deduplication constraint `uq_cross_ref_dedup`, and `CHECK` constraints. **Status reconciliation (Phase 2C read-only DB inspection):** `alembic current` confirms the local live PostgreSQL database is at revision `2b01a1b2c3d4 (head)` (`studyreg.regulation_cross_references` is present).
- **Visual Citation Persistence:**
  - `reconstruct_document()` (`src/studyreg/ingestion/reconstruction.py`) preserves `PDF_POINTS_TOP_LEFT` `bounding_box` coordinates on `ReconstructedParagraph` and `ReconstructedTable`.
  - `chunk_reconstructed_document()` (`src/studyreg/ingestion/chunking.py`) persists ordered `visual_regions` in `ChunkRecord.chunk_metadata`.
  - `IngestionDocumentProcessor` (`src/studyreg/worker/processor.py`) persists `width_points`, `height_points`, and `rotation_degrees` in `DocumentPage.extraction_metadata`.
- **Bounded Multi-Regulation Reasoning (`src/studyreg/qa/orchestrator.py`):**
  - `CrossReferenceOrchestrator` implements a deterministic, bounded state-machine traversal (`max_hops=2`, `max_references_per_hop=5`, `max_graph_nodes=15`, `max_retrieved_chunks=6`, `timeout_seconds=15.0`) with cycle detection, per-hop `build_retrieval_scope()` authorization/applicability/effective-date enforcement, and conflict/amendment detection.
  - Integrated into `QuestionAnsweringService` (`src/studyreg/qa/service.py`) and `POST /api/v1/programs/{program_id}/qa` (`QAResponse` metadata: `multi_regulation_used`, `regulations_consulted_count`, `cross_reference_hops`, `unresolved_references`, `inaccessible_references`, `conflicting_provisions`, `conflict_detail`).

---

## 2. API & Frontend Changes

- **Protected Citation & Preview APIs (`src/studyreg/api/routes/citations.py`, `src/studyreg/schemas/citations.py`):**
  - `GET /api/v1/citations/{chunk_id}?program_id={program_id}`: Enforces `HumanPrincipal`, `AuthorizationPolicy.require_program_access()`, same-institution, `ProgramRegulationApplicability`, and `require_visibility_access()`, returning regulation/version metadata, `cited_text`, `bounding_boxes`, `page_dimensions`, and `preview_url` (zero filesystem paths).
  - `GET /api/v1/programs/{program_id}/documents/{document_id}/pages/{page_number}/preview`: Serves authorized `image/png` previews from `LocalDocumentStorage` active generations (`401`/`403`/`404`).
- **Frontend (`frontend/src/`):**
  - Added `VisualCitationViewer` (`frontend/src/components/citations/VisualCitationViewer.tsx`) with responsive SVG bounding-box highlighting, rotation coordinate transforms (`0`/`90`/`180`/`270`), and graceful fallback when preview or boxes are unavailable.
  - Updated `QAWorkspacePage.tsx`, `ProgramsPage.tsx`, `api/client.ts`, and `types/api.ts`.

---

## 3. Verification & Resource Usage

- **Backend Unit Tests:** `tests/unit/test_phase2b_crossref_and_orchestrator.py` (`4 passed`) + full unit suite.
- **Backend PostgreSQL Integration Tests:** `tests/integration/test_phase2b_crossref_and_citations_postgres.py` (`2 passed` — real PostgreSQL DDL/constraint migration test + citation/preview auth & multi-reg Q&A).
- **Frontend:** `7` test files, `21 passed`, `tsc --noEmit` passed, ESLint `0` errors (`1` pre-existing Phase 1G warning), `vite build` passed (`58` modules).
- **Resource & Dependency Impact:** Zero new Python or npm dependencies installed; `.venv` and `.env` untouched; CPU-first pure-Python orchestrator.

---

## 4. Implemented vs Mocked vs Planned & Remaining Limitations

- **Implemented & Tested:** Cross-reference extractor/resolver/repository/service, Alembic migration `2b01a1b2c3d4`, `CrossReferenceOrchestrator`, visual bounding-box persistence, `GET /api/v1/citations/{chunk_id}`, `GET .../pages/{page_number}/preview`, and `VisualCitationViewer`.
- **Mocked in Automated Tests:** Embedding vectors (`MockEmbeddingProvider`) and answer generation (`MockAnswerGenerationProvider`).
- **Limitations:** Migration `2b01a1b2c3d4` was subsequently applied to the local PostgreSQL database (`alembic current` reports `2b01a1b2c3d4 (head)` as verified during Phase 2C inspection). Live local embedding/reranking/LLM inference remains blocked on missing ML packages and model weights.
