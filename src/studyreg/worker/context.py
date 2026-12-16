"""Execution context carrying job metadata, sentinel lock, and lease loss signaling."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from studyreg.models.enums import IngestionJobType
from studyreg.services.exceptions import LeaseOwnershipError
from studyreg.storage.locking import SentinelFileLock


@dataclass
class JobExecutionContext:
    """Thread-safe execution context passed from the executor to a DocumentProcessor."""

    job_id: uuid.UUID
    source_document_id: uuid.UUID
    job_type: IngestionJobType
    worker_id: str
    attempt_number: int
    source_storage_key: str
    source_sha256: str
    initial_lease_expires_at: datetime
    job_lock: SentinelFileLock
    prior_active_ingestion_job_id: uuid.UUID | None = None
    prior_committed_status: str | None = None
    prior_active_preview_generation: str | None = None
    expected_page_count: int | None = None

    _ownership_lost_event: threading.Event = field(default_factory=threading.Event, repr=False)
    _stop_requested_event: threading.Event = field(default_factory=threading.Event, repr=False)
    _state_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _latest_lease_expires_at: datetime | None = field(default=None, init=False, repr=False)
    _loss_reason: str | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self._latest_lease_expires_at = self.initial_lease_expires_at

    @property
    def is_ownership_lost(self) -> bool:
        """Return True if lease renewal detected ownership loss or expiration."""
        return self._ownership_lost_event.is_set()

    @property
    def is_stop_requested(self) -> bool:
        """Return True if graceful worker shutdown has been requested."""
        return self._stop_requested_event.is_set()

    @property
    def should_abort(self) -> bool:
        """Return True if processor work should stop promptly."""
        return self._ownership_lost_event.is_set() or self._stop_requested_event.is_set()

    @property
    def latest_lease_expires_at(self) -> datetime:
        """Return the most recent confirmed DB lease expiration timestamp."""
        with self._state_lock:
            assert self._latest_lease_expires_at is not None
            return self._latest_lease_expires_at

    @property
    def ownership_loss_reason(self) -> str | None:
        """Return a sanitized reason when ownership loss occurred."""
        with self._state_lock:
            return self._loss_reason

    def update_lease_expiry(self, new_expiry: datetime) -> None:
        """Record a renewed lease expiration timestamp."""
        with self._state_lock:
            self._latest_lease_expires_at = new_expiry

    def mark_ownership_lost(self, reason: str) -> None:
        """Signal cooperative cancellation because the worker lost its lease."""
        with self._state_lock:
            if self._loss_reason is None:
                self._loss_reason = reason
            self._ownership_lost_event.set()

    def request_stop(self) -> None:
        """Signal cooperative cancellation for graceful worker shutdown."""
        self._stop_requested_event.set()

    def check_active_or_raise(self) -> None:
        """Raise LeaseOwnershipError if lease ownership was lost or shutdown interrupted work."""
        if self._ownership_lost_event.is_set():
            reason = self.ownership_loss_reason or "Worker lost database lease ownership."
            raise LeaseOwnershipError(reason, error_code="LOST_LEASE_OWNERSHIP")
        if self._stop_requested_event.is_set():
            raise LeaseOwnershipError(
                "Worker shutdown interrupted active job execution.",
                error_code="WORKER_STOP_REQUESTED",
            )
