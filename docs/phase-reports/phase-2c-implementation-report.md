# StudyReg AI — Phase 2C Implementation Report

**Milestone:** Phase 2C — RAG Evaluation, Golden Dataset & Runtime Readiness
**Repository:** `https://github.com/avyayjain/StudyReg-AI`
**Branch:** `main`
**Starting Commit SHA:** `1c3a4e96f85759bcb22db8fa9ef07f9c9b4e70d4`
**Live PostgreSQL Alembic Revision (read-only verified):** `2b01a1b2c3d4 (head)`

---

## 1. Executive Summary

Phase 2C implements a reproducible, zero-download, zero-new-dependency RAG evaluation framework behind the existing StudyReg AI retrieval, authorization, and Q&A boundaries. It provides versioned DE/EN golden dataset validation, 4-mode retrieval evaluation (`bm25_only`, `vector_only`, `hybrid_rrf`, `hybrid_rrf_rerank`), end-to-end Q&A quality/security evaluation, local ML runtime readiness probing, and a reproducible CLI producing JSON and Markdown reports with explicit `PASS | FAIL | NOT_RUN` acceptance gates.

All real-world quality gates (`Recall@5 >= 0.88`, `Citation Match >= 0.92`, `Faithfulness >= 0.95`, `Safe Abstention >= 0.95`, `Cross-Program Leakage == 0.00`) remain explicitly **`NOT_RUN`** until a representative annotated university regulation dataset and real local model inference artifacts/packages are available.

---

## 2. Implemented Components

### Phase 2C-A — Golden Dataset Architecture
- `src/studyreg/eval/dataset.py`: Pydantic v2 frozen models `GoldenDataset`, `GoldenEvaluationCase`, `ExpectedPageRange`, `CrossReferenceChainExpectation`, deterministic SHA-256 `compute_dataset_fingerprint()`, `resolve_dataset_file()`, `load_golden_dataset()`, and `export_dataset_json_schema()`.
- `eval/schema/golden_dataset.schema.json`: Canonical JSON Schema exported from `GoldenDataset`.
- `eval/examples/synthetic_golden_dataset.json`: Clearly marked synthetic DE/EN/cross-reference/unanswerable example template (`is_synthetic_example: true`). Zero real university documents or student data.

### Phase 2C-B — Retrieval Evaluation Harness
- `src/studyreg/eval/retrieval_runner.py`: `RetrievalEvaluationRunner` comparing `bm25_only`, `vector_only`, `hybrid_rrf` (`RRF_K=60`), and `hybrid_rrf_rerank` using production `build_retrieval_scope()`, `LexicalBM25RetrieverProvider.search()`, `VectorRetrieverProvider.search()`, `reciprocal_rank_fusion()`, and `HybridRetriever.retrieve()`.
- `src/studyreg/eval/metrics.py`: `recall_at_k`, `precision_at_k`, `mean_reciprocal_rank`, `ndcg_at_k`, `percentile`, and `match_relevant_candidate_ids`.
- `src/studyreg/eval/resources.py`: Lightweight OS-native `measure_process_rss_mb()` (with 64-bit Windows `HANDLE` typing fix for `kernel32.GetCurrentProcess` / `psapi.GetProcessMemoryInfo`), optional CUDA VRAM probe, and model cache disk measurement.

### Phase 2C-C — Answer Quality Evaluation
- `src/studyreg/eval/qa_runner.py`: `QAEvaluationRunner` evaluating `QuestionAnsweringService` end-to-end with strict `AuthorizationPolicy.require_program_access()`, citation provenance checks (`evaluate_citation_match`), deterministic evidence-grounding checks (`evaluate_faithfulness`), and safe abstention checks (`evaluate_abstention`).

### Phase 2C-D — Model Runtime Readiness

| Component | Existing Implementation | Runtime Deps Installed | Model Files Available | Tested With Real Inference | Notes |
| --- | --- | --- | --- | --- | --- |
| Embedding | `LocalEmbeddingProvider` (`local_files_only=True`) | `False` | `False` | `False` | `sentence_transformers`/`torch` not installed in `.venv` |
| Reranker | `LocalCrossEncoderReranker` (`local_files_only=True`) | `False` | `False` | `False` | `sentence_transformers`/`torch` not installed in `.venv` |
| Answer generation | `MockLLMClient` behind `LLMClient` & `AnswerGenerationProvider` | `False` | `False` | `False` | Recommended CPU-first adapter: `llama-cpp-python` + quantized GGUF (not installed/downloaded) |

### Phase 2C-E — Reproducible Reporting & CLI
- `src/studyreg/eval/reporting.py`: `EvaluationReport`, `QualityGateResult`, `evaluate_quality_gates()`, `build_evaluation_report()`, `render_markdown_report()`, `write_evaluation_report()`, and `load_and_render_report()`. Raw questions and private source text are excluded from report artifacts.
- `src/studyreg/eval/__main__.py`: CLI commands:
  - `python -m studyreg.eval validate-dataset --dataset-dir <path>`
  - `python -m studyreg.eval runtime-readiness [--output-dir <path>] [--run-id <id>]`
  - `python -m studyreg.eval run-retrieval --dataset-dir <path> [--output-dir <path>] [--run-id <id>] [--role student|program_coordinator|admin]`
  - `python -m studyreg.eval run-qa --dataset-dir <path> [--output-dir <path>] [--run-id <id>] [--role student|program_coordinator|admin]`
  - `python -m studyreg.eval report --run-id <id> [--output-dir <path>]`
- Generated artifacts default to `eval/outputs/<run_id>/`, which is ignored by `.gitignore`.

---

## 3. Acceptance Gates & Metric Status

| Gate | Target | Real-World Status |
| --- | --- | --- |
| Retrieval Recall@5 | `>= 0.88` | **`NOT_RUN`** (synthetic template only; real annotated dataset & local model weights required) |
| Citation Match | `>= 0.92` | **`NOT_RUN`** (synthetic template only; real annotated dataset & local model weights required) |
| Answer Faithfulness | `>= 0.95` | **`NOT_RUN`** (synthetic template only; real annotated dataset & local model weights required) |
| Safe Abstention | `>= 0.95` | **`NOT_RUN`** (synthetic template only; real annotated dataset & local model weights required) |
| Cross-Program Leakage | `== 0.00` | **`NOT_RUN`** for real corpus (fixture isolation verified `0.0` in PostgreSQL integration test) |

---

## 4. Database & Migration Reconciliation

- Read-only `alembic current` confirmed the local PostgreSQL database is at revision `2b01a1b2c3d4 (head)`.
- Reconciled `docs/phase-reports/phase-2b-implementation-report.md` (which previously stated `2b01a1b2c3d4` was unapplied).
- Phase 2C introduces **zero** new database tables, schemas, or migrations.

---

## 5. Safeguards & Constraints Preserved

- `.venv` and `.env` untouched; zero Python or npm packages installed; zero model weights downloaded.
- No staging, commits, or pushes executed during implementation.
- Pre-existing untracked root `.patch`/`.zip`/`.txt` files left untouched.
