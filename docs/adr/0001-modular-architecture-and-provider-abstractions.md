# ADR-0001: Modular Architecture and Provider Abstractions (Ports & Adapters)

- **Status:** Accepted (Phase 1C Revision)
- **Date:** 2026-12-16
- **Related Deliverables:** [SYSTEM_ARCHITECTURE.md](../SYSTEM_ARCHITECTURE.md), [TECH_STACK.md](../TECH_STACK.md), [ROADMAP.md](../ROADMAP.md)

---

## 1. Context

StudyReg AI started as a modular monolith targeting single-program study regulations with `EmbeddingProvider` and `LLMClient` protocols (`src/studyreg/providers/`) and a local filesystem storage protocol (`DocumentStorage` in `src/studyreg/storage/base.py`). As the platform evolves into a multi-program, multi-user university system supporting interchangeable AI providers, semantic response caching, OIDC/OAuth2 identity providers, and future horizontal scaling, tight coupling between domain/RAG logic and concrete libraries or infrastructure would make swaps costly and risky.

At the same time, developer workstation constraints (Windows 11, Python 3.11, 16 GB RAM, 2 GB VRAM, CPU-first, 10 GB storage budget) require keeping deployment simple and avoiding microservice overhead or heavy dynamic plugin frameworks.

---

## 2. Decision

Adopt a **modular monolith organized by Clean Architecture / Ports & Adapters**:

1. **Preserve and Extend Existing Protocols:** Keep `EmbeddingProvider` (`src/studyreg/providers/embeddings/base.py`), `LLMClient` (`src/studyreg/providers/llm/base.py`), and `DocumentStorage` (`src/studyreg/storage/base.py`) rather than rewriting them. Extend them incrementally where new cross-cutting contracts (such as `health_check()` or adapter capabilities) are needed.
2. **Explicit Port Boundaries:** Define clean Python `Protocol` interfaces and layered package boundaries for:
   - **Domain Models & Business Rules (`domain/`):** Program applicability resolution, RBAC/membership evaluation, citation `[Cx]` integrity validation, cache scope key construction, regulation version precedence. Pure Python with zero ORM/HTTP/provider dependencies.
   - **Application Use Cases & Orchestration (`services/`):** Transaction boundary ownership, `QueryUseCase`, `UploadOrchestrationService`, `ProgramAdminService`, `AuthService`. Depends only on ports, domain helpers, and repositories.
   - **API Controllers & Schemas (`api/`, `schemas/`):** Thin FastAPI routers and Pydantic v2 DTOs using `Depends()` dependency injection.
   - **Repositories & DB Access (`repositories/`, `db/`):** SQLAlchemy 2.x queries, pgvector/tsvector retrieval, no `commit()` ownership.
   - **External & Infrastructure Ports:**
     - `LLMClient` (`providers/llm/`)
     - `EmbeddingProvider` (`providers/embeddings/`)
     - `SemanticCacheProvider` (`providers/cache/`)
     - `DocumentParserProvider` (`ingestion/parsers/`)
     - `LexicalBM25RetrieverProvider`, `VectorRetrieverProvider`, `RetrieverProvider` (RRF `HybridRetriever`), & `RerankerProvider` (`retrieval/`) — see [ADR-0006](./0006-hybrid-bm25-vector-retrieval-and-reranking.md)
     - `IdentityProvider` & `AuthorizationPolicy` (`security/auth/`)
     - `DocumentStorage` (`storage/`)
3. **Dependency Injection & Factories Without Plugin Frameworks:** Reject `entry_points`-based plugin discovery, dynamic code loading, or DI container frameworks. Concrete adapters are selected purely via centralized `Settings`, instantiated lazily by typed factories (`providers/factory.py`, `storage/factory.py`, and future cache/auth factories), and injected via FastAPI `Depends()` and worker composition roots.
4. **Uniform Cross-Cutting Adapter Guarantees:** Every adapter contract enforces centralized timeouts, bounded retries where idempotent, normalized sanitized errors (never leaking credentials, SQL, or host paths), `health_check()` readiness hooks, and reusable contract test suites that verify every adapter implementation against the same protocol invariants.

---

## 3. Why Needed, Trade-offs & Timing

- **Why needed:** Swapping between `mock`, `local` CPU models, and `eu_api` endpoints—or switching between `NoOpSemanticCache` and `RedisSemanticCache`, `LocalDocumentStorage` and S3-compatible object storage, or PyMuPDF fallback and Docling—must require zero changes in RAG orchestration, domain rules, or API schemas.
- **Trade-offs:**
  - *Pros:* Fast unit testing with deterministic fakes/contract tests, clear GDPR/PII egress boundaries, zero distributed RPC latency, gradual adapter rollout.
  - *Cons:* Slightly more interface boilerplate and explicit adapter translation layers compared to importing libraries directly inside FastAPI routes.
- **Timing:**
  - *Required immediately (Phase 1C docs & Stage 3+):* Enforce these boundaries across upcoming `retrieval/`, `ingestion/`, `services/`, and `providers/` implementations.
  - *Deferred:* `S3DocumentStorage`, `RedisSemanticCache` runtime adapter, external OIDC JWKS adapter, and `DocumentParserProvider` Docling adapter roll out in designated roadmap phases behind these stable ports.

---

## 4. Alternatives Rejected

- **Microservices per capability (Auth, Ingestion, RAG, Cache):** Unnecessary operational, network, and serialization overhead under a 16 GB RAM single-host budget.
- **Dynamic plugin framework (`stevedore` / `importlib.metadata` entry points):** Unneeded complexity for a first-party curated set of adapters; static typed factories give stronger validation and IDE/static-type safety.
