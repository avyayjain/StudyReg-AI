# StudyReg AI — Phase 2F, Stage 3 Report (Local LLM Integration)

**Milestone:** Phase 2F, Stage 3 — Local LLM Integration & End-to-End RAG Validation
**Repository:** `https://github.com/avyayjain/StudyReg-AI`
**Branch / Baseline:** `main` at `2e64abb847a2a7819cdaa2302da92ac224b5ba52`
**Status:** Local CPU-only LLM adapter implemented, verified offline with all three real models loaded simultaneously. Zero `.env`, DB schema, migration, or production `RERANKER_MODEL` changes. Nothing staged, committed, or pushed.

---

## 1. Selected Runtime & Model

| Item | Value |
| --- | --- |
| Runtime packages | `llama-cpp-python==0.3.19` (MIT, prebuilt `cp311-win_amd64` CPU wheel, `4.5 MB`), `diskcache==5.6.4` (`45.6 kB`) |
| Model repository | `Qwen/Qwen2.5-1.5B-Instruct-GGUF` (**Apache-2.0**) |
| Exact file | `models/qwen2.5-1.5b-instruct-q4_k_m.gguf` (gitignored) |
| Byte size | `1,117,320,736` bytes (`1,065.56 MB` / `~1.04 GB`) |
| SHA-256 | `6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e` |
| Execution mode | CPU-only (`n_gpu_layers=0`, `n_ctx=4096`, `n_threads=4`), offline |
| Existing models preserved | `intfloat/multilingual-e5-small`, `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1` (prod `RERANKER_MODEL` unchanged at `BAAI/bge-reranker-v2-m3`) |

---

## 2. Architecture Integration

- Added [local.py](../../src/studyreg/providers/llm/local.py) (`LlamaCppLLMClient`) conforming to existing `LLMClient` protocol:
  - Lazy model loading behind `_model_lock` (single instance, zero import-time load).
  - Bounded non-blocking `_inflight_gate` + `ThreadPoolExecutor(max_workers=1)` matching `LocalCrossEncoderReranker`.
  - Enforces CPU-only (`n_gpu_layers=0`), deterministic temperature, bounded context/max tokens, and safe error normalization (`LOCAL_LLM_MODEL_UNAVAILABLE`, `LOCAL_LLM_RUNTIME_UNAVAILABLE`, `LOCAL_LLM_MODEL_LOAD_FAILED`, `LOCAL_LLM_INFERENCE_FAILED`, `LOCAL_LLM_TIMEOUT`, `LOCAL_LLM_WORKER_BUSY`).
  - Applies llama.cpp grammar-constrained `response_format={"type": "json_object"}` when `request.system_prompt` requests `"strict JSON"`, fixing small-model YAML-like output without weakening `LLMAnswerGenerationProvider` validators.
  - Zero prompts, private documents, or secrets logged.
- Exported `LlamaCppLLMClient` in `src/studyreg/providers/llm/__init__.py` and `src/studyreg/providers/__init__.py`.
- Wired `LLM_PROVIDER == "local"` in [factory.py](../../src/studyreg/providers/factory.py) to return `LlamaCppLLMClient(model_path=model_id, n_threads=cfg.CPU_THREAD_LIMIT)`.

---

## 3. Offline 3-Model End-to-End Test & Benchmarks

All three real models (`intfloat/multilingual-e5-small`, `mmarco-mMiniLMv2-L12-H384-v1`, `qwen2.5-1.5b-instruct-q4_k_m.gguf`) loaded simultaneously with `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`:

| Case | Outcome | Citation Match | Elapsed (ms) | Notes |
| --- | --- | --- | ---: | --- |
| German answered (`de_answered`) | `status="answered"`: *"Jede nicht bestandene Modulprüfung darf höchstens zweimal wiederholt werden."* | `True` (1/1 exact UUID) | `19,439.3` | Grounded DE response |
| English answered (`en_answered`) | `status="answered"`: *"30 ECTS credits"* | `True` (1/1 exact UUID) | `12,459.0` | Grounded EN response |
| Unanswerable (`unanswerable`) | `MALFORMED_QA_OUTPUT` | N/A | `7,667.1` | Converted to safe abstention (`abstained=True`, `citations=[]`) by `QuestionAnsweringService` |

### Performance & Resource Consumption
| Metric | Measured Value |
| --- | --- |
| Raw CPU throughput | **`15.13 tok/s`** (`28` completion tokens in `1,850.8 ms`) |
| Cold loads | E5 `13,537.2 ms`, mMARCO `3,304.5 ms`, Qwen2.5-1.5B `2,036.9 ms` |
| Process RSS (baseline → E5 → mMARCO → Qwen → peak) | `90.25 MB → 1,224.22 MB → 2,001.48 MB → 3,369.14 MB →` **`3,775.62 MB`** (`~3.69 GB` of `16 GB` RAM) |
| HuggingFace cache (`E5` + `mMARCO`) | `970.49 MB` |
| `./models` (`Qwen2.5-1.5B-Q4_K_M`) | `1,065.56 MB` |
| `.venv` (all Python deps incl. CPU `torch` + `llama-cpp-python`) | `1,267.22 MB` |
| **Total AI storage** | **`3.23 GB`** (`~6.77 GB` headroom under `10 GB` limit) |
| `C:` free space | **`74.78 GB`** (well above `5 GB` reserve) |

---

## 4. Limitations & Rollback
- **Unanswerable JSON edge case:** On the unanswerable prompt, Qwen2.5-1.5B emitted JSON failing strict schema validation (`MALFORMED_QA_OUTPUT`). `QuestionAnsweringService` abstains safely, so zero ungrounded answers leak, though tightening the prompt/JSON schema for `abstention_reason` is a clear follow-up.
- **Latency:** Grammar-constrained JSON QA takes `~12–19 s` on CPU (4 threads); raw short completion runs at `15.13 tok/s`.
- **Real-world gates:** Phase 2C/2D/2E quality gates remain **`NOT_RUN`** until official HTW/TU PDFs and two-reviewer gold annotations are acquired.
- **Rollback:** `pip uninstall -y llama-cpp-python diskcache`, delete `models/qwen2.5-1.5b-instruct-q4_k_m.gguf`, revert adapter files. Zero DB changes to unwind.
