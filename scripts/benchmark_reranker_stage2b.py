"""Offline Phase 2F Stage 2B benchmark: RRF vs mMARCO vs MockCrossEncoderReranker.

Strictly offline: uses only cached local weights (HF_HUB_OFFLINE=1, TRANSFORMERS_OFFLINE=1)
and never modifies production config, .env, or PostgreSQL.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

from studyreg.eval.metrics import (
    mean_reciprocal_rank,
    ndcg_at_k,
    percentile,
    precision_at_k,
    recall_at_k,
)
from studyreg.eval.resources import measure_process_rss_mb
from studyreg.providers.embeddings.local import LocalEmbeddingProvider
from studyreg.retrieval.rerank.local import LocalCrossEncoderReranker
from studyreg.retrieval.rerank.mock import MockCrossEncoderReranker
from studyreg.retrieval.rrf import reciprocal_rank_fusion
from studyreg.retrieval.schemas import HybridCandidate, RetrievalCandidate

_TOKEN_RE = re.compile(r"(?u)[A-Za-zÀ-ÖØ-öø-ÿ0-9§]+")


def _tokenize(text: str) -> list[str]:
    return [tok.lower() for tok in _TOKEN_RE.findall(text)]


def _bm25_scores(query: str, docs: list[str], *, k1: float = 1.5, b: float = 0.75) -> list[float]:
    tok_docs = [_tokenize(d) for d in docs]
    q_toks = _tokenize(query)
    n_docs = len(tok_docs)
    if n_docs == 0 or not q_toks:
        return [0.0] * n_docs
    avgdl = sum(len(d) for d in tok_docs) / n_docs
    df: Counter[str] = Counter()
    for d in tok_docs:
        for tok in set(d):
            df[tok] += 1
    scores: list[float] = []
    for d in tok_docs:
        tf = Counter(d)
        dl = len(d)
        s = 0.0
        for tok in q_toks:
            freq = tf.get(tok, 0)
            if freq == 0:
                continue
            idf = math.log((n_docs - df[tok] + 0.5) / (df[tok] + 0.5) + 1.0)
            denom = freq + k1 * (1.0 - b + b * (dl / max(avgdl, 1e-9)))
            s += idf * ((freq * (k1 + 1.0)) / denom)
        scores.append(s)
    return scores


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _rank_candidates(
    cands: list[dict[str, Any]],
    scores: list[float],
    *,
    provider: str,
    model_name: str | None = None,
) -> tuple[RetrievalCandidate, ...]:
    ordered = sorted(
        zip(cands, scores, strict=True),
        key=lambda item: (-item[1], str(item[0]["chunk_id"])),
    )
    return tuple(
        RetrievalCandidate(
            chunk_id=uuid.UUID(c["chunk_id"]),
            source_document_id=uuid.UUID(c["source_document_id"]),
            regulation_id=uuid.UUID(c["regulation_id"]),
            regulation_version_id=uuid.UUID(c["regulation_version_id"]),
            institution_id=uuid.UUID(c["institution_id"]),
            study_program_id=uuid.UUID(c["study_program_id"]),
            section_id=None,
            content=c["text"],
            language=c["language"],
            page_start=int(c["page_start"]),
            page_end=int(c["page_end"]),
            score=float(score),
            rank=rank,
            provider=provider,
            model_name=model_name,
        )
        for rank, (c, score) in enumerate(ordered, start=1)
    )


def _summarize(rows: list[dict[str, Any]]) -> dict[str, float]:
    n = len(rows)
    if n == 0:
        return {}
    keys = ("recall_at_5", "recall_at_10", "precision_at_5", "mrr_at_10", "ndcg_at_10")
    out: dict[str, Any] = {"count": n}
    for k in keys:
        out[k] = round(sum(r[k] for r in rows) / n, 4)
    return out


def _eval_ranked(ranked_ids: list[str], relevant_ids: set[str]) -> dict[str, float]:
    return {
        "recall_at_5": recall_at_k(ranked_ids, relevant_ids, 5),
        "recall_at_10": recall_at_k(ranked_ids, relevant_ids, 10),
        "precision_at_5": precision_at_k(ranked_ids, relevant_ids, 5),
        "mrr_at_10": mean_reciprocal_rank(ranked_ids[:10], relevant_ids),
        "ndcg_at_10": ndcg_at_k(ranked_ids, relevant_ids, 10),
    }


def _first_relevant_rank(ranked_ids: list[str], relevant_ids: set[str]) -> int | None:
    for idx, cid in enumerate(ranked_ids, start=1):
        if cid in relevant_ids:
            return idx
    return None


def main() -> None:
    dataset_path = Path("eval/benchmarks/reranker_bilingual_synthetic_v1.json")
    output_path = Path("eval/outputs/stage2b-reranker-eval/results.json")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    payload = json.loads(dataset_path.read_text(encoding="utf-8"))
    queries: list[dict[str, Any]] = payload["cases"]

    rss_baseline = measure_process_rss_mb()

    t_emb_load = time.perf_counter()
    embedder = LocalEmbeddingProvider(
        model_id="intfloat/multilingual-e5-small", dimensions=384, device="cpu"
    )
    embedder._load_model()
    emb_cold_load_ms = round((time.perf_counter() - t_emb_load) * 1000.0, 2)
    rss_after_emb = measure_process_rss_mb()

    reranker = LocalCrossEncoderReranker(
        model_name="cross-encoder/mmarco-mMiniLMv2-L12-H384-v1",
        device="cpu",
        batch_size=8,
    )
    t_rer_load = time.perf_counter()
    reranker._load_model()
    rer_cold_load_ms = round((time.perf_counter() - t_rer_load) * 1000.0, 2)
    rss_after_rer = measure_process_rss_mb()

    mock_reranker = MockCrossEncoderReranker()

    strategies = ("rrf_baseline", "rrf_mmarco", "rrf_mock")
    per_case: dict[str, list[dict[str, Any]]] = {s: [] for s in strategies}
    comparisons: list[dict[str, Any]] = []

    for case in queries:
        q_text = case["query"]
        cands = case["candidates"]
        texts = [c["text"] for c in cands]
        relevant_ids = {c["chunk_id"] for c in cands if c["relevant"]}

        # BM25 ranking
        bm25_scores = _bm25_scores(q_text, texts)
        bm25_ranked = _rank_candidates(cands, bm25_scores, provider="scoped_python_bm25")

        # E5-small vector ranking
        q_vec = embedder.embed_query(q_text).vector
        d_vecs = embedder.embed_documents(texts).vectors
        vec_scores = [_cosine(q_vec, dv) for dv in d_vecs]
        vec_ranked = _rank_candidates(
            cands, vec_scores, provider="pgvector_cosine", model_name=embedder.model_id
        )

        # RRF fusion (k=60)
        fused = reciprocal_rank_fusion(
            [("bm25", bm25_ranked), ("vector", vec_ranked)],
            rrf_k=60,
        )
        rrf_ids = [str(c.chunk_id) for c in fused]
        rrf_metrics = _eval_ranked(rrf_ids, relevant_ids)
        rrf_rank = _first_relevant_rank(rrf_ids, relevant_ids)

        # Experimental mMARCO reranker
        mm_ranked = reranker.rerank(q_text, fused, top_k=len(fused), timeout_seconds=30.0)
        mm_ids = [str(c.chunk_id) for c in mm_ranked]
        mm_metrics = _eval_ranked(mm_ids, relevant_ids)
        mm_rank = _first_relevant_rank(mm_ids, relevant_ids)

        # Mock reranker baseline
        mk_ranked = mock_reranker.rerank(q_text, fused, top_k=len(fused), timeout_seconds=5.0)
        mk_ids = [str(c.chunk_id) for c in mk_ranked]
        mk_metrics = _eval_ranked(mk_ids, relevant_ids)

        meta = {
            "case_id": case["case_id"],
            "language": case["language"],
            "category": case["category"],
            "split": case["split"],
        }
        per_case["rrf_baseline"].append({**meta, **rrf_metrics})
        per_case["rrf_mmarco"].append({**meta, **mm_metrics})
        per_case["rrf_mock"].append({**meta, **mk_metrics})

        if rrf_rank is not None and mm_rank is not None:
            delta_mrr = mm_metrics["mrr_at_10"] - rrf_metrics["mrr_at_10"]
            outcome = (
                "improved" if delta_mrr > 1e-9 else ("degraded" if delta_mrr < -1e-9 else "same")
            )
            comparisons.append(
                {
                    "case_id": case["case_id"],
                    "language": case["language"],
                    "category": case["category"],
                    "split": case["split"],
                    "rrf_rank": rrf_rank,
                    "mmarco_rank": mm_rank,
                    "delta_mrr_at_10": round(delta_mrr, 4),
                    "outcome": outcome,
                }
            )

    # Warm latency benchmark (10 reps at K=5, 10, 20)
    filler_text = (
        "Allgemeine Hinweise zur Campusorganisation, Öffnungszeiten der Bibliothek "
        "und Nutzung von Lernräumen im Semesterbetrieb."
    )
    rel_text = (
        "§ 14 Abs. 2: Eine nicht bestandene Prüfung darf höchstens zweimal wiederholt werden."
    )
    latency_bench: dict[str, dict[str, float]] = {}
    for k in (5, 10, 20):
        base_id = uuid.uuid4()
        pool = tuple(
            HybridCandidate(
                chunk_id=uuid.uuid4(),
                source_document_id=base_id,
                regulation_id=base_id,
                regulation_version_id=base_id,
                institution_id=base_id,
                study_program_id=base_id,
                section_id=None,
                content=(rel_text if i == k - 1 else filler_text),
                language="de",
                page_start=1,
                page_end=1,
                rrf_score=1.0 / (60 + i + 1),
            )
            for i in range(k)
        )
        # 1 warmup call
        reranker.rerank(
            "Wie oft darf man eine Prüfung wiederholen?", pool, top_k=k, timeout_seconds=30.0
        )
        timings: list[float] = []
        for _ in range(10):
            t0 = time.perf_counter()
            reranker.rerank(
                "Wie oft darf man eine Prüfung wiederholen?", pool, top_k=k, timeout_seconds=30.0
            )
            timings.append((time.perf_counter() - t0) * 1000.0)
        latency_bench[str(k)] = {
            "median_ms": round(percentile(timings, 50.0), 2),
            "p95_ms": round(percentile(timings, 95.0), 2),
            "min_ms": round(min(timings), 2),
            "max_ms": round(max(timings), 2),
        }

    rss_peak = measure_process_rss_mb()

    def _group_summary(rows: list[dict[str, Any]], field: str) -> dict[str, dict[str, float]]:
        buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            buckets[r[field]].append(r)
        return {k: _summarize(v) for k, v in sorted(buckets.items())}

    result = {
        "dataset_name": payload["dataset_name"],
        "is_synthetic": payload["is_synthetic"],
        "total_cases": len(queries),
        "environment": {
            "embedding_model": embedder.model_id,
            "embedding_device": embedder._device,
            "reranker_model": reranker.model_name,
            "reranker_device": reranker._device,
            "offline_mode": True,
            "embedding_cold_load_ms": emb_cold_load_ms,
            "reranker_cold_load_ms": rer_cold_load_ms,
            "rss_baseline_mb": rss_baseline,
            "rss_after_embedding_mb": rss_after_emb,
            "rss_after_reranker_mb": rss_after_rer,
            "rss_peak_mb": rss_peak,
        },
        "overall": {s: _summarize(per_case[s]) for s in strategies},
        "by_language": {s: _group_summary(per_case[s], "language") for s in strategies},
        "by_split": {s: _group_summary(per_case[s], "split") for s in strategies},
        "by_category": {s: _group_summary(per_case[s], "category") for s in strategies},
        "outcome_counts": {
            "improved": sum(1 for c in comparisons if c["outcome"] == "improved"),
            "same": sum(1 for c in comparisons if c["outcome"] == "same"),
            "degraded": sum(1 for c in comparisons if c["outcome"] == "degraded"),
        },
        "improved_cases": [c for c in comparisons if c["outcome"] == "improved"],
        "degraded_cases": [c for c in comparisons if c["outcome"] == "degraded"],
        "latency_ms_by_candidate_count": latency_bench,
    }
    output_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(result["overall"], indent=2))
    print("OUTCOMES:", json.dumps(result["outcome_counts"]))
    print("LATENCY:", json.dumps(result["latency_ms_by_candidate_count"]))
    print(f"Wrote {output_path}")


if __name__ == "__main__":
    main()
