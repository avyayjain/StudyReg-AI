# ADR-0006: Mandatory Hybrid BM25 + Multilingual Vector Retrieval, RRF, and Cross-Encoder Reranking

- **Status:** Accepted (Phase 1C Retrieval Architecture Revision)
- **Date:** 2026-12-16
- **Related Deliverables:** [RAG_PIPELINE_DESIGN.md](../RAG_PIPELINE_DESIGN.md), [SYSTEM_ARCHITECTURE.md](../SYSTEM_ARCHITECTURE.md), [TECH_STACK.md](../TECH_STACK.md), [REQUIREMENTS.md](../REQUIREMENTS.md), [ROADMAP.md](../ROADMAP.md)

---

## 1. Context

University study and examination regulations mix exact legal identifiers (`§ 14 Abs. 2`, *PO 2022*, module numbers `M-104`, German compound nouns such as *Wiederholungsprüfung* / *Anerkennungsverfahren*) with conceptual or cross-lingual English student questions (*"How many times can I retake an exam?"*). Neither lexical search alone nor dense embeddings alone handles both failure modes reliably:

- Dense vector search (`intfloat/multilingual-e5-small` + `pgvector`) handles semantic paraphrasing and English-to-German cross-lingual queries well, but can under-rank exact section citations, alphanumeric module codes, or rare domain compounds.
- Lexical BM25 search excels at exact identifiers, rare regulatory terms, and legal compound words, while missing purely synonymous or cross-lingual paraphrases.

Earlier Phase 1C drafts sketched `pgvector` paired with generic PostgreSQL `tsvector` + GIN ranking and a default heuristic legal reranker. Standardizing StudyReg AI's retrieval architecture requires:

1. Elevating **BM25 + Multilingual Vector + Reciprocal Rank Fusion (RRF) + Multilingual Cross-Encoder Reranking** to the **mandatory standard retrieval pipeline**.
2. Explicitly distinguishing true **BM25** (with TF saturation $k_1$, document-length normalization $b$, and IDF) from PostgreSQL's native `ts_rank` / `ts_rank_cd` functions.
3. Selecting the BM25 implementation carefully against StudyReg AI's real environment constraints: **PostgreSQL 15**, **Windows 11 local development + Linux/Docker deployment**, **German and English tokenization**, **open-source licensing**, **16 GB RAM / 2 GB VRAM / 10 GB disk budget**, and **retrieval quality**.

---

## 2. Decision

### 2.1 Mandatory Five-Stage Hybrid Retrieval Pipeline

All non-cache-hit Q&A queries execute the following five stages inside the retrieval pipeline:

1. **BM25 Lexical Retrieval (`LexicalBM25RetrieverProvider`):** Independent, replaceable port producing top `BM25_TOP_K` lexical candidates using true BM25 scoring across German and English queries/documents.
2. **Multilingual Vector Similarity Retrieval (`VectorRetrieverProvider`):** Independent, replaceable port reusing the single precomputed query vector from `EmbeddingProvider.embed_query()` (`intfloat/multilingual-e5-small`, `384` dims) to retrieve top `VECTOR_TOP_K` candidates via `pgvector` cosine distance.
3. **Reciprocal Rank Fusion (`RRF`):** Combines independent candidate rankings via rank-based fusion:
   $$\text{RRF}(d) = \sum_{r \in \{\text{BM25}, \text{Vector}\}} \frac{1}{k + \text{rank}_r(d)}$$
   with configurable smoothing constant `RRF_K` (default `60`). Raw BM25 and cosine similarity scores operate on incompatible scales and **must never be naively summed**.
4. **Multilingual Cross-Encoder Reranking (`RerankerProvider`):** Re-scores the top `RERANK_CANDIDATE_LIMIT` fused candidates jointly across German and English `(query, chunk_text)` pairs behind a replaceable `RerankerProvider` protocol.
5. **Evidence Selection & Provenance Preservation:** Selects top `FINAL_CONTEXT_TOP_K` strongest evidence chunks for LLM synthesis (`<regulation_context>`), preserving full source provenance (`regulation_id`, `regulation_version_id`, `source_document_id`, `page_start`..`page_end`, `section_id`, `section_path`, `ChunkElement` links to `Paragraph` / `DocumentTable`, `extraction_methods`, and `page_preview_available`).

### 2.2 Strict Cross-Cutting Invariants

- **Mandatory Pre-Filtering on Every Path:** Both the BM25 path and the vector path **must** apply `study_program_id`, `institution_id`, explicit or current `RegulationVersion` (`rv.id` or `rv.is_current = TRUE`), `Regulation.visibility`, `AuthorizationPolicy` caller entitlements, and `SourceDocument` eligibility (`completed`/`partial` or `degraded` with `active_ingestion_job_id IS NOT NULL`) **before** returning candidate chunks. Cross-program or unauthorized chunks must never enter fusion or reranking.
- **Immutability Under Reranking:** `RerankerProvider` may compute relevance scores, reorder candidates, and trim to `FINAL_CONTEXT_TOP_K`, and **must never** modify `Chunk.content`, verbatim `Paragraph.text`, `DocumentTable.markdown_text`, page numbers, section paths, or citation metadata.
- **Explicit Fallback Policy (No Silent Vector-Only Degradation):** If `RerankerProvider` is unavailable, disabled, or exceeds its latency timeout/error budget, the pipeline emits sanitized warning telemetry and falls back deterministically to the **RRF-fused candidate rankings** (top `FINAL_CONTEXT_TOP_K`). Silent fallback to vector-only retrieval is **forbidden**.
- **Configurable Limits:** Expose explicit typed settings for `BM25_TOP_K`, `VECTOR_TOP_K`, `RRF_K`, `RERANK_CANDIDATE_LIMIT`, `FINAL_CONTEXT_TOP_K`, and `RERANKER_TIMEOUT_SECONDS`.
- **Modular Monolith Initially:** Keep PostgreSQL 15 + `pgvector` inside the FastAPI modular monolith without introducing external Elasticsearch/OpenSearch/Qdrant clusters.

### 2.3 BM25 Implementation Evaluation & Selection

Standard PostgreSQL `ts_rank` and `ts_rank_cd` over `tsvector` + GIN indexes use term-frequency/cover-density heuristics without Okapi BM25 term-frequency saturation or corpus-wide IDF length normalization. Documentation and code **must never describe `ts_rank` or `ts_rank_cd` as BM25**.

| Criterion | PostgreSQL `tsvector` + `ts_rank_cd` | ParadeDB `pg_search` (Tantivy in PostgreSQL) | Scoped Application BM25 Adapter (e.g., `bm25s` over PG Pre-Filtered Scope) |
| :--- | :--- | :--- | :--- |
| **True BM25 Scoring** | **No** (not BM25) | **Yes** (`paradedb.score()`, full Tantivy BM25) | **Yes** (exact Okapi BM25 $k_1, b$, scoped IDF) |
| **PostgreSQL 15 Compat.** | Native | Compatible (`PG 15+` on Linux/macOS) | Fully compatible (`PG 15` SQL pre-filter query) |
| **Windows 11 Dev Support** | Native | **No native Windows build** (`pgrx` restriction; requires Linux Docker `paradedb/paradedb`) | **Native Windows 11 + Linux** (pure wheel/Cython/NumPy, no PG server extension compilation) |
| **DE & EN Tokenization** | `german` / `english` dicts | Tantivy `unicode_words` + Snowball `german`/`english` stemmers; custom `pdb` tokenizers | Configurable DE/EN Snowball stemming + regex tokenization preserving `§`, numbers, module IDs |
| **SQL Pushdown & ACID** | Native PG transactions | Native PG MVCC/WAL (`USING paradedb` pushes program/visibility filters into index scan) | SQL `WHERE` fetches/validates authorized scope cleanly; in-memory index keyed & invalidated via committed `(program_id, effective_corpus_fingerprint)` |
| **Licensing** | PostgreSQL License (Permissive) | **AGPL-3.0** Community (network-service source disclosure obligations) / Commercial Enterprise | **MIT / Apache-2.0** (Permissive; zero copyleft propagation) |
| **Resource Footprint** | Low | Moderate (Tantivy segments + Rust backend inside Postgres shared memory) | Low at university corpus scale (`<= 250k` chunks; scoped per active program & lazy-loaded with bounded LRU) |

**Architectural Decision:**

1. Isolate lexical BM25 retrieval behind `LexicalBM25RetrieverProvider` so swapping engines requires zero changes in `HybridRetriever`, RRF, reranking, or RAG orchestration.
2. Adopt **Scoped Application BM25 (`ScopedPythonBM25Retriever`)** as the **cross-platform, permissive-license baseline** compatible with both native **Windows 11 + PostgreSQL 15** development and Linux deployments without custom PostgreSQL server extensions or AGPL-3.0 obligations. Scoped indexes partition strictly by `(study_program_id, institution_id, version_scope, language, effective_corpus_fingerprint)` from pre-filtered PostgreSQL chunks and invalidate immediately on PostgreSQL `corpus_fingerprint` commit.
3. Evaluate **ParadeDB `pg_search`** (running in Linux Docker `paradedb/paradedb` on PostgreSQL 15) as a **benchmark-gated PostgreSQL-native Linux/Docker alternative** during the Phase 1E retrieval gate. Adopting `pg_search` for production requires: (a) measurable latency/RAM or quality advantage over scoped BM25 in the benchmark, (b) switching Windows local DB workflows to the Docker Postgres image, and (c) explicit institutional legal approval for **AGPL-3.0** terms.
4. Keep native PostgreSQL `tsvector` + GIN (`ts_rank_cd`) strictly labeled as a **non-BM25 lexical comparison baseline** (or boolean SQL helper), never as BM25.

### 2.4 Multilingual Cross-Encoder & Four-System Evaluation Gate

Candidate multilingual cross-encoders (e.g., CPU-quantized `BAAI/bge-reranker-v2-m3` or lightweight multilingual MiniLM/DeBERTa cross-encoders fitting `16 GB RAM`, `2 GB VRAM` CPU-first, and `10 GB` disk alongside `intfloat/multilingual-e5-small`) must pass the Phase 1E reproducible benchmark comparing **all four configurations** on a bilingual DE/EN study-regulation evaluation dataset:

1. **BM25 only**
2. **Vector only**
3. **Hybrid RRF** (`BM25 + Vector`)
4. **Hybrid RRF + Multilingual Cross-Encoder Reranker**

Required evaluation metrics: **Recall@K**, **Precision@K**, **MRR**, **nDCG@K**, **p50/p95 query latency**, and **peak RAM / VRAM / disk footprint**.

---

## 3. Why Needed, Trade-offs & Timing

- **Why needed:** Prevents silent quality failures on legal identifiers (`§`), German compound terms, and cross-lingual student questions while avoiding incompatible Windows extension assumptions or undocumented AGPL-3.0 license surprises.
- **Trade-offs:**
  - *Pros:* Modular independent ports; safe RRF rank fusion; multilingual cross-encoder precision on subtle legal qualifiers; resilient RRF fallback; honest cross-platform PostgreSQL 15 / Windows 11 / licensing posture.
  - *Cons:* Two-stage retrieval + cross-encoder reranking adds CPU compute budget (`<= 400–800 ms` target for 20–40 candidates on CPU) and adds memory budget scrutiny inside 16 GB RAM.
- **Timing:**
  - *Immediate (Phase 1C Documentation Revision):* Align `RAG_PIPELINE_DESIGN.md`, `SYSTEM_ARCHITECTURE.md`, `TECH_STACK.md`, `ROADMAP.md`, `REQUIREMENTS.md`, and ADRs without adding code, migrations, or dependencies yet.
  - *Deferred to Phase 1E:* Implement `LexicalBM25RetrieverProvider`, `VectorRetrieverProvider`, `HybridRetriever` (`RetrieverProvider`), `RerankerProvider`, and execute the 4-configuration retrieval benchmark gate cleanly after Phase 1D-B/C/D complete.

---

## 4. Alternatives Rejected

- **Adding raw BM25 scores and cosine similarity scores linearly:** Rejected because unbound BM25 TF-IDF scores and bounded `[-1, 1]` cosine scores have incompatible distributions; RRF rank fusion is scale-invariant.
- **Labeling PostgreSQL `ts_rank` / `ts_rank_cd` as BM25:** Rejected as technically inaccurate.
- **Silently falling back to vector-only retrieval when reranking fails:** Rejected because legal identifier (`§`, module code) recall drops severely when BM25 + RRF rankings are discarded.
- **Mandating ParadeDB `pg_search` immediately across all environments:** Rejected without Docker/AGPL-3.0 governance approval because `pg_search` lacks native Windows support for local PostgreSQL 15 setups.
