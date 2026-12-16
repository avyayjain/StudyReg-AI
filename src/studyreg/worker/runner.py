"""Starvation-free worker control loop with keyset pagination and lock backoff."""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session, sessionmaker

from studyreg.config.settings import Settings
from studyreg.repositories.ingestion_job import IngestionJobRepository
from studyreg.storage.local import LocalDocumentStorage
from studyreg.worker.executor import JobExecutionOutcome, SingleJobExecutor
from studyreg.worker.processor import DocumentProcessor

logger = logging.getLogger("studyreg.worker.runner")


@dataclass(slots=True)
class _BackoffEntry:
    failures: int
    next_retry_at: float


class ContentionBackoffTracker:
    """Bounded in-memory exponential backoff cache preventing tight re-polls on contended jobs."""

    def __init__(
        self,
        *,
        max_size: int = 256,
        base_delay_seconds: float = 2.0,
        max_delay_seconds: float = 30.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if max_size < 1:
            raise ValueError("max_size must be at least 1.")
        if base_delay_seconds <= 0 or max_delay_seconds <= 0:
            raise ValueError("Backoff delays must be positive.")

        self._max_size = max_size
        self._base_delay = float(base_delay_seconds)
        self._max_delay = float(max_delay_seconds)
        self._clock = clock or time.monotonic
        self._entries: OrderedDict[uuid.UUID, _BackoffEntry] = OrderedDict()

    def __len__(self) -> int:
        return len(self._entries)

    def is_cooling_down(self, job_id: uuid.UUID) -> bool:
        """Return True iff `job_id` is still within its local backoff window."""
        entry = self._entries.get(job_id)
        if entry is None:
            return False
        if self._clock() >= entry.next_retry_at:
            self._entries.pop(job_id, None)
            return False
        self._entries.move_to_end(job_id)
        return True

    def record_contention(self, job_id: uuid.UUID) -> float:
        """Record a lock/claim contention miss and return the computed backoff delay."""
        existing = self._entries.pop(job_id, None)
        failures = (existing.failures + 1) if existing is not None else 1
        delay = min(self._max_delay, self._base_delay * (2 ** (failures - 1)))
        self._entries[job_id] = _BackoffEntry(
            failures=failures,
            next_retry_at=self._clock() + delay,
        )
        while len(self._entries) > self._max_size:
            self._entries.popitem(last=False)
        return delay

    def clear(self, job_id: uuid.UUID) -> None:
        """Remove a job ID from backoff tracking after claim/execution progress."""
        self._entries.pop(job_id, None)


@dataclass(frozen=True, slots=True)
class WorkerCycleResult:
    """Summary of one poll cycle in `IngestionWorker.run_once()`."""

    batches_scanned: int
    candidates_seen: int
    skipped_backoff: int
    lock_contentions: int
    outcomes: tuple[JobExecutionOutcome, ...]
    cursor_wrapped: bool


def default_worker_id() -> str:
    """Build a unique, safe runtime worker identifier for single-node processes."""
    return f"worker-{os.getpid()}-{uuid.uuid4().hex[:8]}"


class IngestionWorker:
    """Bounded keyset polling worker acquiring `.lock` before DB lease claim."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        storage: LocalDocumentStorage,
        processor: DocumentProcessor,
        settings: Settings,
        worker_id: str | None = None,
        enable_heartbeat: bool = True,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._storage = storage
        self._settings = settings
        self._worker_id = worker_id or default_worker_id()
        self._job_repo = IngestionJobRepository()
        self._executor = SingleJobExecutor(
            session_factory=session_factory,
            storage=storage,
            processor=processor,
            lease_duration_seconds=settings.WORKER_LEASE_SECONDS,
            heartbeat_interval_seconds=settings.WORKER_HEARTBEAT_INTERVAL_SECONDS,
            enable_heartbeat=enable_heartbeat,
            job_repo=self._job_repo,
        )
        self._backoff = ContentionBackoffTracker(
            max_size=settings.WORKER_CONTENTION_CACHE_SIZE,
            base_delay_seconds=settings.WORKER_POLL_INTERVAL_SECONDS,
            max_delay_seconds=settings.WORKER_MAX_CONTENTION_BACKOFF_SECONDS,
            clock=clock,
        )
        self._stop_event = threading.Event()
        self._cursor_created_at: datetime | None = None
        self._cursor_id: uuid.UUID | None = None

    @property
    def worker_id(self) -> str:
        return self._worker_id

    @property
    def backoff_tracker(self) -> ContentionBackoffTracker:
        return self._backoff

    @property
    def stop_requested(self) -> bool:
        return self._stop_event.is_set()

    def request_stop(self) -> None:
        """Request graceful stop between cycles."""
        self._stop_event.set()

    def reset_cursor(self) -> None:
        """Reset cross-cycle keyset cursor to the head of the pending queue."""
        self._cursor_created_at = None
        self._cursor_id = None

    def run_once(self, *, max_jobs: int = 1) -> WorkerCycleResult:
        """Scan up to `WORKER_CANDIDATE_SCAN_BATCHES` read-only and run up to `max_jobs`."""
        if max_jobs < 1:
            raise ValueError("max_jobs must be at least 1.")

        batches_scanned = 0
        candidates_seen = 0
        skipped_backoff = 0
        lock_contentions = 0
        outcomes: list[JobExecutionOutcome] = []
        cursor_wrapped = False

        max_batches = self._settings.WORKER_CANDIDATE_SCAN_BATCHES
        batch_size = self._settings.WORKER_CANDIDATE_BATCH_SIZE

        while (
            batches_scanned < max_batches and len(outcomes) < max_jobs and not self.stop_requested
        ):
            with self._session_factory() as session:
                batch = self._job_repo.list_pending_candidate_batch(
                    session,
                    after_created_at=self._cursor_created_at,
                    after_id=self._cursor_id,
                    limit=batch_size,
                )
            batches_scanned += 1

            if not batch:
                if self._cursor_id is not None:
                    self.reset_cursor()
                    cursor_wrapped = True
                break

            for candidate in batch:
                candidate_id = candidate.id
                candidate_created_at = candidate.created_at
                candidates_seen += 1
                self._cursor_created_at = candidate_created_at
                self._cursor_id = candidate_id

                if self._backoff.is_cooling_down(candidate_id):
                    skipped_backoff += 1
                    continue

                job_lock = self._storage.try_acquire_job_lock(candidate_id)
                if job_lock is None:
                    lock_contentions += 1
                    self._backoff.record_contention(candidate_id)
                    continue

                try:
                    outcome = self._executor.execute_job(
                        job_id=candidate_id,
                        worker_id=self._worker_id,
                        job_lock=job_lock,
                    )
                finally:
                    job_lock.release()

                if outcome.status == "skipped_conflict":
                    self._backoff.record_contention(candidate_id)
                    continue

                self._backoff.clear(candidate_id)
                outcomes.append(outcome)
                if len(outcomes) >= max_jobs or self.stop_requested:
                    break

            if len(batch) < batch_size:
                self.reset_cursor()
                cursor_wrapped = True
                break

        return WorkerCycleResult(
            batches_scanned=batches_scanned,
            candidates_seen=candidates_seen,
            skipped_backoff=skipped_backoff,
            lock_contentions=lock_contentions,
            outcomes=tuple(outcomes),
            cursor_wrapped=cursor_wrapped,
        )

    def run_loop(
        self,
        *,
        max_cycles: int | None = None,
        max_jobs_per_cycle: int = 1,
    ) -> list[WorkerCycleResult]:
        """Run bounded poll cycles until `request_stop()` or `max_cycles` is reached."""
        cycles: list[WorkerCycleResult] = []
        while not self.stop_requested:
            if max_cycles is not None and len(cycles) >= max_cycles:
                break
            result = self.run_once(max_jobs=max_jobs_per_cycle)
            cycles.append(result)
            if self.stop_requested:
                break
            if max_cycles is not None and len(cycles) >= max_cycles:
                break
            if not result.outcomes:
                self._stop_event.wait(timeout=self._settings.WORKER_POLL_INTERVAL_SECONDS)
        return cycles
