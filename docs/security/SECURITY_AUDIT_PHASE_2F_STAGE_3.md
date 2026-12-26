# StudyReg AI — Pre-Push Security, Vulnerability & Reliability Audit (Phase 2F Stage 3)

**Branch / Baseline:** `main` at `2e64abb847a2a7819cdaa2302da92ac224b5ba52`
**Release-Readiness Verdict:** **`CONDITIONAL PASS`** *(zero known Critical/High release blockers remaining after the `get_qa_service` fix; remaining Low/Medium items are documented below and do not block the local single-user Stage 3 push)*
**Git state:** Original 6 Stage 3 files remain staged; zero additional files staged, committed, or pushed.

---

## 1. Executive Summary

Full-repository security and reliability audit covering secrets, JWT authentication/authorization, SQL-side retrieval isolation, RAG prompt-injection and grounding, local Qwen2.5-1.5B integration, caching, PDF ingestion, FastAPI error handling, React frontend XSS/storage, and Python/npm dependencies.

- **1 High reliability/DoS vulnerability found and fixed:** `get_qa_service()` ([qa.py](../../src/studyreg/api/routes/qa.py)) constructed new embedding, reranker, and LLM instances (plus `ThreadPoolExecutor`s) on every request when `app.state.qa_service` was unset. Fixed with thread-safe lazy caching on `request.app.state.qa_service` + regression test.
- **0 secrets exposed** across 365 tracked files.
- **0 production npm vulnerabilities** (`npm audit --omit=dev`).
- **0 SQL injection, command injection, unsafe deserialization, or frontend XSS hits.**

---

## 2. Findings by Severity

| ID | Severity | Component | Finding | Status |
| --- | --- | --- | --- | --- |
| **SEC-01** | **High** | `src/studyreg/api/routes/qa.py` (`get_qa_service`) | Per-request instantiation of `EmbeddingProvider`, `HybridRetriever`, and `LlamaCppLLMClient` + `ThreadPoolExecutor` leak when `app.state.qa_service` is unset. Under repeated/concurrent requests with local models, causes multi-GB duplicate RAM allocation (OOM/DoS). | **Fixed** (locked lazy cache on `request.app.state.qa_service` + regression test `test_get_qa_service_caches_singleton_per_app_instance`) |
| **SEC-02** | **Medium** | `src/studyreg/providers/llm/local.py` + `LLMAnswerGenerationProvider` | On the unanswerable Stage 3 smoke prompt, Qwen2.5-1.5B emitted JSON failing strict schema validation (`MALFORMED_QA_OUTPUT`). Safe abstention blocks any ungrounded output; zero leakage. | **Documented** (follow-up: tighten JSON grammar/prompt for `abstention_reason`) |
| **SEC-03** | **Low** | FastAPI app (`src/studyreg/api/main.py`) | Security response headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`) not set at FastAPI layer (typically handled by reverse proxy). | **Documented** (add at proxy or middleware before public deployment) |
| **SEC-04** | **Low** | `POST /api/v1/programs/{program_id}/qa` | No per-user/IP rate limiting on CPU-heavy local Q&A endpoint. | **Documented** (acceptable for single-user local pilot; required before multi-user deployment) |
| **SEC-05** | **Informational** | Answer cache | No semantic response cache enabled (`NoOpSemanticCache` / deferred). Zero cross-scope cache leakage surface exists today. | **Informational** |

---

## 3. Domain Audit Results

- **Secrets & credentials:** `git ls-files` confirmed zero tracked `.env`, `.pem`, `.key`, `.pfx`, `.p12`, credential, or `.gguf` files. Regex scan of 365 tracked files returned `0` hits (`aws_key`, `private_key`, `github_token`, `openai_key`, `slack_token`, `hf_token`).
- **Authentication & authorization:** `src/studyreg/security/auth_providers.py` enforces strict asymmetric algorithm allowlist (`RS256/384/512`, `ES256/384`, `PS256/384`), `iss`/`aud`/`exp`/`nbf` checks (`MAX_CLOCK_SKEW_SECONDS = 60`), and bearer size cap (`16384` bytes). `qa.py` and `citations.py` enforce `AuthorizationPolicy.require_program_access()`, active institution/program checks, same-institution `ProgramRegulationApplicability`, and `require_visibility_access()` before returning data.
- **RAG & local LLM boundary:** `EvidenceContextBuilder` strips delimiter spoofing tags (`</regulation_context>`, `<|im_start|>`, etc.), strips instruction-spoofing lines, bounds total/chunk chars, and detects numeric rule contradictions. `QuestionAnsweringService` verifies every returned `cited_chunk_id` against retrieved `EvidenceItem`s and abstains safely on unknown/missing citations or malformed output. `LlamaCppLLMClient` enforces `n_gpu_layers=0`, single-instance `_model_lock`, non-blocking `_inflight_gate`, bounded timeout, and zero prompt logging.
- **API & database:** FastAPI disables `/docs`/`/redoc`/`/openapi.json` in production, returns sanitized 4xx/5xx error messages, and installs `PIISafeLoggingFilter`. Raw SQL scan found only constant `server_default=text(f"'{EMPTY_CORPUS_FINGERPRINT}'")` defaults (zero user-input SQL interpolation). Zero `eval`/`exec`/`pickle`/`yaml.load`/`shell=True` hits.
- **Frontend:** `AuthContext.tsx` stores bearer token in `sessionStorage` (not `localStorage`) and clears on `401`/`403`. Scan for `dangerouslySetInnerHTML`, `innerHTML`, `eval(`, `new Function`, `localStorage`, and `window.open` returned `0` hits.
- **Dependencies:** `pip check` reported `No broken requirements found.`; `npm audit --omit=dev --prefix frontend` reported `found 0 vulnerabilities`.

---

## 4. Validation Results

| Check | Result | Exit |
| --- | --- | --- |
| `pytest tests/unit/test_qa_service_and_api.py -q` (post-fix) | **`8 passed in 5.38s`** (includes new `test_get_qa_service_caches_singleton_per_app_instance`) | `0` |
| `pytest tests/unit/ -q` (started pre-`SecretStr` import fix) | `1 failed, 567 passed, 1 warning in 91.49s` (single failure was the `NameError` fixed immediately afterward and verified in the `8 passed` rerun above) | `1` |
| `pytest tests/integration/ -q` | **`59 passed in 40.06s`** | `0` |
| `ruff check src tests` | `All checks passed!` | `0` |
| `ruff format --check src tests` | `240 files already formatted` | `0` |
| `pip check` | `No broken requirements found.` | `0` |
| `alembic check` | `No new upgrade operations detected.` | `0` |
| `npm --prefix frontend test -- --run` | **`7 passed (7), 21 passed (21)`** | `0` |
| `npm --prefix frontend run typecheck` | Passed | `0` |
| `npm --prefix frontend run lint` | `0 errors, 1 warning` (pre-existing `AuthContext.tsx` fast-refresh warning) | `0` |
| `npm --prefix frontend run build` | Passed (`58 modules`) | `0` |
| `npm audit --omit=dev --prefix frontend` | `found 0 vulnerabilities` | `0` |
| `git diff --check` | Clean | `0` |

---

## 5. What Was Not Tested
- `pip-audit` is not installed in `.venv` (not installed per audit constraints).
- Real-world official HTW/TU PDF corpus adversarial testing (PDFs not yet acquired).
- Full Git history secret scanning beyond current tracked files.
- Public internet load/penetration testing and reverse-proxy TLS/security header configuration.
- Automated `pytest` run against a live multi-user concurrent Qwen2.5-1.5B workload.

---

## 6. Safeguards Confirmed
- `.env`, `.venv`, database schema, Alembic migrations, and production `RERANKER_MODEL=BAAI/bge-reranker-v2-m3` remain **unchanged**.
- Pre-existing 6 staged Stage 3 files remain staged untouched; new audit edits (`src/studyreg/api/routes/qa.py`, `tests/unit/test_qa_service_and_api.py`, and this report) remain **unstaged**.
- Nothing committed or pushed.
