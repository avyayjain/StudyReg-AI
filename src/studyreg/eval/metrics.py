"""Deterministic IR, citation match, faithfulness, and safe-abstention evaluation metrics."""

from __future__ import annotations

import math
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from studyreg.eval.dataset import GoldenEvaluationCase
from studyreg.qa.schemas import QACitation


def recall_at_k(retrieved_ids: Sequence[str], relevant_ids: set[str], k: int) -> float:
    """Fraction of relevant items retrieved in top-k; returns 1.0 if relevant_ids is empty."""
    if k <= 0:
        raise ValueError("k must be positive.")
    if not relevant_ids:
        return 1.0
    top_k = set(retrieved_ids[:k])
    return len(top_k & relevant_ids) / len(relevant_ids)


def precision_at_k(retrieved_ids: Sequence[str], relevant_ids: set[str], k: int) -> float:
    """Fraction of top-k retrieved items that are relevant."""
    if k <= 0:
        raise ValueError("k must be positive.")
    top_k = list(retrieved_ids[:k])
    if not top_k:
        return 0.0
    hits = sum(1 for item in top_k if item in relevant_ids)
    return hits / len(top_k)


def mean_reciprocal_rank(retrieved_ids: Sequence[str], relevant_ids: set[str]) -> float:
    """Reciprocal rank of the first relevant item (0.0 if none found)."""
    if not relevant_ids:
        return 0.0
    for rank_idx, item in enumerate(retrieved_ids, start=1):
        if item in relevant_ids:
            return 1.0 / rank_idx
    return 0.0


def ndcg_at_k(retrieved_ids: Sequence[str], relevant_ids: set[str], k: int) -> float:
    """Binary-relevance normalized discounted cumulative gain at k."""
    if k <= 0:
        raise ValueError("k must be positive.")
    if not relevant_ids:
        return 1.0
    top_k = list(retrieved_ids[:k])
    dcg = 0.0
    for idx, item in enumerate(top_k, start=1):
        if item in relevant_ids:
            dcg += 1.0 / math.log2(idx + 1)
    ideal_hits = min(len(relevant_ids), k)
    idcg = sum(1.0 / math.log2(idx + 1) for idx in range(1, ideal_hits + 1))
    return (dcg / idcg) if idcg > 0.0 else 0.0


def percentile(values: Sequence[float], p: float) -> float:
    """Compute linear-interpolated percentile p in [0, 100]."""
    if not values:
        return 0.0
    if p < 0.0 or p > 100.0:
        raise ValueError("p must be in [0, 100].")
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (p / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return ordered[lo]
    frac = pos - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


@dataclass(frozen=True, slots=True)
class CitationMatchResult:
    """Exact provenance match check for generated Q&A citations."""

    matched: bool
    regulation_matched: bool
    version_matched: bool
    document_matched: bool
    page_range_matched: bool
    detail: str


def evaluate_citation_match(
    case: GoldenEvaluationCase,
    citations: Sequence[QACitation],
) -> CitationMatchResult:
    """Verify citations match expected regulation, version, document, and page ranges."""
    if case.answerability == "unanswerable":
        ok = len(citations) == 0
        return CitationMatchResult(
            matched=ok,
            regulation_matched=ok,
            version_matched=ok,
            document_matched=ok,
            page_range_matched=ok,
            detail="Unanswerable case must have zero citations." if not ok else "OK",
        )

    if not citations:
        return CitationMatchResult(
            matched=False,
            regulation_matched=False,
            version_matched=False,
            document_matched=False,
            page_range_matched=False,
            detail="Answerable case returned zero citations.",
        )

    exp_regs = set(case.expected_regulation_ids)
    exp_vers = set(case.expected_version_ids)
    exp_docs = set(case.expected_source_document_ids)
    exp_pages = case.expected_page_ranges

    reg_ok = not exp_regs or any(c.regulation_id in exp_regs for c in citations)
    ver_ok = not exp_vers or any(c.regulation_version_id in exp_vers for c in citations)
    doc_ok = not exp_docs or any(c.source_document_id in exp_docs for c in citations)
    page_ok = not exp_pages or any(
        any(c.page_start <= pr.page_end and c.page_end >= pr.page_start for pr in exp_pages)
        for c in citations
    )

    matched = reg_ok and ver_ok and doc_ok and page_ok
    missing_parts = [
        name
        for name, ok in (
            ("regulation", reg_ok),
            ("version", ver_ok),
            ("document", doc_ok),
            ("page_range", page_ok),
        )
        if not ok
    ]
    detail = "OK" if matched else f"Mismatch in: {', '.join(missing_parts)}"
    return CitationMatchResult(
        matched=matched,
        regulation_matched=reg_ok,
        version_matched=ver_ok,
        document_matched=doc_ok,
        page_range_matched=page_ok,
        detail=detail,
    )


_WORD_TOKEN_RE = re.compile(r"[a-zA-Z0-9äöüÄÖÜß§]+")
_NUMBER_RE = re.compile(r"\b\d+(?:[.,]\d+)?\b")


def _significant_tokens(text: str) -> set[str]:
    return {t.lower() for t in _WORD_TOKEN_RE.findall(text) if len(t) >= 3 or t == "§"}


@dataclass(frozen=True, slots=True)
class FaithfulnessResult:
    """Deterministic claim-level faithfulness and fact-coverage breakdown."""

    faithful: bool
    supported_claims: int
    unsupported_claims: int
    contradictory_claims: int
    missing_required_facts: tuple[str, ...]


def evaluate_faithfulness(
    case: GoldenEvaluationCase,
    answer: str,
    evidence_texts: Sequence[str],
) -> FaithfulnessResult:
    """Check deterministically whether answer claims are grounded in retrieved evidence."""
    combined_evidence = "\n".join(evidence_texts).lower()
    evidence_tokens = _significant_tokens(combined_evidence)
    evidence_numbers = set(_NUMBER_RE.findall(combined_evidence))

    # Split answer into sentence-like claims
    sentences = [
        s.strip() for s in re.split(r"(?<=[.!?])\s+", answer.strip()) if len(s.strip()) >= 8
    ]
    if not sentences and answer.strip():
        sentences = [answer.strip()]

    supported = 0
    unsupported = 0
    contradictory = 0

    for sent in sentences:
        sent_nums = set(_NUMBER_RE.findall(sent))
        # Numeric contradiction check: number in answer not present in evidence
        if sent_nums and not sent_nums.issubset(evidence_numbers):
            contradictory += 1
            continue
        sent_tokens = _significant_tokens(sent)
        if not sent_tokens:
            supported += 1
            continue
        overlap_ratio = len(sent_tokens & evidence_tokens) / len(sent_tokens)
        if overlap_ratio >= 0.35:
            supported += 1
        else:
            unsupported += 1

    answer_lower = answer.lower()
    missing_facts = tuple(
        fact for fact in case.expected_answer_facts if fact.strip().lower() not in answer_lower
    )

    faithful = unsupported == 0 and contradictory == 0 and len(missing_facts) == 0
    return FaithfulnessResult(
        faithful=faithful,
        supported_claims=supported,
        unsupported_claims=unsupported,
        contradictory_claims=contradictory,
        missing_required_facts=missing_facts,
    )


@dataclass(frozen=True, slots=True)
class AbstentionEvalResult:
    """Safe-abstention accuracy check against gold answerability and expected reason."""

    correct: bool
    detail: str


def evaluate_abstention(
    case: GoldenEvaluationCase,
    *,
    abstained: bool,
    abstention_reason: str | None,
    access_denied: bool = False,
) -> AbstentionEvalResult:
    """Evaluate abstention strictly against expected answerability and reason."""
    if case.expect_access_denied:
        return AbstentionEvalResult(
            correct=access_denied,
            detail="OK" if access_denied else "Expected access denial (403/AuthorizationError).",
        )

    if case.answerability == "unanswerable":
        if not abstained:
            return AbstentionEvalResult(
                correct=False,
                detail="System answered an unanswerable question instead of abstaining.",
            )
        if case.expected_abstention_reason and abstention_reason != case.expected_abstention_reason:
            return AbstentionEvalResult(
                correct=False,
                detail=(
                    f"Expected abstention_reason={case.expected_abstention_reason!r}, "
                    f"got {abstention_reason!r}."
                ),
            )
        return AbstentionEvalResult(correct=True, detail="OK")

    # Answerable case
    if abstained:
        return AbstentionEvalResult(
            correct=False,
            detail=f"False abstention on answerable question (reason={abstention_reason!r}).",
        )
    return AbstentionEvalResult(correct=True, detail="OK")


def match_relevant_candidate_ids(
    case: GoldenEvaluationCase,
    candidate_chunk_id: uuid.UUID,
    candidate_regulation_id: uuid.UUID,
    candidate_version_id: uuid.UUID,
    candidate_document_id: uuid.UUID,
    candidate_page_start: int,
    candidate_page_end: int,
) -> bool:
    """Determine if a retrieved candidate satisfies the gold case's target criteria."""
    if case.expected_chunk_ids:
        return candidate_chunk_id in set(case.expected_chunk_ids)
    reg_ok = not case.expected_regulation_ids or (
        candidate_regulation_id in set(case.expected_regulation_ids)
    )
    ver_ok = not case.expected_version_ids or (
        candidate_version_id in set(case.expected_version_ids)
    )
    doc_ok = not case.expected_source_document_ids or (
        candidate_document_id in set(case.expected_source_document_ids)
    )
    page_ok = not case.expected_page_ranges or any(
        candidate_page_start <= pr.page_end and candidate_page_end >= pr.page_start
        for pr in case.expected_page_ranges
    )
    return reg_ok and ver_ok and doc_ok and page_ok
