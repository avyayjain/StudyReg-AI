# ADR-0003: Program-Scoped Data Model and Multi-Program Retrieval (`StudyProgram`)

- **Status:** Accepted (Phase 1C Revision)
- **Date:** 2026-12-16
- **Related Deliverables:** [PRD.md](../PRD.md), [REQUIREMENTS.md](../REQUIREMENTS.md), [SYSTEM_ARCHITECTURE.md](../SYSTEM_ARCHITECTURE.md), [RAG_PIPELINE_DESIGN.md](../RAG_PIPELINE_DESIGN.md)

---

## 1. Context

Phase 0–1B schema modeled `Regulation -> RegulationVersion -> SourceDocument -> ... -> Chunk` without a `StudyProgram` entity. Earlier product descriptions implicitly assumed either a single-program pilot (e.g., MPMD) or flat selection of individual regulations. Evolving StudyReg AI into a multi-program university platform (supporting MPMD, MBS, and future programs added via administration without code changes) creates domain relationships that a 1:1 program-to-regulation mapping cannot model:

- One examination regulation (*Fachspezifische Prüfungsordnung*) may govern one specific program (`program_specific`).
- Shared module catalogs, track regulations, or joint degree appendices may apply to multiple programs (`shared`).
- General regulations (*Allgemeine / Rahmenprüfungsordnung*, university exam withdrawal/illness bylaws) apply across the entire institution (`institution_wide`).
- Different programs and regulations may have distinct visibility rules (`public`, `program_members`, `staff_only`, `admin_only`), and users can belong to multiple programs simultaneously.

---

## 2. Decision

Make **`Institution`** and **`StudyProgram`** first-class domain and database entities, separated cleanly from `Regulation` via a same-institution many-to-many applicability model:

1. **Core Domain Entities (Planned Phase 1D-A Alembic Migration):**
   - `institutions`: `id` (UUID PK), `name` (`VARCHAR(255)`, `NOT NULL`, `UNIQUE`), `is_active` (`BOOLEAN`, `NOT NULL`, default `TRUE`), `corpus_fingerprint` (`VARCHAR(64)`, `NOT NULL`, lowercase SHA-256 hex initialized to `SHA-256(b"")` = `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`), `created_at`, `updated_at`. No `institution_code` column is added in this phase.
   - `study_programs`: `id` (UUID PK), `institution_id` (`NOT NULL` FK → `institutions.id`, `ON DELETE RESTRICT`), `program_code` (`VARCHAR(100)`, `NOT NULL`, unique per institution via `uq_study_programs_institution_code`), `title`, `degree_type`, `faculty`, `default_language`, `corpus_fingerprint` (`VARCHAR(64)`, `NOT NULL`, lowercase SHA-256 hex initialized to `SHA-256(b"")`), `is_active`, `created_at`, `updated_at`, plus composite candidate key `uq_study_programs_id_institution` on `(id, institution_id)`. Zero hardcoded program or institution names in Python logic.
   - `regulations` modifications (replacing legacy `institution VARCHAR(255)` in the same migration: create `institutions` → backfill distinct names → add/populate `institution_id` → verify zero NULLs → set `NOT NULL` + FK → drop legacy `institution` string column; downgrade restores string from `institutions.name` first):
     - `institution_id`: `NOT NULL` FK → `institutions.id` (`ON DELETE RESTRICT`)
     - `applicability_scope`: `'program_specific' | 'shared' | 'institution_wide'`
     - `visibility`: `'public' | 'program_members' | 'staff_only' | 'admin_only'`
     - Composite candidate key `uq_regulations_id_inst_scope` on `(id, institution_id, applicability_scope)`.
     - **Do not add `corpus_fingerprint` to `regulations`.**
   - `program_regulation_applicability`: `id` (UUID PK), `study_program_id`, `regulation_id`, `institution_id` (`NOT NULL`), `regulation_applicability_scope` (`VARCHAR(32)`, `CHECK (regulation_applicability_scope IN ('program_specific', 'shared'))`), `is_primary`, optional `effective_from` / `effective_to`, `created_at`, `updated_at`:
     - `uq_pra_program_regulation` (`(study_program_id, regulation_id)`)
     - `fk_pra_program_same_institution`: composite FK `(study_program_id, institution_id)` → `study_programs(id, institution_id)` (`ON DELETE RESTRICT`)
     - `fk_pra_regulation_same_inst_scope`: composite FK `(regulation_id, institution_id, regulation_applicability_scope)` → `regulations(id, institution_id, applicability_scope)` (`ON DELETE RESTRICT`)
   - **Applicability Cardinality Rules, DB Constraints & Domain Concurrency:**
     - `program_specific`: applies **only** via explicit link — **exact cardinality `== 1`** when activated/published. DB partial unique index `uq_pra_single_program_specific ON program_regulation_applicability (regulation_id) WHERE regulation_applicability_scope = 'program_specific'` blocks `> 1` links in PostgreSQL; parent regulation row lock (`FOR UPDATE`) + domain check enforce `== 1` on activation/publication.
     - `shared`: applies **only** via explicit links — requires **minimum cardinality `>= 2`** linked programs before activation/publication, validated by application service while holding parent regulation row lock (`FOR UPDATE`) inside the mutating transaction.
     - `institution_wide`: applies automatically to all eligible active programs sharing `institution_id` and **must have `0` rows** in `program_regulation_applicability` (blocked at SQL level by `CHECK (regulation_applicability_scope IN ('program_specific', 'shared'))` + composite FK).
   - `query_logs` addition: nullable `study_program_id` FK → `study_programs.id` (`ON DELETE RESTRICT`) preserving historical query records and existing `fk_query_logs_version_same_regulation` constraints.
2. **Program-Aware SQL Retrieval Scope Predicate:**
   Every retrieval query executed for a selected `study_program_id` (and authorized caller) **must** filter `chunks` → `source_documents` → `regulation_versions` → `regulations` by **all** of:
   - `SourceDocument` eligibility: `(processing_status IN ('completed', 'partial')) OR (processing_status = 'degraded' AND active_ingestion_job_id IS NOT NULL)`
   - Active/selected `RegulationVersion` rule (`regulation_version_id = :explicit_version` or `is_current = TRUE` per regulation)
   - Applicability match:
     - `r.applicability_scope IN ('program_specific', 'shared') AND EXISTS (SELECT 1 FROM studyreg.program_regulation_applicability pra WHERE pra.regulation_id = r.id AND pra.study_program_id = :program_id ...)`
     - **OR** `r.applicability_scope = 'institution_wide' AND r.institution_id = :program_institution_id`
   - Caller visibility match (`r.visibility IN :permitted_visibilities`) after verifying user membership in `:program_id`.
   - Zero unrelated `program_specific` or unlinked `shared` regulations ever enter candidate vector (`pgvector`) or lexical (`tsvector`) sets.
3. **Historical Preservation:** Creating new programs, updating `ProgramRegulationApplicability`, or activating new `RegulationVersion`s never deletes or overwrites prior versions (`ON DELETE RESTRICT` remains enforced).
4. **Corpus Fingerprint Ownership & Deterministic Combination:** Two `VARCHAR(64) NOT NULL` SHA-256 hex fingerprints live strictly on `institutions.corpus_fingerprint` (institution-wide bylaws) and `study_programs.corpus_fingerprint` (program-specific + linked shared regulations). Effective program fingerprint is computed deterministically as `sha256(f"program:{study_program.corpus_fingerprint}|institution:{institution.corpus_fingerprint}".encode("utf-8")).hexdigest()` and updated inside the same PostgreSQL transaction as corpus/applicability/version commits.

---

## 3. Why Needed, Trade-offs & Timing

- **Why needed:** Prevents cross-program contamination while enabling general university bylaws (`APO`/`RPO`) and shared handbooks to automatically enrich retrieval for any program linked or added through admin operations—no code deploys required for MBS or subsequent programs.
- **Trade-offs:**
  - *Pros:* Clean M:N modeling matches real German university regulatory structures (`RPO` + `FPO` + shared *Modulhandbücher*); preserves full Phase 0–1B provenance tables without breaking existing foreign keys.
  - *Cons:* Adds one migration (`study_programs`, `program_regulation_applicability`, `regulations` columns, `query_logs.study_program_id`) and a small SQL join/exists filter on retrieval (easily indexed via `(study_program_id, regulation_id)` and `(institution, applicability_scope)`).
- **Timing:**
  - *Immediate (Phase 1C):* Document complete schema, cardinality constraints, retrieval filter contract, and admin APIs.
  - *Implementation (Phase 1D-A & 1D-B):* Land Alembic migration and program/applicability services before Phase 1D-C/D auth APIs and Phase 1E multi-program retrieval.

---

## 4. Alternatives Rejected

- **1:1 `study_program_id` foreign key directly on `regulations`:** Forces duplicating *Rahmenprüfungsordnungen* and shared module handbooks per program, creating stale copies and ingestion waste.
- **Hardcoded Python config mapping program slugs (`"mpmd"`, `"mbs"`) to regulation UUIDs:** Violates zero-code program onboarding and breaks admin lifecycle governance.
