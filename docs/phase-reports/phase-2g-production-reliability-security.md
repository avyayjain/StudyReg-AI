# StudyReg AI — Phase 2G Report (Production Reliability & Security)

**Branch / Baseline:** `main` at `fc9d62259b5c7cb408784efcb131e1a2fe22a07e`
**Verdict:** **`PASS`** *(for controlled single-instance pilot; distributed multi-replica limitations documented below)*
**Git state:** Nothing staged, committed, or pushed. `.env`, DB schema, migrations, and production `RERANKER_MODEL=BAAI/bge-reranker-v2-m3` untouched.

---

## 1. Initial Gap Analysis & Changes Implemented

| Area | Finding | Change Implemented |
| --- | --- | --- |
| **SEC-03 — Security headers** | FastAPI responses lacked security headers. | Added HTTP middleware in [main.py](../../src/studyreg/api/main.py) setting `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy: camera=(), microphone=(), geolocation=()`, `Content-Security-Policy: default-src 'self'; frame-ancestors 'none'`, and `Strict-Transport-Security` only when `APP_ENV == "production"` and `scheme == "https"`. |
| **SEC-04 — Rate limiting** | No rate limiting on CPU-heavy Q&A endpoint. | Added [rate_limit.py](../../src/studyreg/api/rate_limit.py) (`InMemoryRateLimiter`: fixed-window, bounded LRU `max_keys=4096`, `429` + `Retry-After`). Keys by authenticated `user_id` or direct socket IP (`request.client.host`), never trusting spoofed `X-Forwarded-For`. Wired into `POST /api/v1/programs/{program_id}/qa` (`60 req / 60 s`). Single-instance only (documented). |
| **Exact answer cache** | No post-retrieval exact answer cache existed. | Added [cache.py](../../src/studyreg/qa/cache.py) (`ExactAnswerCache`: LRU `max_entries=256`, `ttl_seconds=86400`, SHA-256 key binding normalized question, language, institution/program, version, `effective_on`, evidence chunk IDs + content hashes, `PROMPT_VERSION`, provider/model). Strictly runs **after** auth and retrieval, validates citations against current evidence, never caches abstentions/errors, and fails open on cache errors. Wired into [service.py](../../src/studyreg/qa/service.py) and [qa.py](../../src/studyreg/api/routes/qa.py). |
| **SEC-02 — Qwen JSON reliability** | Qwen2.5-1.5B emitted `MALFORMED_QA_OUTPUT` on unanswerable smoke prompt. | Updated `_SYSTEM_PROMPT` in [provider.py](../../src/studyreg/qa/provider.py) (`PROMPT_VERSION = "qa-v2"`) with explicit abstention JSON example, and added bounded `max_malformed_retries=1` on `MALFORMED_QA_OUTPUT` (never bypasses grounding/citation validation). |
| **Observability** | No lightweight in-process counters. | Added leaf module [metrics.py](../../src/studyreg/metrics.py) (`OperationalMetrics`, zero external deps, zero PII/prompt logging) tracking `http_requests`, `http_errors`, `rate_limit_rejections`, `qa_cache_hits`, `qa_cache_misses`, `qa_malformed_outputs`, `qa_abstentions`. |

*Note:* During testing, placing `metrics.py` under `studyreg.api` triggered a circular import (`qa.service -> api.metrics -> api.__init__ -> api.routes.qa -> qa`). Moving it to leaf module `src/studyreg/metrics.py` resolved it cleanly.

---

## 2. Live Benchmarks & SEC-02 Proof (Offline, CPU-Only)

| Check | Before Phase 2G | After Phase 2G |
| --- | --- | --- |
| Qwen2.5-1.5B unanswerable prompt (`"What is the cafeteria pizza price on Fridays?"`) | `MALFORMED_QA_OUTPUT` (`7,667.1 ms`) | **`ok: true`, `status: "abstained"`, `abstention_reason: "insufficient_evidence"`, `cited_count: 0`** (`18,728.9 ms`) |
| Exact answer cache hit latency (1,000 lookups) | N/A | **`3.16 µs` avg** (`0.003 ms`) on LLM step; live retrieval still runs per request |

*Reminder:* Exact answer caching eliminates redundant LLM generation only; it does **not** eliminate SQL-scoped retrieval costs.

---

## 3. Remaining Risks & Deferred Work
- **Single-instance scope:** `InMemoryRateLimiter` and `ExactAnswerCache` are process-local (acceptable for single-instance local pilot; Redis/shared store deferred for multi-replica deployment).
- **Real-world corpus evaluation:** Official HTW/TU PDFs and two-reviewer gold annotations remain pending (`Phase 2D/2E`).
- **`pip-audit` & Git history scan:** Deferred (not installed / out of scope).
