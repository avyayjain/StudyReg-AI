# StudyReg AI — Phase 2E Implementation Report

**Milestone:** Phase 2E — Official Corpus Acquisition & Gold Dataset Preparation
**Repository:** `https://github.com/avyayjain/StudyReg-AI`
**Branch:** `main`
**Baseline Commit SHA:** `facd660bbe90c53063f305ef04f49d2ddde88f3c`
**Live PostgreSQL Alembic Revision:** `2b01a1b2c3d4 (head)` (unchanged; zero migrations added)

---

## 1. Executive Summary

Phase 2E discovered authoritative official university regulation sources for **2 German institutions** (**HTW Berlin** and **TU Berlin**) and **4 programmes** (`MPMD`, `AI-M`, `IMI-M`, `MBAE-LSM`, plus institution-wide frameworks `RStPO Ba/Ma` and `AllgStuPO`), populated a validated discovery registry (`eval/corpus/source_registry.json`), published a manual acquisition checklist (`docs/OFFICIAL_CORPUS_ACQUISITION_CHECKLIST.md`), and implemented offline local PDF inspection (`inspect-pdf`), deterministic regulation-family evaluation splitting, and dataset readiness auditing (`audit-dataset`).

**Network limitation verified:** Outbound HTTP requests inside the execution sandbox fail DNS resolution (`The remote name could not be resolved: 'www.htw-berlin.de'`). Therefore, raw PDFs were **not** downloaded, checksums were **not** fabricated, and no real-world annotations or metrics were manufactured.

---

## 2. Workstream Status

| Workstream | Status | Details |
| --- | --- | --- |
| **A — Official source discovery & acquisition** | **Discovery Done / Download Blocked** | 7 authoritative sources discovered via web search across HTW Berlin (`RStPO`, `MPMD StPO`, `MPMD ZZO`, `AI-M`, `IMI-M`, `MBAE-LSM` bilingual DE/EN) and TU Berlin (`AllgStuPO`). Local PDF download blocked by sandbox network isolation. |
| **B — Corpus registry population** | **Completed (Discovery State)** | `eval/corpus/source_registry.json` populated with `verification_status: pending_verification`, `access_date: 2026-12-25`, `local_relative_path: null`, `sha256_checksum: null`. Original template untouched. |
| **C — Official document ingestion & DB mapping** | **Blocked on Local PDFs** | Requires user to manually download official PDFs into gitignored `eval/corpus/raw/` and run the existing authenticated upload/worker pipeline. `CorpusSourceMapping` loader ready. |
| **D — Gold evaluation dataset (40–60 cases)** | **Blocked on Local PDFs & Reviewers** | Depends on acquired official PDFs and two independent human reviewers (`gold-verified:*`). |
| **E — Evaluation readiness tooling** | **Completed** | Implemented `src/studyreg/eval/corpus_import.py` (`inspect_local_pdf_artifact`, `assign_evaluation_splits`, `load_source_mappings`, `audit_dataset_readiness`) and CLI subcommands `inspect-pdf` and `audit-dataset`. Real-world gates remain **`NOT_RUN`**. |

---

## 3. Official Sources Registered (`eval/corpus/source_registry.json`)

| `source_id` | Institution | Programme | Language | Status | SHA-256 |
| --- | --- | --- | --- | --- | --- |
| `htw-rstpo-bama-current` | HTW Berlin | Institution-wide | `de` | `pending_verification` | `null` |
| `htw-mpmd-stpo-current` | HTW Berlin | `MPMD` | `de` | `pending_verification` | `null` |
| `htw-mpmd-zzo-current` | HTW Berlin | `MPMD` | `de` | `pending_verification` | `null` |
| `htw-ai-master-amend-2025` | HTW Berlin | `AI-M` | `de` | `pending_verification` | `null` |
| `htw-imi-master-stpo-2016` | HTW Berlin | `IMI-M` | `de` | `pending_verification` | `null` |
| `htw-mbae-lsm-stpo-2021` | HTW Berlin | `MBAE-LSM` | `de-en` | `pending_verification` | `null` |
| `tu-berlin-allgstupo-de` | TU Berlin | Institution-wide | `de` | `pending_verification` | `null` |

---

## 4. Files Added & Modified

### Added
- `eval/corpus/source_registry.json`
- `docs/OFFICIAL_CORPUS_ACQUISITION_CHECKLIST.md`
- `docs/phase-reports/phase-2e-implementation-report.md`
- `src/studyreg/eval/corpus_import.py`
- `tests/unit/test_phase2e_corpus_import_and_readiness.py`

### Modified
- `src/studyreg/eval/__init__.py`
- `src/studyreg/eval/__main__.py`
- `docs/ROADMAP.md`

---

## 5. Safeguards & Next Steps

- `.env`, `.venv`, Python 3.11, installed packages, and PostgreSQL schema/migrations were **not modified**.
- Zero copyrighted PDFs, student PII, model weights, or fabricated checksums/UUIDs/metrics were added.
- Next action: User downloads the 7 official PDFs per [OFFICIAL_CORPUS_ACQUISITION_CHECKLIST.md](../OFFICIAL_CORPUS_ACQUISITION_CHECKLIST.md), verifies hashes with `inspect-pdf`, updates `source_registry.json`, ingests via the existing pipeline, and performs two-reviewer gold annotation.
