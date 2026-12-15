"""Database-side UploadIntent state machine and lease-ownership lifecycle service."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from studyreg.models import UploadIntent, UploadIntentStatus
from studyreg.models.validators import (
    validate_optional_worker_id,
    validate_sha256_checksum,
    validate_storage_key,
)
from studyreg.repositories import (
    ConstraintViolationError,
    DuplicateRecordError,
    ForeignKeyViolationError,
    RegulationVersionRepository,
    RepositoryError,
    SourceDocumentRepository,
    UploadIntentRepository,
)
from studyreg.services.exceptions import (
    DuplicateRegistrationError,
    EntityNotFoundError,
    InvalidStateTransitionError,
    LeaseOwnershipError,
    RegistrationIntegrityError,
    ServiceError,
)

ALLOWED_UPLOAD_INTENT_TRANSITIONS: dict[UploadIntentStatus, frozenset[UploadIntentStatus]] = {
    UploadIntentStatus.PROMOTING: frozenset(
        {
            UploadIntentStatus.REGISTERED,
            UploadIntentStatus.CLEANUP_PENDING,
            UploadIntentStatus.FAILED,
        }
    ),
    UploadIntentStatus.CLEANUP_PENDING: frozenset(
        {
            UploadIntentStatus.CLEANED,
            UploadIntentStatus.FAILED,
            UploadIntentStatus.REGISTERED,
        }
    ),
    UploadIntentStatus.REGISTERED: frozenset(),
    UploadIntentStatus.CLEANED: frozenset(),
    UploadIntentStatus.FAILED: frozenset(),
}


def validate_upload_intent_transition(
    current_status: UploadIntentStatus | str,
    target_status: UploadIntentStatus | str,
) -> UploadIntentStatus:
    """Validate an UploadIntent status transition against the allowed transition graph."""
    try:
        current = UploadIntentStatus(current_status)
        target = UploadIntentStatus(target_status)
    except ValueError as exc:
        raise InvalidStateTransitionError(str(exc)) from exc

    allowed = ALLOWED_UPLOAD_INTENT_TRANSITIONS[current]
    if target not in allowed:
        raise InvalidStateTransitionError(
            f"UploadIntent transition {current.value!r} -> {target.value!r} is forbidden."
        )
    return target


def _require_worker_id(worker_id: str) -> str:
    try:
        normalized = validate_optional_worker_id(worker_id)
    except ValueError as exc:
        raise LeaseOwnershipError(str(exc), error_code="INVALID_WORKER_ID") from exc
    if normalized is None:
        raise LeaseOwnershipError("worker_id must not be None.", error_code="INVALID_WORKER_ID")
    return normalized


def _db_now(session: Session) -> datetime:
    now = session.scalar(select(func.now()))
    assert now is not None
    return now


def _require_aware_lease(
    session: Session,
    lease_expires_at: datetime,
    *,
    require_future: bool = True,
) -> datetime:
    if not isinstance(lease_expires_at, datetime) or lease_expires_at.tzinfo is None:
        raise LeaseOwnershipError(
            "lease_expires_at must be a timezone-aware datetime.",
            error_code="INVALID_LEASE_EXPIRY",
        )
    if lease_expires_at.utcoffset() is None:
        raise LeaseOwnershipError(
            "lease_expires_at must include a valid UTC offset.",
            error_code="INVALID_LEASE_EXPIRY",
        )
    if require_future and lease_expires_at <= _db_now(session):
        raise LeaseOwnershipError(
            "lease_expires_at must be strictly later than current database time.",
            error_code="INVALID_LEASE_EXPIRY",
        )
    return lease_expires_at


class UploadIntentLifecycleService:
    """Caller-transacted lifecycle and lease management for `UploadIntent`."""

    def __init__(
        self,
        *,
        intent_repo: UploadIntentRepository | None = None,
        version_repo: RegulationVersionRepository | None = None,
        document_repo: SourceDocumentRepository | None = None,
    ) -> None:
        self._intent_repo = intent_repo or UploadIntentRepository()
        self._version_repo = version_repo or RegulationVersionRepository()
        self._document_repo = document_repo or SourceDocumentRepository()

    def create_promoting_intent(
        self,
        session: Session,
        *,
        upload_id: uuid.UUID | None = None,
        regulation_version_id: uuid.UUID,
        source_document_id: uuid.UUID,
        target_storage_key: str,
        expected_sha256: str,
        worker_id: str,
        lease_expires_at: datetime,
        require_future_lease: bool = True,
    ) -> UploadIntent:
        """Create a durable `'promoting'` UploadIntent with active worker/lease ownership."""
        normalized_worker = _require_worker_id(worker_id)
        validated_lease = _require_aware_lease(
            session,
            lease_expires_at,
            require_future=require_future_lease,
        )

        version = self._version_repo.get_by_id(session, regulation_version_id)
        if version is None:
            raise EntityNotFoundError(
                f"RegulationVersion {regulation_version_id} was not found.",
                error_code="REGULATION_VERSION_NOT_FOUND",
            )

        try:
            validated_key = validate_storage_key(target_storage_key)
            validated_sha = validate_sha256_checksum(expected_sha256)
            intent_kwargs: dict[str, object] = {
                "regulation_version_id": regulation_version_id,
                "source_document_id": source_document_id,
                "target_storage_key": validated_key,
                "expected_sha256": validated_sha,
                "status": UploadIntentStatus.PROMOTING.value,
                "worker_id": normalized_worker,
                "lease_expires_at": validated_lease,
            }
            if upload_id is not None:
                intent_kwargs["id"] = upload_id
            intent = UploadIntent(**intent_kwargs)
        except ValueError as exc:
            raise RegistrationIntegrityError(str(exc)) from exc

        try:
            return self._intent_repo.create(session, intent)
        except DuplicateRecordError as exc:
            raise DuplicateRegistrationError(
                str(exc),
                conflict_reason="upload_intent_duplicate",
                constraint_name=exc.constraint_name,
            ) from exc
        except (ForeignKeyViolationError, ConstraintViolationError, RepositoryError) as exc:
            raise RegistrationIntegrityError(str(exc), error_code=exc.error_code) from exc

    def _diagnose_failed_transition(
        self,
        session: Session,
        *,
        upload_id: uuid.UUID,
        target_status: UploadIntentStatus,
        allowed_from_statuses: tuple[str, ...],
        expected_worker_id: str | None = None,
        require_unexpired_lease: bool = False,
        require_expired_lease: bool = False,
    ) -> ServiceError:
        """Classify why an atomic conditional UPDATE matched zero rows (never swallows errors)."""
        current = self._intent_repo.get_by_id(session, upload_id, populate_existing=True)
        if current is None:
            return EntityNotFoundError(
                f"UploadIntent {upload_id} was not found.",
                error_code="UPLOAD_INTENT_NOT_FOUND",
            )

        is_expired_cleanup_reclaim = (
            require_expired_lease
            and current.status == UploadIntentStatus.CLEANUP_PENDING.value
            and target_status == UploadIntentStatus.CLEANUP_PENDING
        )
        if not is_expired_cleanup_reclaim:
            if target_status == UploadIntentStatus(current.status):
                if target_status == UploadIntentStatus.REGISTERED:
                    return DuplicateRegistrationError(
                        f"UploadIntent {upload_id} is already registered.",
                        conflict_reason="upload_intent_already_registered",
                        error_code="UPLOAD_INTENT_ALREADY_REGISTERED",
                    )
                return InvalidStateTransitionError(
                    f"UploadIntent {upload_id} is already in status {current.status!r}."
                )

            validate_upload_intent_transition(current.status, target_status)
            if current.status not in allowed_from_statuses:
                return InvalidStateTransitionError(
                    f"UploadIntent {upload_id} in status {current.status!r} is not eligible "
                    f"for transition to {target_status.value!r}."
                )

        now = _db_now(session)
        if expected_worker_id is not None and current.worker_id != expected_worker_id:
            return LeaseOwnershipError(
                f"Worker {expected_worker_id!r} does not own UploadIntent {upload_id}.",
                error_code="LOST_LEASE_OWNERSHIP",
            )
        if require_unexpired_lease and (
            current.lease_expires_at is None or current.lease_expires_at <= now
        ):
            return LeaseOwnershipError(
                f"UploadIntent {upload_id} lease has expired.",
                error_code="LEASE_EXPIRED",
            )
        if require_expired_lease and (
            current.lease_expires_at is None or current.lease_expires_at > now
        ):
            return LeaseOwnershipError(
                f"UploadIntent {upload_id} still has an active unexpired lease.",
                error_code="LEASE_STILL_ACTIVE",
            )
        return InvalidStateTransitionError(
            f"UploadIntent {upload_id} cannot transition from {current.status!r} "
            f"to {target_status.value!r}."
        )

    def renew_lease(
        self,
        session: Session,
        *,
        upload_id: uuid.UUID,
        worker_id: str,
        new_lease_expires_at: datetime,
    ) -> UploadIntent:
        """Renew lease expiry on an active leased UploadIntent owned by `worker_id`."""
        normalized_worker = _require_worker_id(worker_id)
        validated_lease = _require_aware_lease(session, new_lease_expires_at, require_future=True)

        current = self._intent_repo.get_by_id(session, upload_id, populate_existing=True)
        if current is None:
            raise EntityNotFoundError(
                f"UploadIntent {upload_id} was not found.",
                error_code="UPLOAD_INTENT_NOT_FOUND",
            )
        if current.status not in {
            UploadIntentStatus.PROMOTING.value,
            UploadIntentStatus.CLEANUP_PENDING.value,
        }:
            raise InvalidStateTransitionError(
                f"Cannot renew lease on unleased UploadIntent in status {current.status!r}."
            )

        updated = self._intent_repo.conditional_transition(
            session,
            upload_id=upload_id,
            allowed_from_statuses=(
                UploadIntentStatus.PROMOTING.value,
                UploadIntentStatus.CLEANUP_PENDING.value,
            ),
            new_status=current.status,
            new_worker_id=normalized_worker,
            new_lease_expires_at=validated_lease,
            expected_worker_id=normalized_worker,
            require_unexpired_lease=True,
        )
        if updated is not None:
            return updated

        refreshed = self._intent_repo.get_by_id(session, upload_id, populate_existing=True)
        if refreshed is None:
            raise EntityNotFoundError(
                f"UploadIntent {upload_id} was not found.",
                error_code="UPLOAD_INTENT_NOT_FOUND",
            )
        if refreshed.worker_id != normalized_worker:
            raise LeaseOwnershipError(
                f"Worker {normalized_worker!r} does not own UploadIntent {upload_id}.",
                error_code="LOST_LEASE_OWNERSHIP",
            )
        raise LeaseOwnershipError(
            f"UploadIntent {upload_id} lease has expired and cannot be renewed.",
            error_code="LEASE_EXPIRED",
        )

    def mark_registered(
        self,
        session: Session,
        *,
        upload_id: uuid.UUID,
        worker_id: str,
    ) -> UploadIntent:
        """Transition `'promoting'` -> `'registered'` for the active owner and clear lease."""
        normalized_worker = _require_worker_id(worker_id)
        updated = self._intent_repo.conditional_transition(
            session,
            upload_id=upload_id,
            allowed_from_statuses=(UploadIntentStatus.PROMOTING.value,),
            new_status=UploadIntentStatus.REGISTERED.value,
            new_worker_id=None,
            new_lease_expires_at=None,
            expected_worker_id=normalized_worker,
            require_unexpired_lease=True,
        )
        if updated is not None:
            return updated

        raise self._diagnose_failed_transition(
            session,
            upload_id=upload_id,
            target_status=UploadIntentStatus.REGISTERED,
            allowed_from_statuses=(UploadIntentStatus.PROMOTING.value,),
            expected_worker_id=normalized_worker,
            require_unexpired_lease=True,
        )

    def reconcile_registered_from_existing_document(
        self,
        session: Session,
        *,
        upload_id: uuid.UUID,
    ) -> UploadIntent:
        """Mark `'promoting'` or `'cleanup_pending'` as `'registered'` if SourceDocument exists."""
        intent = self._intent_repo.get_by_id_or_raise(session, upload_id, for_update=True)
        validate_upload_intent_transition(intent.status, UploadIntentStatus.REGISTERED)

        matching_doc = self._document_repo.get_by_id(session, intent.source_document_id)
        if matching_doc is None:
            matching_doc = self._document_repo.get_by_storage_key(
                session, intent.target_storage_key
            )
        if matching_doc is None:
            raise RegistrationIntegrityError(
                "Cannot reconcile UploadIntent to 'registered' without an existing SourceDocument.",
                error_code="SOURCE_DOCUMENT_MISSING_FOR_RECONCILIATION",
            )

        if (
            matching_doc.id != intent.source_document_id
            or matching_doc.regulation_version_id != intent.regulation_version_id
            or matching_doc.storage_key != intent.target_storage_key
            or matching_doc.sha256_checksum != intent.expected_sha256
        ):
            raise RegistrationIntegrityError(
                "Existing SourceDocument identity does not match UploadIntent.",
                error_code="RECONCILIATION_DOCUMENT_IDENTITY_MISMATCH",
            )

        updated = self._intent_repo.conditional_transition(
            session,
            upload_id=upload_id,
            allowed_from_statuses=(
                UploadIntentStatus.PROMOTING.value,
                UploadIntentStatus.CLEANUP_PENDING.value,
            ),
            new_status=UploadIntentStatus.REGISTERED.value,
            new_worker_id=None,
            new_lease_expires_at=None,
        )
        if updated is not None:
            return updated
        raise self._diagnose_failed_transition(
            session,
            upload_id=upload_id,
            target_status=UploadIntentStatus.REGISTERED,
            allowed_from_statuses=(
                UploadIntentStatus.PROMOTING.value,
                UploadIntentStatus.CLEANUP_PENDING.value,
            ),
        )

    def transition_to_cleanup_pending(
        self,
        session: Session,
        *,
        upload_id: uuid.UUID,
        worker_id: str,
        lease_expires_at: datetime,
        claim_if_expired: bool = False,
        expected_owner_worker_id: str | None = None,
    ) -> UploadIntent:
        """Move `'promoting'` (or expired `'cleanup_pending'`) into `'cleanup_pending'`."""
        normalized_worker = _require_worker_id(worker_id)
        validated_lease = _require_aware_lease(session, lease_expires_at, require_future=True)

        if claim_if_expired:
            updated = self._intent_repo.conditional_transition(
                session,
                upload_id=upload_id,
                allowed_from_statuses=(
                    UploadIntentStatus.PROMOTING.value,
                    UploadIntentStatus.CLEANUP_PENDING.value,
                ),
                new_status=UploadIntentStatus.CLEANUP_PENDING.value,
                new_worker_id=normalized_worker,
                new_lease_expires_at=validated_lease,
                require_expired_lease=True,
            )
            if updated is not None:
                return updated
            raise self._diagnose_failed_transition(
                session,
                upload_id=upload_id,
                target_status=UploadIntentStatus.CLEANUP_PENDING,
                allowed_from_statuses=(
                    UploadIntentStatus.PROMOTING.value,
                    UploadIntentStatus.CLEANUP_PENDING.value,
                ),
                require_expired_lease=True,
            )

        owner_worker = (
            _require_worker_id(expected_owner_worker_id)
            if expected_owner_worker_id is not None
            else normalized_worker
        )
        updated = self._intent_repo.conditional_transition(
            session,
            upload_id=upload_id,
            allowed_from_statuses=(UploadIntentStatus.PROMOTING.value,),
            new_status=UploadIntentStatus.CLEANUP_PENDING.value,
            new_worker_id=normalized_worker,
            new_lease_expires_at=validated_lease,
            expected_worker_id=owner_worker,
            require_unexpired_lease=True,
        )
        if updated is not None:
            return updated
        raise self._diagnose_failed_transition(
            session,
            upload_id=upload_id,
            target_status=UploadIntentStatus.CLEANUP_PENDING,
            allowed_from_statuses=(UploadIntentStatus.PROMOTING.value,),
            expected_worker_id=owner_worker,
            require_unexpired_lease=True,
        )

    def mark_cleaned(
        self,
        session: Session,
        *,
        upload_id: uuid.UUID,
        worker_id: str,
    ) -> UploadIntent:
        """Transition `'cleanup_pending'` -> `'cleaned'` for active owner and clear lease."""
        normalized_worker = _require_worker_id(worker_id)
        updated = self._intent_repo.conditional_transition(
            session,
            upload_id=upload_id,
            allowed_from_statuses=(UploadIntentStatus.CLEANUP_PENDING.value,),
            new_status=UploadIntentStatus.CLEANED.value,
            new_worker_id=None,
            new_lease_expires_at=None,
            expected_worker_id=normalized_worker,
            require_unexpired_lease=True,
        )
        if updated is not None:
            return updated
        raise self._diagnose_failed_transition(
            session,
            upload_id=upload_id,
            target_status=UploadIntentStatus.CLEANED,
            allowed_from_statuses=(UploadIntentStatus.CLEANUP_PENDING.value,),
            expected_worker_id=normalized_worker,
            require_unexpired_lease=True,
        )

    def mark_failed(
        self,
        session: Session,
        *,
        upload_id: uuid.UUID,
        worker_id: str,
    ) -> UploadIntent:
        """Transition `'promoting'` or `'cleanup_pending'` -> `'failed'` and clear lease."""
        normalized_worker = _require_worker_id(worker_id)
        updated = self._intent_repo.conditional_transition(
            session,
            upload_id=upload_id,
            allowed_from_statuses=(
                UploadIntentStatus.PROMOTING.value,
                UploadIntentStatus.CLEANUP_PENDING.value,
            ),
            new_status=UploadIntentStatus.FAILED.value,
            new_worker_id=None,
            new_lease_expires_at=None,
            expected_worker_id=normalized_worker,
            require_unexpired_lease=True,
        )
        if updated is not None:
            return updated
        raise self._diagnose_failed_transition(
            session,
            upload_id=upload_id,
            target_status=UploadIntentStatus.FAILED,
            allowed_from_statuses=(
                UploadIntentStatus.PROMOTING.value,
                UploadIntentStatus.CLEANUP_PENDING.value,
            ),
            expected_worker_id=normalized_worker,
            require_unexpired_lease=True,
        )

    def list_expired_leases(self, session: Session, *, limit: int = 100) -> list[UploadIntent]:
        """List active UploadIntents whose lease has expired according to DB time."""
        return self._intent_repo.list_expired_leases(session, limit=limit)
