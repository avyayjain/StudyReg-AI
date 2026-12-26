"""Bounded, TTL-evicted exact answer cache invoked only after auth and retrieval."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Sequence
from datetime import date
from typing import Any

from studyreg.qa.schemas import EvidenceItem, QAResult


def build_answer_cache_key(
    *,
    question: str,
    institution_id: uuid.UUID,
    study_program_id: uuid.UUID,
    regulation_version_id: uuid.UUID | None,
    effective_on: date | None,
    evidence: Sequence[EvidenceItem],
    prompt_version: str,
    provider_id: str,
    model_id: str,
) -> str:
    """Build deterministic SHA-256 key binding scope, current evidence hashes, and model."""
    normalized_q = " ".join(question.strip().lower().split())
    evidence_sig = [
        {
            "chunk_id": str(item.chunk_id),
            "version_id": str(item.regulation_version_id),
            "content_sha256": hashlib.sha256(item.content.encode("utf-8")).hexdigest(),
        }
        for item in evidence
    ]
    languages = sorted({item.language for item in evidence})
    payload: dict[str, Any] = {
        "q": normalized_q,
        "institution_id": str(institution_id),
        "study_program_id": str(study_program_id),
        "regulation_version_id": str(regulation_version_id) if regulation_version_id else None,
        "effective_on": effective_on.isoformat() if effective_on else None,
        "languages": languages,
        "evidence": evidence_sig,
        "prompt_version": prompt_version,
        "provider_id": provider_id,
        "model_id": model_id,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ExactAnswerCache:
    """Thread-safe bounded LRU+TTL cache storing only validated, non-abstained QAResults."""

    def __init__(
        self,
        *,
        max_entries: int = 256,
        ttl_seconds: float = 86400.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if isinstance(max_entries, bool) or max_entries < 1:
            raise ValueError("max_entries must be a positive integer.")
        if isinstance(ttl_seconds, bool) or ttl_seconds <= 0.0:
            raise ValueError("ttl_seconds must be positive.")
        self.max_entries = max_entries
        self.ttl_seconds = float(ttl_seconds)
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._store: OrderedDict[str, tuple[float, QAResult]] = OrderedDict()

    def get(self, key: str, *, valid_chunk_ids: set[uuid.UUID]) -> QAResult | None:
        """Return cached QAResult iff unexpired and all citations match current evidence."""
        now = self._clock()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            expires_at, result = entry
            if now >= expires_at:
                del self._store[key]
                return None
            if result.abstained or not result.citations:
                del self._store[key]
                return None
            if any(c.chunk_id not in valid_chunk_ids for c in result.citations):
                del self._store[key]
                return None
            self._store.move_to_end(key)
            return result

    def put(self, key: str, result: QAResult) -> None:
        """Store only answered, citation-bearing results (never errors or abstentions)."""
        if result.status != "answered" or result.abstained or not result.citations:
            return
        expires_at = self._clock() + self.ttl_seconds
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            elif len(self._store) >= self.max_entries:
                self._store.popitem(last=False)
            self._store[key] = (expires_at, result)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._store)
