"""Offline Phase 2H benchmark: BM25 + E5-small + RRF across 120 query variants."""

from __future__ import annotations

import json
import math
import os
import time
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

from studyreg.eval.metrics import mean_reciprocal_rank, ndcg_at_k, recall_at_k
from studyreg.providers.embeddings.local import LocalEmbeddingProvider
from studyreg.retrieval.lexical.scoped_python import tokenize
from studyreg.retrieval.rrf import reciprocal_rank_fusion
from studyreg.retrieval.schemas import RetrievalCandidate


def _bm25_rank(query: str, corpus: list[dict[str, Any]]) -> tuple[RetrievalCandidate, ...]:
    tok_docs = [tokenize(d["text"]) for d in corpus]
    q_toks = set(tokenize(query))
    n_docs = len(tok_docs)
    avgdl = sum(len(d) for d in tok_docs) / max(n_docs, 1)
    df: dict[str, int] = {}
    for d in tok_docs:
        for t in set(d):
            df[t] = df.get(t, 0) + 1
    scored: list[tuple[dict[str, Any], float]] = []
    for doc, tokens in zip(corpus, tok_docs, strict=True):
        counts: dict[str, int] = {}
        for t in tokens:
            counts[t] = counts.get(t, 0) + 1
        length = len(tokens)
        score = 0.0
        for tok in q_toks:
            freq = counts.get(tok, 0)
            if freq == 0:
                continue
            idf = math.log(1.0 + (n_docs - df[tok] + 0.5) / (df[tok] + 0.5))
            score += idf * (freq * 2.5) / (freq + 1.5 * (0.25 + 0.75 * length / avgdl))
        scored.append((doc, score))
    scored.sort(key=lambda item: (-item[1], item[0]["chunk_id"]))
    base = uuid.UUID("00000000-0000-0000-0000-000000000001")
    return tuple(
        RetrievalCandidate(
            chunk_id=uuid.UUID(d["chunk_id"]),
            source_document_id=base,
            regulation_id=base,
            regulation_version_id=base,
            institution_id=base,
            study_program_id=base,
            section_id=None,
            content=d["text"],
            language=d["language"],
            page_start=1,
            page_end=1,
            score=float(s),
            rank=r,
            provider="scoped_python_bm25",
        )
        for r, (d, s) in enumerate(scored, start=1)
        if s > 0.0
    )


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    return dot / (na * nb) if (na > 0 and nb > 0) else 0.0


def main() -> None:
    payload = json.loads(
        Path("eval/benchmarks/query_robustness_synthetic_v1.json").read_text(encoding="utf-8")
    )
    corpus: list[dict[str, Any]] = payload["corpus"]
    cases: list[dict[str, Any]] = payload["cases"]
    embedder = LocalEmbeddingProvider(
        model_id="intfloat/multilingual-e5-small", dimensions=384, device="cpu"
    )
    doc_vecs = embedder.embed_documents([d["text"] for d in corpus]).vectors
    base = uuid.UUID("00000000-0000-0000-0000-000000000001")

    t0 = time.perf_counter()
    rows: list[dict[str, Any]] = []
    bm25_hits_by_cat: dict[str, list[float]] = defaultdict(list)
    for case in cases:
        q = case["variant_question"]
        rel = {case["expected_chunk_id"]}
        bm25 = _bm25_rank(q, corpus)
        q_vec = embedder.embed_query(q).vector
        v_scored = sorted(
            zip(corpus, (_cosine(q_vec, dv) for dv in doc_vecs), strict=True),
            key=lambda item: (-item[1], item[0]["chunk_id"]),
        )
        vec = tuple(
            RetrievalCandidate(
                chunk_id=uuid.UUID(d["chunk_id"]),
                source_document_id=base,
                regulation_id=base,
                regulation_version_id=base,
                institution_id=base,
                study_program_id=base,
                section_id=None,
                content=d["text"],
                language=d["language"],
                page_start=1,
                page_end=1,
                score=float(s),
                rank=r,
                provider="pgvector_cosine",
            )
            for r, (d, s) in enumerate(v_scored, start=1)
        )
        fused = reciprocal_rank_fusion([("bm25", bm25), ("vector", vec)], rrf_k=60)
        ids = [str(c.chunk_id) for c in fused]
        bm25_ids = [str(c.chunk_id) for c in bm25]
        bm25_hits_by_cat[case["category"]].append(mean_reciprocal_rank(bm25_ids[:10], rel))
        rows.append(
            {
                "case_id": case["case_id"],
                "category": case["category"],
                "language": case["language"],
                "r5": recall_at_k(ids, rel, 5),
                "r10": recall_at_k(ids, rel, 10),
                "mrr10": mean_reciprocal_rank(ids[:10], rel),
                "ndcg10": ndcg_at_k(ids, rel, 10),
            }
        )
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

    def _agg(subset: list[dict[str, Any]]) -> dict[str, float]:
        n = len(subset)
        return {
            "count": n,
            "r5": round(sum(r["r5"] for r in subset) / n, 4),
            "mrr10": round(sum(r["mrr10"] for r in subset) / n, 4),
            "ndcg10": round(sum(r["ndcg10"] for r in subset) / n, 4),
        }

    by_cat: dict[str, dict[str, float]] = {}
    for cat in sorted({r["category"] for r in rows}):
        agg = _agg([r for r in rows if r["category"] == cat])
        agg["bm25_only_mrr10"] = round(sum(bm25_hits_by_cat[cat]) / len(bm25_hits_by_cat[cat]), 4)
        by_cat[cat] = agg

    by_lang = {
        lang: _agg([r for r in rows if r["language"] == lang])
        for lang in sorted({r["language"] for r in rows})
    }
    print(
        json.dumps(
            {"overall": _agg(rows), "by_cat": by_cat, "by_lang": by_lang, "elapsed_ms": elapsed_ms},
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
