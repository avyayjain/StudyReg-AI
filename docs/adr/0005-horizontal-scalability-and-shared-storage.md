# ADR-0005: Phased Horizontal Scalability, Connection Pooling, and Shared Object Storage

- **Status:** Accepted (Phase 1C Revision)
- **Date:** 2026-12-16
- **Related Deliverables:** [SYSTEM_ARCHITECTURE.md](../SYSTEM_ARCHITECTURE.md), [INGESTION_DESIGN.md](../INGESTION_DESIGN.md), [TECH_STACK.md](../TECH_STACK.md), [ROADMAP.md](../ROADMAP.md)

---

## 1. Context

Current implementation uses a single local filesystem adapter (`LocalDocumentStorage`) for PDFs, job scratch, and page previews, relies on per-host OS advisory locks (`SentinelFileLock` on `TEMP_STORAGE_DIR/jobs/{job_id}.lock`), enforces a per-process SQLAlchemy pool cap (`DB_POOL_SIZE + DB_MAX_OVERFLOW <= 10`), and runs inside a single modular monolith codebase.

Scaling StudyReg AI from one developer/pilot host to multiple stateless FastAPI API replicas and independent OCR/Docling worker instances introduces concurrency, connection-exhaustion, shared-file-access, and observability challenges—while workstation constraints prohibit adopting Kubernetes, Kafka, or microservices before measurable scale demands them.

---

## 2. Decision

Adopt a **three-stage scalability roadmap** keeping PostgreSQL as the source of truth and retaining the modular monolith topology:

1. **Stage 1 — Single-Host Modular Monolith (Dev & Pilot Baseline):**
   - 1 FastAPI API process + 1 optional background ingestion worker process sharing `LocalDocumentStorage` and PostgreSQL 15 (`pgvector`), with `NoOpSemanticCache` (or optional single Redis Stack instance), `MAX_WORKERS=2`, `CPU_THREAD_LIMIT=4`.
2. **Stage 2 — Stateless Horizontal API & Independent Worker Replicas (Departmental Scale):**
   - **Stateless FastAPI Scaling:** Zero in-memory session or local preview affinity on API pods; scale FastAPI workers behind Nginx/Traefik with shared Redis Stack for `SemanticCache` and distributed API rate limiting.
   - **Shared Object Storage (`S3DocumentStorage` implementing `DocumentStorage`):**
     - Retain `LocalDocumentStorage` for dev/single-node simplicity.
     - Add an S3-compatible object storage adapter (e.g., MinIO self-hosted in EU or S3-compatible university storage) for immutable source PDFs (`documents/{version_id}/{doc_id}.pdf`) and immutable page preview generations (`pages/{doc_id}/generations/{job_id}/page_{p:04d}.png`), while keeping fast transient OCR scratch (`TEMP_STORAGE_DIR/jobs/{job_id}/`) on worker-local ephemeral disk.
     - **Distributed Worker Exclusion Note:** Cross-host workers cannot share local OS `flock`/`msvcrt` sentinels. In multi-host S3 mode, job claim uniqueness relies exclusively on PostgreSQL `ingestion_jobs` atomic `claim_job` + lease fencing (`func.now()`), `uq_ingestion_jobs_one_active_per_doc`, attempt-scoped `generations/{job_id}/` key prefixes (never overwriting another job's generation), conditional S3 puts (`If-None-Match: *`), and conservative lease-gated garbage collection rather than cross-node file locks.
   - **PgBouncer Connection-Pool Budgeting:** Multiplying processes with `<= 10` connections each exhausts PostgreSQL `max_connections` quickly. Place **PgBouncer (transaction pooling mode)** in front of PostgreSQL 15 while disabling prepared-statement incompatibilities safely in `psycopg` 3 when PgBouncer runs in transaction mode.
   - **Resource & Provider Concurrency Isolation:** Run OCR/Docling inside dedicated worker containers/processes with explicit CPU/RAM cgroup limits (`MAX_WORKERS`, `CPU_THREAD_LIMIT`) so CPU-heavy ingestion never starves FastAPI Q&A event loops; bound outbound `EmbeddingProvider` / `LLMClient` concurrency with `asyncio.Semaphore` + token-bucket rate limits and retries with jittered exponential backoff.
   - **Redis Memory & Eviction:** Dedicated `maxmemory` cap with `volatile-ttl` / `allkeys-lru` eviction policy so cache growth never triggers OOM.
3. **Stage 3 — Institution-Wide HA & Read Scaling (Deferred Until Measured Load Triggers):**
   - PostgreSQL streaming read replica(s) for heavy hybrid retrieval (keeping `ingestion_jobs` and audit writes on primary), partitioned/archived `query_logs` & `security_audit_logs`, pgvector HNSW parameter retuning (`m`, `ef_construction`, iterative `ef_search`), OpenTelemetry metrics/tracing, encrypted automated backups (`pg_basebackup`/WAL + S3 bucket replication), and automated load/soak tests (`k6` / `Locust`).
   - Kubernetes, Kafka, or service splitting are **explicitly deferred** unless measurable telemetry (e.g., multi-node orchestration or sustained >100 RPS) proves Compose/VM scaling insufficient.

---

## 3. Why Needed, Trade-offs & Timing

- **Why needed:** Prevents local disk silos, DB connection exhaustion, and OCR CPU starvation when moving beyond one host, without premature Kubernetes/Kafka complexity.
- **Trade-offs:**
  - *Pros:* Seamless promotion from local filesystem dev to S3-compatible multi-node deployment behind the existing `DocumentStorage` abstraction; clear DB/Redis/CPU guardrails.
  - *Cons:* S3 preview streaming adds small proxy/presigned-URL latency compared to local disk; PgBouncer transaction mode requires careful `psycopg` prepare threshold config (`prepare_threshold=None`).
- **Timing:**
  - *Immediate (Phase 1C):* Document S3 vs. local storage parity contract, PgBouncer/Redis/CPU budgeting, and distributed fencing semantics.
  - *Deferred:* `S3DocumentStorage`, PgBouncer Compose profile, and distributed rate limiter implement in Scalability Stage 2; read replicas and HA clustering wait for Stage 3 triggers.
