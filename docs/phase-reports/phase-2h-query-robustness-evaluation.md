# StudyReg AI — Phase 2H Query Robustness Evaluation

**Branch / Baseline:** `main` at `824a8f0f09ce61e6a397d1fbd66e543c70e332e3`
**Verdict:** **`CONDITIONAL GO`** *(retain NFC + German umlaut normalization; real-world PDF corpus evaluation still pending)*
**Git state:** Nothing staged, committed, or pushed. `.env`, `.venv`, DB schema, migrations, and production `RERANKER_MODEL=BAAI/bge-reranker-v2-m3` untouched.

---

## 1. Repository Inspection & Dataset Methodology
- Existing query tokenization in [scoped_python.py](../../src/studyreg/retrieval/lexical/scoped_python.py) normalized `§ <num>` and `<abbrev>.<num>` but did **not** apply Unicode `NFC` normalization or German umlaut/sharp-s transliteration folding (`ä→ae`, `ö→oe`, `ü→ue`, `ß→ss`).
- Built synthetic **120-question** dataset [query_robustness_synthetic_v1.json](../../eval/benchmarks/query_robustness_synthetic_v1.json) (`6` categories × `20` questions: `clean`, `typo`, `umlaut_compound_abbrev`, `synonym`, `paraphrase_conversational`, `mixed_de_en`) over 10 synthetic DE/EN regulation passages, benchmarked offline with [benchmark_query_robustness_phase2h.py](../../scripts/benchmark_query_robustness_phase2h.py) (`BM25 + intfloat/multilingual-e5-small + RRF k=60`).

---

## 2. Implemented Change
Minimal normalization in `tokenize()` ([scoped_python.py](../../src/studyreg/retrieval/lexical/scoped_python.py)):
1. `unicodedata.normalize("NFC", text)`
2. German transliteration table: `ä→ae`, `ö→oe`, `ü→ue`, `ß→ss`

Preserves original stored/displayed user question, `§14` identifiers, dates (`01.10.2025`), ECTS numbers, and negation (`nicht`, `kein`, `not`, `no`). Zero new dependencies, zero LLM rewriting, zero storage overhead.

---

## 3. Baseline vs. Final Results (120 Queries, Offline CPU-Only)

### Overall (Hybrid BM25 + E5-small + RRF)
| Metric | Baseline | Final | Delta |
| --- | ---: | ---: | ---: |
| `Recall@5` | `0.9750` | `0.9750` | `0.0000` |
| `MRR@10` | `0.7430` | `0.7430` | `0.0000` |
| `nDCG@10` | `0.8064` | `0.8064` | `0.0000` |
| Total benchmark runtime | `3,955.1 ms` | `3,646.7 ms` | `-308.4 ms` |

### By Category (`bm25_only_mrr10` + Hybrid `MRR@10` / `R@5`)
| Category | Count | Hybrid R@5 | Hybrid MRR@10 | BM25 MRR@10 (Base → Final) |
| --- | ---: | ---: | ---: | ---: |
| `clean` | 20 | `1.0000` | `0.6750` | `0.5167 → 0.5167` |
| `mixed_de_en` | 20 | `1.0000` | `0.9750` | `0.9417 → 0.9417` |
| `paraphrase_conversational` | 20 | `0.9500` | `0.5917` | `0.3725 → 0.3725` |
| `synonym` | 20 | `1.0000` | `0.5850` | `0.3667 → 0.3667` |
| `typo` | 20 | `0.9000` | `0.6562` | `0.4917 → 0.4917` |
| `umlaut_compound_abbrev` | 20 | `1.0000` | `0.9750` | **`0.8917 → 0.9250` (`+0.0333`)** |

### By Language (Hybrid)
| Language | Count | R@5 | MRR@10 | nDCG@10 |
| --- | ---: | ---: | ---: | ---: |
| `de` | 50 | `0.9600` | `0.8265` | `0.8689` |
| `en` | 50 | `0.9800` | `0.5667` | `0.6739` |
| `mixed` | 20 | `1.0000` | `0.9750` | `0.9815` |

---

## 4. Limitations & Recommendation
- **Cross-lingual bottleneck:** English queries against predominantly German passages (`8/10`) score `MRR@10 = 0.5667` because BM25 contributes zero overlap; multilingual reranking (`mmarco-mMiniLMv2-L12-H384-v1` or `bge-reranker-v2-m3`) is the appropriate next lever once real HTW/TU PDFs are ingested.
- **No typo spell-correction added:** Synthetic typos without umlaut mismatch require fuzzy matching with risk of altering legal identifiers (`§ 14` vs `§ 15`); deferred until real student query logs justify it.
- **Recommendation:** **`CONDITIONAL GO`** — retain the zero-cost `NFC` + umlaut normalization change (strictly improves BM25 umlaut robustness with zero regression), keep hybrid BM25 + E5 + RRF intact, and re-measure on real official regulations in the next corpus milestone.

---

## 5. Section 13 — Query Optimization & LLM Token-Cost Reduction (`PROMPT_VERSION = "qa-v3"`)

Added [optimizer.py](../../src/studyreg/qa/optimizer.py) (`optimize_query`, `deduplicate_evidence`, `format_compact_context_blocks`) and updated [provider.py](../../src/studyreg/qa/provider.py) to strip 3 redundant UUID attributes per chunk (`source_document_id`, `regulation_id`, `regulation_version_id` are reconstructed from trusted retrieval metadata), tighten `_SYSTEM_PROMPT` while keeping every safety/grounding/abstention/JSON rule, and record aggregate `llm_input_tokens`, `llm_output_tokens`, and `llm_total_tokens` in `studyreg.metrics.metrics`.

### Actual Qwen2.5-1.5B Tokenizer Comparison (120 Queries, 3-Chunk Evidence Bundles)
| Metric | Baseline (`qa-v2`) | Optimized (`qa-v3`) | Reduction |
| --- | ---: | ---: | ---: |
| System prompt tokens | `152` | `89` | **`-41.4%`** |
| Avg evidence context tokens | `623.66` | `271.20` | **`-56.5%`** |
| Avg question tokens | `17.66` | `17.62` | `-0.2%` |
| **Avg total input tokens** | **`805.14`** | **`385.64`** | **`-52.1%`** *(target `>= 15%`)* |
| German avg input tokens | `806.76` | `387.32` | `-52.0%` |
| English avg input tokens | `803.18` | `383.76` | `-52.2%` |
| Mixed avg input tokens | `806.00` | `386.15` | `-52.1%` |

### Live Offline Qwen2.5-1.5B Verification (`qa-v3`)
- `de`: `status="answered"`, `cited_ok=true`, **`14,981.5 ms`** (down from `19,439.3 ms`, `-22.9%`).
- `en`: `status="answered"`, `cited_ok=true`, **`10,615.8 ms`** (down from `12,459.0 ms`, `-14.8%`).
- `unanswerable`: `status="abstained"`, `cited_ok=true`, **`4,698.3 ms`** (down from `18,728.9 ms`, `-74.9%`).
