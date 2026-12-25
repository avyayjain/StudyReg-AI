# StudyReg AI — Phase 2D Implementation Report

**Milestone:** Phase 2D — Corpus Development & Real-World Evaluation
**Repository:** `https://github.com/avyayjain/StudyReg-AI`
**Branch:** `main`
**Baseline Commit SHA:** `8d82e91da01fef1fed50e0f876a783d836a65088`
**Live PostgreSQL Alembic Revision:** `2b01a1b2c3d4 (head)` (unchanged; zero migrations added)

---

## 1. Executive Summary

Phase 2D establishes the complete offline **corpus governance, source registry validation, annotation methodology, and subgroup evaluation reporting** required to transition StudyReg AI from synthetic fixtures to governed official university regulations.

**Implementation completion vs. real-world quality achievement:**
- **Implemented & Verified:** Corpus governance (2D-A), offline CLI validation, `.gitignore` protections, annotation handbook, evaluation subgroup breakdowns, and execution-mode disclosure (2D-D extensions).
- **Blocked (Not Fabricated):** Official PDF downloads (2D-B), 40–60 human-verified gold annotations (2D-C), real-model inference execution (2D-D gates), and failure-driven quality remediation (2D-E). No fake documents, checksums, UUIDs, annotations, or scores were created.

---

## 2. Workstream Status Breakdown

| Workstream | Status | Details |
| --- | --- | --- |
| **2D-A — Corpus governance & source registry** | **Completed** | Implemented `src/studyreg/eval/corpus.py`, exported `eval/corpus/source_registry.schema.json`, added `eval/corpus/source_registry.template.json`, created `eval/corpus/{raw,processed,annotations}/.gitkeep`, updated `.gitignore`, added `validate-corpus` CLI command, and authored `docs/CORPUS_GOVERNANCE.md` and `docs/ANNOTATION_HANDBOOK.md`. |
| **2D-B — Official document acquisition & ingestion** | **Blocked** | Outbound network access is unavailable in the sandbox, and redistribution rights for official PDFs require explicit review before storing/committing copies. Template includes HTW Berlin official gazette URL placeholder (`verification_status: pending_verification`). Existing PDF ingestion pipeline (`PdfPlumberTesseractParser` + `IngestionDocumentProcessor`) remains verified via Phase 2A PostgreSQL E2E tests. |
| **2D-C — Gold evaluation dataset (40–60 cases)** | **Blocked** | Depends on acquired official PDFs from 2D-B and independent human reviewer annotation/adjudication. Reuses existing `GoldenEvaluationCase` schema; full 13-category methodology and leakage-free split rules documented in `docs/ANNOTATION_HANDBOOK.md`. |
| **2D-D — Real-world RAG evaluation** | **Partially Completed** | Harness extended with `corpus_version`, `execution_disclosure`, and `subgroup_breakdowns` (`language`, `institution_id`, `study_program_id`, `answerability`, `case_type`). Real-world quality gates remain `NOT_RUN` because official corpus, gold annotations, and local ML packages/weights (`sentence_transformers`, `torch`, quantized GGUF runtime) are absent. |
| **2D-E — Evidence-based quality remediation** | **Blocked / Deferred** | Per Phase 2D rules, no speculative architectural changes were made without real-world evaluation failures. |

---

## 3. Files Added & Modified

### Added
- `src/studyreg/eval/corpus.py`
- `eval/corpus/source_registry.schema.json`
- `eval/corpus/source_registry.template.json`
- `eval/corpus/raw/.gitkeep`
- `eval/corpus/processed/.gitkeep`
- `eval/corpus/annotations/.gitkeep`
- `docs/CORPUS_GOVERNANCE.md`
- `docs/ANNOTATION_HANDBOOK.md`
- `docs/phase-reports/phase-2d-implementation-report.md`
- `tests/unit/test_phase2d_corpus_and_subgroups.py`

### Modified
- `.gitignore` (excludes contents of `eval/corpus/raw/*`, `eval/corpus/processed/*`, `eval/corpus/annotations/*`, retaining `.gitkeep`)
- `src/studyreg/eval/__init__.py` (exports corpus models/functions)
- `src/studyreg/eval/__main__.py` (adds `validate-corpus` CLI subcommand)
- `src/studyreg/eval/reporting.py` (adds `corpus_version`, `execution_disclosure`, `compute_subgroup_breakdowns()`, and Markdown rendering)
- `docs/ROADMAP.md` (adds Phase 2D section)
- `docs/REQUIREMENTS.md` (adds corpus governance requirement)

---

## 4. Real-World Acceptance Gates & Disclosure

| Gate | Target | Status | Reason |
| --- | --- | --- | --- |
| Retrieval Recall@5 | `>= 0.88` | **`NOT_RUN`** | No official annotated corpus or local embedding/reranker weights |
| Citation Match | `>= 0.92` | **`NOT_RUN`** | No official annotated corpus or real answer generation runtime |
| Answer Faithfulness | `>= 0.95` | **`NOT_RUN`** | No official annotated corpus or real answer generation runtime |
| Safe Abstention | `>= 0.95` | **`NOT_RUN`** | No official annotated corpus or real answer generation runtime |
| Cross-Program Leakage | `== 0.00` | **`NOT_RUN`** (real corpus) | Mock/synthetic fixture isolation remains verified (`0.0`) in PostgreSQL integration suite |

---

## 5. Recommended Next Steps (Unblocking 2D-B–E)

1. Acquire 6–10 verified official regulation PDFs (starting with HTW Berlin + a second institution) into gitignored `eval/corpus/raw/`, record SHA-256 checksums and licence notes in `eval/corpus/source_registry.json`, and run `python -m studyreg.eval validate-corpus --registry eval/corpus/source_registry.json --corpus-root eval/corpus`.
2. Ingest the local PDFs via the existing StudyReg AI upload/worker pipeline and record `CorpusSourceMapping` UUID bindings.
3. Annotate 40–60 cases following `docs/ANNOTATION_HANDBOOK.md` across all 13 categories with two-reviewer sign-off (`gold-verified:*`).
4. With separate approval, install lightweight CPU-first ML dependencies/weights (`intfloat/multilingual-e5-small`, `BAAI/bge-reranker-v2-m3`, quantized GGUF runtime) and run `python -m studyreg.eval run-retrieval` / `run-qa` to populate real-world gates and drive 2D-E remediation.

---

## 6. Safeguards & Git State

- `.venv`, `.env`, Python version, dependencies, and PostgreSQL schema/migrations were **not modified**.
- Zero copyrighted PDFs or student personal data added.
- No staging, commits, or pushes executed.
