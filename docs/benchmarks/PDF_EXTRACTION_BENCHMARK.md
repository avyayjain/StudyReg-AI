# StudyReg AI — Phase 1E-A PDF Extraction Feasibility Benchmark

**Status:** `INCONCLUSIVE` (Infrastructure, Environment, Licensing, and Cold/Warm Initialization Measured; Corpus Quality & 80-Page Runtime Gates `NOT_RUN`)

**Decision:** **Hold production PDF parser selection (`INCONCLUSIVE`)** until the representative German/English study-regulation PDF corpus and German Tesseract language data (`deu.traineddata`) are supplied locally and evaluated with the reproducible harness.

---

## 1. Executive Summary

StudyReg AI evaluated two isolated PDF extraction stacks outside the main application `.venv` (`pyproject.toml` and `.env` left untouched):

1. **Baseline (`pymupdf==2.2` + Tesseract CLI):** Minimal disk footprint (`213.1 MB` isolated env), sub-second initialization (`0.0877 s` warm / `0.8848 s` first import), low memory usage (`51.0 MB` – `65.88 MB` peak RSS), **but** carries **AGPL-3.0 / Artifex Commercial License** obligations (`pymupdf==2.2`) plus `UNKNOWN` license metadata on `pymupdf4llm==2.2` and `pymupdf_layout==2.2`.
2. **Candidate (`docling==2.159.1` CPU-only + `tesseract_cli`):** Clean permissive core stack (`MIT` / `Apache-2.0` / `BSD-3-Clause`, only weak-copyleft `MPL-2.0` on `certifi` and `tqdm`, and permissive HF weights `apache-2.0` + `cdla-permissive-2.0`), isolated env + model cache totaling **`1.75 GB`** (`1,223.6 MB` env + `530.1 MB` HF model cache), zero VRAM consumption (`0 MiB`), and **`972.4 MB` – `1,111.7 MB` peak RSS** just during `DocumentConverter` initialization (`13.6961 s` warm cached init; `138.7335 s` cold init including weight download).

Two concrete operational blockers prevent approving or rejecting Docling today:
- **No representative local PDF dataset exists** in the repository (`data/` contains only `.gitkeep` and `eval/` contains only `.gitkeep`) or `STUDYREG_BENCHMARK_DATA_DIR`, leaving quality gates (`reading_order`, `table_f1`, `native_text_accuracy`, `coverage_ratio`) and the 80-page runtime gate (`<= 180 s`) as **`NOT_RUN`**.
- **Environment readiness gaps on the benchmark host:**
  - Tesseract `deu` traineddata is missing (`languages = ["eng", "osd"]`, `has_deu = false`), forcing both pipelines to fall back from `deu+eng` to `eng`.
  - Host available RAM during normal developer workload starts at **`2.84 GB` – `3.13 GB`** (out of `15.73 GB` physical RAM) and drops to **`2.17 GB` – `2.31 GB`** during Docling CPU initialization alone — already below the `>= 4.00 GB` system-available RAM safety gate.

---

## 2. Actual Host Hardware & Environment

| Metric | Observed Measurement | Notes / Implications |
| --- | --- | --- |
| Operating System | Windows 11 (`Windows-10-10.0.26300-SP0`, `AMD64`) | Logical CPU cores: `8` |
| Python Runtime | Python `3.11.17` (64-bit) | Application `.venv` untouched (`pip check` clean) |
| Physical RAM | `15.729 GB` (`16,889,192,448` bytes) | Normal dev workload available RAM: `2.835 GB` – `3.131 GB` |
| GPU | NVIDIA GeForce MX330 (`2048 MiB` VRAM) | `0 MiB` used; Docling pinned to CPU (`AcceleratorDevice.CPU`) |
| Host Disk (`C:`) | `456.71 GB` total, `81.02 GB` – `81.53 GB` free | Repository + `.venv`: `0.140 GB` (`149,998,382` bytes) |
| Storage Preflight | `PREFLIGHT_PASSED` | Projected total footprint `2.934 GB` (`<= 10 GB` budget; `>= 2 GB` free headroom) |
| Tesseract OCR | `tesseract v5.4.0.20240606` | System Tesseract binary; `languages = ["eng", "osd"]`, **`has_deu = false`** |

**Tesseract Gap:** German OCR (`deu.traineddata`) is not installed in the system `tessdata/` directory. Both benchmark adapters log requested `deu+eng` and effective fallback `eng` without inventing German OCR results.

---

## 3. Dataset Composition & Readiness

Repository inspection confirmed:
- `data/documents/`, `data/temp/`, and `eval/` contain zero PDFs and zero committed dataset files.
- `STUDYREG_BENCHMARK_DATA_DIR` is not configured.
- Therefore, **`dataset.ready = false`** and **`dataset.status = "NOT_RUN"`**.

No synthetic PDFs were substituted for real German/English university examination regulations (`Studien- und Prüfungsordnungen`) or for the 80-page runtime gate. Reproducible manifest and annotation templates are provided at:
- [manifest.template.json](./manifest.template.json) (validated by [manifest.schema.json](../../scripts/benchmarks/pdf_extraction/manifest.schema.json))
- [gold_annotations.template.json](./gold_annotations.template.json) (validated by [annotation.schema.json](../../scripts/benchmarks/pdf_extraction/annotation.schema.json))

**Required target dataset before re-running live:** `>= 5` representative PDFs across all 5 categories (`digital_text`, `scanned`, `mixed`, `table_heavy`, `complex_layout`), `>= 80` total pages including one single `>= 80`-page regulation PDF (`is_runtime_gate_80p = true`), `>= 20` visual-inspection annotated pages (single-column + multi-column), and `>= 3` annotated tables (including multi-line headers and merged cells).

---

## 4. Benchmark Methodology

Both pipelines run in separate subprocesses backed by isolated Python 3.11 virtual environments outside the repository (`%LOCALAPPDATA%\studyreg-benchmark\envs\` and `%LOCALAPPDATA%\studyreg-benchmark\cache\`) and output identical normalized JSON schemas (`DocumentExtractionResult` with `ExtractedPage`, `TextBlock`, `ExtractedTable`, `ExtractedFigure`) into local scratch storage (never committed):

- **Baseline (`pymupdf`):** PyMuPDF (`fitz` / `pymupdf==2.2`) native block extraction + `page.find_tables()`, routing scanned/low-text pages (`< 40` alphanumeric characters + images) to Tesseract OCR CLI (`300 DPI`, requested `deu+eng`).
- **Candidate (`docling`):** `DocumentConverter` configured offline/CPU-only (`AcceleratorDevice.CPU`, `num_threads=4`, `do_ocr=True`, `do_table_structure=True`, `TableStructureOptions(mode=FAST)`, VLM disabled, Tesseract CLI OCR requested `deu+eng`). Per-page `ocr_used` is derived from Docling cell provenance (`TextCell.from_ocr`) and reported as `None` when unambiguous page attribution is unavailable, rather than assuming `True`.
- **Independent Source Page Verification:** Source PDF page counts are measured independently (`pymupdf` / `pypdfium2`) before dataset verification and passed into conversion; Docling output cannot overwrite source page counts or select the 80-page runtime gate document solely from manifest flags. Items without valid source-page provenance are counted as warnings and excluded rather than defaulted to page `1`, and `PARTIAL_SUCCESS` conversions cannot report `100%` coverage silently.
- **Security & Git hygiene:** Neither extracted document text nor raw table cell bodies nor local filesystem paths are written to `docs/benchmarks/`. Manifest `doc_id` entries use opaque IDs (`^DOC-[A-Z]{2}-[0-9]{2,4}$`), and `assert_no_local_path_disclosure()` blocks any tracked output containing drive-rooted paths or file-scheme URIs.

### 4.1 Hardened Metric & Gate Definitions

- **Reading-Order Pairwise Accuracy (`evaluate_reading_order`):**
  - *Previous definition:* computed concordant pairs divided only by matched pairs (`len(matched) * (len(matched) - 1) / 2`), allowing heavy text omission to retain a `1.0` score.
  - *Corrected definition:* computes concordant pairs divided by the full expected pair denominator `N * (N - 1) / 2` across all `N` expected blocks (`1:1` alignment; missing blocks contribute `0` concordant pairs, and extra duplicate blocks are tracked separately and cannot raise the score). Gate 1 uses this omission-sensitive metric alongside separate `block_recall`, `block_precision`, `missing_blocks`, and `duplicated_blocks`.
- **Table Detection & Cell F1 (`evaluate_tables`):**
  - *Previous definition:* summed predicted cells only from matched gold tables, ignoring extra unrelated or duplicate predicted tables.
  - *Corrected definition:* assigns gold and predicted tables `1:1` deterministically per inspected page, reports both `detection_recall` and `detection_precision`, counts unmatched predicted tables (`false_positive_tables`) and all of their cells (`unmatched_predicted_cells`) as false positives in `cell_precision` / `cell_f1`, and counts missing gold tables and cells as false negatives.
- **80-Page End-to-End Runtime Gate (`gate_5_runtime_80p_le_180s`):**
  - *Previous definition:* evaluated `conversion_seconds` only, excluding adapter initialization.
  - *Corrected definition:* reports `init_seconds` separately (excluding initial network model downloads), diagnostic `gate_80p_conversion_median_seconds`, cold startup + conversion (`gate_80p_cold_end_to_end_seconds`), and warm startup + conversion (`gate_80p_warm_end_to_end_seconds`), requiring **both** cold and warm end-to-end timings to satisfy `<= 180.0 s`.
- **Fail-Closed License Gate (`gate_8_licensing_clear`) & Annotation Integrity:**
  - *Previous / Corrected license check:* evaluates Python wheel licenses and cached Hugging Face model-weight licenses (`docling-project/docling-layout-heron`, `docling-project/docling-models`) separately via `evaluate_docling_licensing()` and fails closed whenever package inventory, model inventory, or expected model licenses are missing, unknown, AGPL/GPL, or weak-copyleft (`MPL-2.0`).
  - *Annotation validation:* requires unique `(doc_id, page_number)` and `(doc_id, page_number, table_id)` keys, valid cell/span bounds without duplicates or overlaps, cross-manifest `doc_id` existence, verified source-page range checks, and distinct page (`>= 20`) / table (`>= 3`) counts.

---

## 5. Quality Evaluation (`NOT_RUN`)

All corpus quality metrics remain `null` / `NOT_RUN` pending local corpus placement (documented cleanly in [benchmark_results.json](./benchmark_results.json)):

| Metric Group | Metric | Baseline (PyMuPDF + Tesseract) | Candidate (Docling CPU) | Delta | Adoption Gate |
| --- | --- | --- | --- | --- | --- |
| Page Coverage | `coverage_ratio`, failed docs, missing pages | `NOT_RUN` | `NOT_RUN` | `NOT_RUN` | Candidate `coverage_ratio == 1.0`, `0` missing/failed |
| Text Accuracy | Scanned CER, mean WER, native accuracy, symbol preservation (`§`, `Abs.`, `Nr.`, umlauts, `ß`, decimal commas) | `NOT_RUN` | `NOT_RUN` | `NOT_RUN` | Candidate native accuracy regression `<= 2 pp` |
| Reading Order | Pairwise accuracy, LIS `%` ordered, single vs multi-column, missing/duplicated blocks | `NOT_RUN` | `NOT_RUN` | `NOT_RUN` | Candidate pairwise delta `>= +5 pp` |
| Tables | Detection recall, row/col accuracy, cell P/R/F1, exact structure, merged headers, header association | `NOT_RUN` | `NOT_RUN` | `NOT_RUN` | Candidate cell F1 delta `>= +5 pp` |
| Figures | Detected figures, caption match, OCR-within-figure count | `NOT_RUN` | `NOT_RUN` | `NOT_RUN` | Diagnostic |

---

## 6. Observed Initialization, Runtime & Resource Footprint

Isolated environment installation and `--init-only-on-missing-dataset` execution completed cleanly:

| Measurement | Baseline (`pymupdf` env) | Candidate (`docling` env) | Notes / Gate Check |
| --- | --- | --- | --- |
| Isolated Python Env Disk Size | `213,147,644` B (`203.3 MB`) | `1,223,638,526` B (`1,167.0 MB`) | Well within `10 GB` budget |
| Model Cache Disk Size | `0` B | `530,085,553` B (`505.5 MB`) | HF models `docling-layout-heron` + `docling-models` |
| Cold Initialization (Uncached) | `0.8848 s` | `138.7335 s` | Includes initial HF weight download into dedicated cache |
| Warm Initialization (Cached) | `0.0877 s` | `13.6961 s` | Zero download; local cache only |
| Peak Process RSS (Cold -> Warm Init) | `65.88 MB` -> `51.00 MB` | `1,111.66 MB` -> `972.40 MB` | Document conversion peak RSS remains `NOT_RUN` |
| Min System Available RAM During Init | `2.761 GB` -> `3.069 GB` | `2.308 GB` -> `2.168 GB` | **Already `< 4.00 GB` required headroom under current host load** |
| Peak GPU VRAM Used | `0 MiB` | `0 MiB` | Strictly CPU execution verified |
| 80-Page Median Runtime Gate | `NOT_RUN` | `NOT_RUN` | Gate threshold: `<= 180.0 s` |

---

## 7. Complete Dependency & Model Weight License Inventory

Audited directly from installed wheel metadata (`importlib.metadata`) and cached Hugging Face `README.md` YAML frontmatter:

### 7.1 Baseline Environment (`pymupdf_env`, 12 packages)

| Package | Version | License Metadata | Review Status |
| --- | --- | --- | --- |
| `pymupdf` | `2.2` | `Dual Licensed - GNU AFFERO GPL 3.0 or Artifex Commercial License` | **`COPYLEFT_AGPL_FLAG_LEGAL_REVIEW`** |
| `pymupdf4llm` | `2.2` | `UNKNOWN` | **`FLAG_LEGAL_REVIEW`** |
| `pymupdf_layout` | `2.2` | `UNKNOWN` | **`FLAG_LEGAL_REVIEW`** |
| Remaining 9 deps (`psutil`, etc.) | — | Permissive (`BSD` / `MIT` / `Apache-2.0`) | `PERMISSIVE` |

> **Implication:** Retaining PyMuPDF for a web-facing multi-program RAG platform requires legal/commercial review regarding AGPL-3.0 network-interaction obligations or obtaining a commercial Artifex license, and replacing or clarifying `pymupdf4llm` / `pymupdf_layout` if used.

### 7.2 Candidate Environment (`docling_env`, 110 packages + 2 HF model repos)

**Core & Key Transitive Packages (All `PERMISSIVE` except 2 weak-copyleft `MPL-2.0` packages):**

| Component | Version | License | Review Status |
| --- | --- | --- | --- |
| `docling` / `docling-slim` / `docling-core` / `docling-ibm-models` / `docling-parse` | `2.159.1` / `2.110.0` / `4.0.6` / `7.29.1` | `MIT` | `PERMISSIVE` |
| `torch` (CPU wheel) | `2.15.0` | `Apache-2.0 AND BSD-2/3-Clause AND MIT ...` | `PERMISSIVE` |
| `transformers`, `opencv-python-headless`, `rapidocr` | `5.27.1`, `5.1.0.95`, `3.10.1` | `Apache-2.0` | `PERMISSIVE` |
| `numpy`, `pandas`, `scipy`, `pypdfium2`, `pillow` | `2.4.6`, `3.1.2`, `1.17.1`, `5.15.2`, `13.0.0` | `BSD-3-Clause` / `MIT-CMU` / `Apache-2.0` | `PERMISSIVE` |
| `certifi` | `2026.11.20` | `MPL-2.0` | `WEAK_COPYLEFT_REVIEW` |
| `tqdm` | `4.70.2` | `MPL-2.0 AND MIT` | `WEAK_COPYLEFT_REVIEW` |

**Cached Hugging Face Model Weights (Verified from Snapshot `README.md`):**

| Model Repository | Snapshot Revision | Declared License | Review Status |
| --- | --- | --- | --- |
| `docling-project/docling-layout-heron` | `8f39ad3c0b4c58e9c2d2c84a38465abf757272d8` | `apache-2.0` | `PERMISSIVE` |
| `docling-project/docling-models` | `fc0f2d45e2218ea24bce5045f58a389aed16dc23` | `cdla-permissive-2.0` | `PERMISSIVE` |

**External OCR Engine:** Tesseract OCR v5.4.0 is Apache-2.0; however, only `eng` and `osd` traineddata are installed locally (`deu` missing).

---

## 8. Limitations, Failure Risks & Gate Decision

1. **Decision (`INCONCLUSIVE`):** Docling cannot yet be recommended (`DOCLING_APPROVED`) or rejected (`PYMUPDF_BASELINE_RETAINED`) on extraction quality because the representative 5-category corpus, 80-page runtime benchmark PDF, and ground-truth annotations do not yet exist on disk.
2. **Tight Host RAM (`< 4 GB` Available Headroom):** On a `15.73 GB` Windows workstation running IDE/PostgreSQL/background services (`~2.8` – `3.1 GB` free RAM), Docling CPU alone consumed `~1.0 GB` RSS at idle converter init (`2.17 GB` – `2.31 GB` remaining host RAM). Even before converting an 80-page PDF, `gate_6_ram_headroom_ge_4gb` failed against normal background load. Running Docling in production on this host class would require worker memory limits (`MAX_WORKERS=1`, strict container/process isolation) or freeing host services during ingestion.
3. **German OCR Readiness:** Without `deu.traineddata`, both Tesseract-backed pipelines will misread German diacritics (`ä`, `ö`, `ü`, `ß`) and compound nouns on scanned SPO pages.
4. **Licensing Asymmetry:** While Docling has zero AGPL dependencies, PyMuPDF (`pymupdf==2.2`) is dual AGPL-3.0 / commercial; if `INCONCLUSIVE` later resolves to rejecting Docling (e.g., due to runtime `> 180s` or RAM), an alternative permissive baseline such as `pypdfium2` + `pdfplumber` / `pytesseract` should be considered unless Artifex licensing is acceptable.

---

## 9. How to Re-Run Once Corpus & German OCR Data Are Present

1. Install German Tesseract data (`deu.traineddata`) into the system Tesseract `tessdata/` directory and verify `tesseract --list-langs` lists `deu` and `eng`.
2. Prepare a local dataset folder outside Git (for example inside `%LOCALAPPDATA%\studyreg-benchmark\dataset\`) containing:
   - The local SPO PDFs
   - `manifest.json` following [manifest.template.json](./manifest.template.json)
   - `gold_annotations.json` following [gold_annotations.template.json](./gold_annotations.template.json)
3. Set `STUDYREG_BENCHMARK_DATA_DIR` to that folder and run the full benchmark:

```powershell
$env:STUDYREG_BENCHMARK_DATA_DIR = "$env:LOCALAPPDATA\studyreg-benchmark\dataset"
.\.venv\Scripts\python.exe -m scripts.benchmarks.pdf_extraction.run_benchmark `
  --repetitions 3 `
  --cpu-threads 4 `
  --output-json docs/benchmarks/benchmark_results.json
```

All raw per-document extractions stay in `%LOCALAPPDATA%\studyreg-benchmark\scratch\` and are never written to `docs/benchmarks/`.
