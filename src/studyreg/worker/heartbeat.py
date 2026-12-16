"""Background DB-clock lease heartbeat controller for long-running job execution."""

from __future__ import annotations

import logging
import threading

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from studyreg.db.session import db_session
from studyreg.services.exceptions import (
    EntityNotFoundError,
    InvalidStateTransitionError,
    LeaseOwnershipError,
)
from studyreg.services.lease_service import IngestionJobLeaseService
from studyreg.worker.context import JobExecutionContext

logger = logging.getLogger("studyreg.worker.heartbeat")


class LeaseHeartbeatController:
    """Periodically renews an active job lease using PostgreSQL server time."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        lease_service: IngestionJobLeaseService,
        context: JobExecutionContext,
        heartbeat_interval_seconds: float,
        lease_duration_seconds: int,
    ) -> None:
        if heartbeat_interval_seconds <= 0:
            raise ValueError("heartbeat_interval_seconds must be positive.")
        if lease_duration_seconds <= 0:
            raise ValueError("lease_duration_seconds must be positive.")

        self._session_factory = session_factory
        self._lease_service = lease_service
        self._context = context
        self._interval = float(heartbeat_interval_seconds)
        self._lease_duration = lease_duration_seconds
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._renewal_count = 0

    @property
    def renewal_count(self) -> int:
        return self._renewal_count

    def start(self) -> None:
        """Start the background heartbeat daemon thread."""
        if self._thread is not None:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"studyreg-heartbeat-{self._context.job_id.hex[:8]}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, *, join_timeout_seconds: float = 5.0) -> None:
        """Signal the heartbeat loop to stop cleanly and wait briefly for exit."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=join_timeout_seconds)
        self._thread = None

    def renew_once(self) -> bool:
        """Attempt one lease renewal; mark ownership lost if DB rejects the owner/lease."""
        try:
            with db_session(self._session_factory) as session:
                updated = self._lease_service.renew_job_lease(
                    session,
                    job_id=self._context.job_id,
                    worker_id=self._context.worker_id,
                    lease_duration_seconds=self._lease_duration,
                )
                session.commit()
            if updated.lease_expires_at is not None:
                self._context.update_lease_expiry(updated.lease_expires_at)
            self._renewal_count += 1
            return True
        except (LeaseOwnershipError, InvalidStateTransitionError, EntityNotFoundError) as exc:
            logger.warning(
                "Worker lost lease during heartbeat",
                extra={
                    "job_id": str(self._context.job_id),
                    "source_document_id": str(self._context.source_document_id),
                    "worker_id": self._context.worker_id,
                    "attempt_number": self._context.attempt_number,
                    "error_code": exc.error_code,
                },
            )
            self._context.mark_ownership_lost(f"Lease ownership lost ({exc.error_code}).")
            return False
        except SQLAlchemyError:
            # Transient DB failure: do not commit stale writes, re-attempt next beat unless expired.
            logger.warning(
                "Transient database error during heartbeat renewal",
                extra={
                    "job_id": str(self._context.job_id),
                    "source_document_id": str(self._context.source_document_id),
                    "worker_id": self._context.worker_id,
                    "attempt_number": self._context.attempt_number,
                    "error_code": "HEARTBEAT_TRANSIENT_DB_ERROR",
                },
            )
            return False

    def _run_loop(self) -> None:
        while not self._stop_event.wait(timeout=self._interval):
            if self._context.is_ownership_lost or self._stop_event.is_set():
                return
            self.renew_once()
            if self._context.is_ownership_lost:
                return
