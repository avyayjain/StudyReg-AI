# StudyReg AI — Phase 2F, Stage 2B Evaluation Report

**Milestone:** Phase 2F, Stage 2B — Reranker Evaluation & Retrieval Benchmarking
**Repository:** `https://github.com/avyayjain/StudyReg-AI`
**Branch / Baseline:** `main` at `766ee7b863e2f4c11cb1cdc7fb88d7eb5ac6a443`
**Recommendation:** **`CONDITIONAL GO`** *(keep production `RERANKER_MODEL=BAAI/bge-reranker-v2-m3` unchanged until real official corpus evaluation completes)*

---

## 1. Environment & Models (Strictly Offline)

| Property | Value |
| --- | --- |
| Execution mode | CPU-only, offline (`HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`) |
| Embedding model | `intfloat/multilingual-e5-small` (384-dim, `device="cpu"`) |
| Experimental reranker | `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1` (`device="cpu"`, `batch_size=8`) |
| Reference reranker | `MockCrossEncoderReranker` |
| Production config | **Unchanged** (`RERANKER_PROVIDER="local"`, `RERANKER_MODEL="BAAI/bge-reranker-v2-m3"`) |
| Dataset | [reranker_bilingual_synthetic_v1.json](../../eval/benchmarks/reranker_bilingual_synthetic_v1.json) (`40` queries: `20` DE, `20` EN; `dev=16`, `test=24`; **synthetic, NOT real-world gold**) |
| Benchmark script | [benchmark_reranker_stage2b.py](../../scripts/benchmark_reranker_stage2b.py) |
| Reproducibility | All metrics are recorded inline below; running `python scripts/benchmark_reranker_stage2b.py` regenerates the optional gitignored JSON artifact at `eval/outputs/stage2b-reranker-eval/results.json`. |

Each query uses a fixed **10-passage candidate pool** (1 relevant passage + 9 hard negatives sharing legal vocabulary, differing by section, deadline, attempt count, programme, or superseded edition) with explicit binary relevance judgments and full provenance metadata (`institution_id`, `study_program_id`, `regulation_id`, `regulation_version_id`, `source_document_id`, `page_start`/`page_end`).

---

## 2. Overall Results (40 Queries: 20 DE + 20 EN)

| Strategy | Recall@5 | Recall@10 | Precision@5 | MRR@10 | nDCG@10 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **A. Hybrid BM25 + E5-small + RRF (`k=60`)** | `1.0000` | `1.0000` | `0.2000` | `0.9313` | `0.9489` |
| **B. RRF + `mmarco-mMiniLMv2-L12-H384-v1`** | `1.0000` | `1.0000` | `0.2000` | **`0.9750`** (`+0.0437`) | **`0.9815`** (`+0.0326`) |
| **C. RRF + `MockCrossEncoderReranker`** | `0.9500` | `1.0000` | `0.1900` | `0.8963` | `0.9210` |

*Note:* `Precision@5 = 0.2000` is the mathematical ceiling for 1 relevant passage per query (`1 / 5`).

### Outcome Counts (RRF Baseline → mMARCO)
- **Improved:** `5` queries (`12.5%`)
- **Unchanged:** `33` queries (`82.5%`)
- **Degraded:** `2` queries (`5.0%`)

---

## 3. Subgroup Breakdowns

### By Language
| Strategy | Lang | Count | Recall@5 | MRR@10 | nDCG@10 |
| --- | --- | ---: | ---: | ---: | ---: |
| `rrf_baseline` | `de` | 20 | `1.0000` | `0.9250` | `0.9446` |
| `rrf_mmarco` | `de` | 20 | `1.0000` | **`0.9500`** (`+0.0250`) | **`0.9631`** (`+0.0185`) |
| `rrf_mock` | `de` | 20 | `0.9500` | `0.9071` | `0.9298` |
| `rrf_baseline` | `en` | 20 | `1.0000` | `0.9375` | `0.9531` |
| `rrf_mmarco` | `en` | 20 | `1.0000` | **`1.0000`** (`+0.0625`) | **`1.0000`** (`+0.0469`) |
| `rrf_mock` | `en` | 20 | `0.9500` | `0.8854` | `0.9123` |

### By Evaluation Split
| Strategy | Split | Count | MRR@10 | nDCG@10 |
| --- | --- | ---: | ---: | ---: |
| `rrf_baseline` | `dev` | 16 | `0.9375` | `0.9539` |
| `rrf_mmarco` | `dev` | 16 | **`0.9688`** (`+0.0313`) | **`0.9769`** (`+0.0230`) |
| `rrf_baseline` | `test` | 24 | `0.9271` | `0.9455` |
| `rrf_mmarco` | `test` | 24 | **`0.9792`** (`+0.0521`) | **`0.9846`** (`+0.0391`) |

### By Query Category (`MRR@10`: RRF vs. mMARCO)
| Category | Count | RRF MRR@10 | mMARCO MRR@10 | Delta |
| --- | ---: | ---: | ---: | ---: |
| `admission_eligibility` | 4 | `0.8750` | **`1.0000`** | `+0.1250` |
| `conflicting_outdated` | 6 | `1.0000` | `1.0000` | `0.0000` |
| `credit_recognition` | 4 | `1.0000` | `1.0000` | `0.0000` |
| `examination_attempts` | 6 | `0.9167` | `0.9167` | `0.0000` |
| `module_requirements` | 4 | `0.8750` | **`1.0000`** | `+0.1250` |
| `program_specific` | 6 | `0.7917` | **`1.0000`** | **`+0.2083`** |
| `registration_deadlines` | 6 | `1.0000` | `0.9167` | `-0.0833` |
| `thesis_requirements` | 4 | `1.0000` | `1.0000` | `0.0000` |

### Improved vs. Degraded Cases
- **Improved (5):**
  - `SYN-2B-01-DE` (`examination_attempts`, `dev`): rank `2 → 1` (`+0.50`)
  - `SYN-2B-06-DE` (`admission_eligibility`, `dev`): rank `2 → 1` (`+0.50`)
  - `SYN-2B-14-DE` (`program_specific`, `test`): rank `2 → 1` (`+0.50`)
  - `SYN-2B-30-EN` (`module_requirements`, `test`): rank `2 → 1` (`+0.50`)
  - `SYN-2B-33-EN` (`program_specific`, `test`): rank `4 → 1` (`+0.75`)
- **Degraded (2 — both German, rank `1 → 2`, verified as model ranking errors rather than dataset construction errors):**
  - `SYN-2B-02-DE` (`examination_attempts`, `dev`): *"Wann gilt eine nicht angetretene Prüfung als nicht bestanden?"*
    - Rank 1 (wrong, `score=3.6014`, `rel=False`): `§ 14 Abs. 2` (*Wiederholung einer nicht bestandenen Prüfung...*)
    - Rank 2 (gold, `score=0.4971`, `rel=True`): `§ 13 Abs. 2` (*Erscheint eine angemeldete Person ohne triftigen Grund nicht zur Prüfung...*)
    - Cause: Cross-encoder over-weighted lexical overlap on *"nicht bestandenen Prüfung"*.
  - `SYN-2B-03-DE` (`registration_deadlines`, `test`): *"Bis wann muss man sich von einer schriftlichen Prüfung abmelden?"*
    - Rank 1 (wrong, `score=2.5579`, `rel=False`): `§ 13 Abs. 1` (*Anmeldephase für schriftliche Prüfungen...*)
    - Rank 2 (gold, `score=1.8230`, `rel=True`): `§ 13 Abs. 3` (*Rücktritt ohne Angabe von Gründen... 7 Kalendertage...*)
    - Cause: Cross-encoder confused German *Anmeldephase* (registration) with *abmelden* / *Rücktritt* (withdrawal).

### Dataset Leakage & Judgment Consistency
- `total_cases = 40`, `unique_queries = 40`
- `dev_test_query_overlap = 0`, `dev_test_chunk_overlap = 0`
- `relevant_per_case = [1, 1]`, `candidates_per_case = [10, 10]`

---

## 4. Performance, Memory & Reliability Benchmarks

| Metric | Measured Value |
| --- | --- |
| Device confirmation | `embedding_device="cpu"`, `reranker_device="cpu"` |
| E5-small cold load | `17,477.32 ms` |
| mMARCO cold load | `6,489.60 ms` |
| RSS baseline → after E5 → after mMARCO → peak | `92.18 MB → 1,220.58 MB → 1,997.70 MB → 2,052.19 MB` |
| Warm rerank latency @ `K=5` (10 reps) | median **`110.24 ms`**, p95 **`126.04 ms`** (min `93.86`, max `130.53`) |
| Warm rerank latency @ `K=10` (10 reps) | median **`221.92 ms`**, p95 **`253.74 ms`** (min `211.15`, max `269.48`) |
| Warm rerank latency @ `K=20` (10 reps) | median **`398.50 ms`**, p95 **`575.89 ms`** (min `361.19`, max `637.47`) |

All warm latencies at `K ≤ 20` fit comfortably inside the configured `RERANKER_TIMEOUT_SECONDS = 2.0`.

### Failure & Fallback Verification
Verified via [test_reranker_and_hybrid.py](../../tests/unit/test_reranker_and_hybrid.py) (`15 passed`):
- Missing `sentence_transformers` runtime → RRF fallback (`reranker_error`)
- Model-loading failure (`OSError`) → `LOCAL_RERANKER_MODEL_UNAVAILABLE` + RRF fallback (`reranker_error`)
- Inference failure (`RuntimeError`) → RRF fallback (`reranker_error`)
- Timeout + concurrent worker busy → fail-fast RRF fallback (`reranker_timeout`)
- Empty candidate input → returns `()` without loading model
- Disabled reranker → RRF fallback (`reranker_disabled`) with query-scrubbed warning

---

## 5. Limitations, Quality Gates & Recommendation

- **Limitations:** Synthetic 10-candidate pools yield `Recall@5 = 1.0` for both RRF and mMARCO (ceiling effect). Real multi-document corpora with 50–1,000+ chunks, OCR noise, and cross-lingual `EN → DE` queries are not yet tested. Statistical significance is not claimed (`n = 40` synthetic cases).
- **Real-world Phase 2C/2D quality gates:** `Recall@5 ≥ 0.88`, `Citation Match ≥ 0.92`, `Faithfulness ≥ 0.95`, `Safe Abstention ≥ 0.95`, and `Cross-Program Leakage = 0.00` remain **`NOT_RUN`** on genuine annotated official university regulations.
- **Recommendation: `CONDITIONAL GO`**
  - mMARCO delivers a clear ranking lift on both `dev` (`+0.0313` MRR@10) and held-out `test` (`+0.0521` MRR@10), strong `program_specific` disambiguation (`+0.2083`), `~2.0 GB` peak RSS with both models loaded, and `p95 = 575.89 ms` at `K=20` on CPU.
  - **Do NOT change production `RERANKER_MODEL` yet.** Re-run this comparison on the genuine acquired HTW Berlin / TU Berlin corpus once official PDFs and two-reviewer gold annotations exist, and compare directly against `BAAI/bge-reranker-v2-m3` if disk/latency budgets allow.
