"""Safe end-to-end PDF upload orchestration separating filesystem I/O and DB commits."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from studyreg.db.session import db_session
from studyreg.domain import (
    DomainValidationError,
    parse_applicability_scope,
    validate_regulation_applicability,
)
from studyreg.models import (
    SUPPORTED_LANGUAGES,
    ApplicabilityScope,
    AuditOutcome,
    DocumentType,
    GlobalRole,
    MembershipStatus,
    ProgramMembershipRole,
    UploadIntentStatus,
)
from studyreg.repositories import (
    IngestionJobRepository,
    ProgramApplicabilityRepository,
    RegulationRepository,
    RegulationVersionRepository,
    SourceDocumentRepository,
    StudyProgramRepository,
    UploadIntentRepository,
    UserProgramMembershipRepository,
    UserRepository,
)
from studyreg.security import (
    AuthenticationError,
    AuthorizationError,
    AuthorizationPolicy,
    CoordinatorAuthorizationError,
    HumanPrincipal,
    InactiveUserError,
    ProgramMembershipGrant,
)
from studyreg.services.document_registration import DocumentRegistrationService
from studyreg.services.exceptions import (
    AmbiguousRegistrationError,
    DuplicateRegistrationError,
    EntityNotFoundError,
    InvalidStateTransitionError,
    LeaseOwnershipError,
    RegistrationIntegrityError,
    ServiceError,
    UploadOrchestrationError,
)
from studyreg.services.security_audit import AuditActorContext, SecurityAuditService
from studyreg.services.upload_intent_service import UploadIntentLifecycleService
from studyreg.storage import (
    DEFAULT_MAX_UPLOAD_BYTES,
    ChecksumMismatchError,
    DocumentStorage,
    InvalidUploadError,
    PromotionResult,
    PromotionStatus,
    StagedUploadMetadata,
    StorageError,
    UploadSizeLimitError,
    UploadStagingSession,
)

logger = logging.getLogger("studyreg.services.upload_orchestration")

DEFAULT_UPLOAD_LEASE_DURATION = timedelta(minutes=15)
MAX_UPLOAD_LEASE_DURATION = timedelta(hours=24)
MAX_DISPLAY_FILENAME_LENGTH = 255


@dataclass(frozen=True, slots=True)
class UploadRegistrationResult:
    """Safe typed outcome of an uploaded and registered source PDF."""

    upload_id: uuid.UUID
    source_document_id: uuid.UUID
    ingestion_job_id: uuid.UUID | None
    regulation_version_id: uuid.UUID
    storage_key: str
    sha256_checksum: str
    size_bytes: int
    promotion_status: PromotionStatus
    reconciled: bool = False


@dataclass(frozen=True, slots=True)
class _UploadAuthContext:
    """Resolved DB scope context for document-upload authorization and auditing."""

    institution_id: uuid.UUID
    regulation_id: uuid.UUID
    regulation_version_id: uuid.UUID
    applicability_scope: ApplicabilityScope
    linked_program_ids: tuple[uuid.UUID, ...]
    audit_study_program_id: uuid.UUID | None


def normalize_original_filename(
    raw_filename: str,
    *,
    max_length: int = MAX_DISPLAY_FILENAME_LENGTH,
) -> str:
    """Sanitize a client filename as display metadata only (never as a storage path)."""
    if not isinstance(raw_filename, str):
        raise RegistrationIntegrityError(
            "original_filename must be a string.",
            error_code="INVALID_ORIGINAL_FILENAME",
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_filename):
        raise RegistrationIntegrityError(
            "original_filename must not contain control characters.",
            error_code="INVALID_ORIGINAL_FILENAME",
        )
    stripped = raw_filename.strip()
    if not stripped or stripped.endswith(("/", "\\")):
        raise RegistrationIntegrityError(
            "original_filename must be a non-empty filename.",
            error_code="INVALID_ORIGINAL_FILENAME",
        )

    # Strip any client-supplied directory prefixes across Windows and POSIX separators.
    normalized = stripped.replace("\\", "/").split("/")[-1].strip()
    if not normalized or normalized in {".", ".."}:
        raise RegistrationIntegrityError(
            "original_filename must be a valid filename.",
            error_code="INVALID_ORIGINAL_FILENAME",
        )
    if len(normalized) > max_length:
        raise RegistrationIntegrityError(
            f"original_filename must not exceed {max_length} characters.",
            error_code="INVALID_ORIGINAL_FILENAME",
        )
    return normalized


class UploadOrchestrationService:
    """Coordinates temporary staging, durable UploadIntent, promotion, and Transaction A.

    Crucially separates filesystem operations and short PostgreSQL transactions so
    no database transaction stays open during streaming, promotion, or verification.
    """

    def __init__(
        self,
        *,
        storage: DocumentStorage,
        session_factory: sessionmaker[Session] | Callable[[], Session],
        intent_service: UploadIntentLifecycleService | None = None,
        registration_service: DocumentRegistrationService | None = None,
        version_repo: RegulationVersionRepository | None = None,
        regulation_repo: RegulationRepository | None = None,
        applicability_repo: ProgramApplicabilityRepository | None = None,
        program_repo: StudyProgramRepository | None = None,
        user_repo: UserRepository | None = None,
        membership_repo: UserProgramMembershipRepository | None = None,
        document_repo: SourceDocumentRepository | None = None,
        job_repo: IngestionJobRepository | None = None,
        intent_repo: UploadIntentRepository | None = None,
        security_audit_service: SecurityAuditService | None = None,
        policy: AuthorizationPolicy | None = None,
        lease_duration: timedelta = DEFAULT_UPLOAD_LEASE_DURATION,
    ) -> None:
        if not isinstance(lease_duration, timedelta) or not (
            timedelta(0) < lease_duration <= MAX_UPLOAD_LEASE_DURATION
        ):
            raise ValueError("lease_duration must be a timedelta in (0, 24h].")

        self._storage = storage
        self._session_factory = session_factory
        self._version_repo = version_repo or RegulationVersionRepository()
        self._regulation_repo = regulation_repo or RegulationRepository()
        self._applicability_repo = applicability_repo or ProgramApplicabilityRepository()
        self._program_repo = program_repo or StudyProgramRepository()
        self._user_repo = user_repo or UserRepository()
        self._membership_repo = membership_repo or UserProgramMembershipRepository()
        self._document_repo = document_repo or SourceDocumentRepository()
        self._job_repo = job_repo or IngestionJobRepository()
        self._intent_repo = intent_repo or UploadIntentRepository()
        self._security_audit_service = security_audit_service or SecurityAuditService()
        self._policy = policy or AuthorizationPolicy()
        self._intent_service = intent_service or UploadIntentLifecycleService(
            intent_repo=self._intent_repo,
            version_repo=self._version_repo,
            document_repo=self._document_repo,
        )
        self._registration_service = registration_service or DocumentRegistrationService(
            intent_repo=self._intent_repo,
            document_repo=self._document_repo,
            job_repo=self._job_repo,
            intent_service=self._intent_service,
            security_audit_service=self._security_audit_service,
        )
        self._lease_duration = lease_duration

    def _resolve_max_bytes(self, caller_max_bytes: int | None) -> int:
        configured_limit = int(getattr(self._storage, "max_upload_bytes", DEFAULT_MAX_UPLOAD_BYTES))
        if caller_max_bytes is None:
            return configured_limit
        if isinstance(caller_max_bytes, bool) or not isinstance(caller_max_bytes, int):
            raise UploadSizeLimitError("max_bytes must be a positive integer.")
        if caller_max_bytes <= 0:
            raise UploadSizeLimitError("max_bytes must be a positive integer.")
        if caller_max_bytes > configured_limit:
            raise UploadSizeLimitError(
                f"Requested max_bytes exceeds configured storage limit of {configured_limit} bytes."
            )
        return caller_max_bytes

    def _safe_cleanup_staging_payload(
        self,
        staging_session: UploadStagingSession,
        *,
        upload_id: uuid.UUID,
    ) -> None:
        try:
            staging_session.cleanup_payload()
        except Exception as exc:
            logger.warning(
                "Staging payload cleanup failed (upload_id=%s, error=%s).",
                upload_id,
                type(exc).__name__,
            )

    def _safe_close_staging_session(
        self,
        staging_session: UploadStagingSession,
        *,
        upload_id: uuid.UUID,
    ) -> None:
        try:
            staging_session.close()
        except Exception as exc:
            logger.warning(
                "Staging session close failed (upload_id=%s, error=%s).",
                upload_id,
                type(exc).__name__,
            )

    def _stage_and_finalize(
        self,
        staging_session: UploadStagingSession,
        *,
        chunks: Iterable[bytes],
    ) -> StagedUploadMetadata:
        for chunk in chunks:
            self._storage.write_staging_chunk(staging_session, chunk)
        return self._storage.finalize_staging_session(staging_session, require_pdf_header=True)

    def _refresh_human_principal(
        self,
        session: Session,
        *,
        actor: HumanPrincipal,
        lock_for_registration: bool = False,
    ) -> HumanPrincipal:
        """Re-validate token expiry and reload authoritative User and memberships from DB."""
        now_utc = datetime.now(UTC)
        token_exp = actor.token_expires_at
        if (
            not isinstance(token_exp, datetime)
            or token_exp.tzinfo is None
            or token_exp.utcoffset() is None
            or token_exp.astimezone(UTC) <= now_utc
        ):
            raise AuthenticationError(
                "Authentication token has expired before upload completion.",
                error_code="TOKEN_EXPIRED",
            )

        db_user = self._user_repo.get_by_id(
            session,
            actor.user_id,
            for_update=lock_for_registration,
            populate_existing=lock_for_registration,
        )
        if db_user is None:
            raise AuthenticationError(
                "Authenticated user account no longer exists.",
                error_code="USER_NOT_FOUND",
            )
        if not db_user.is_active:
            raise InactiveUserError("Authenticated user account is deactivated.")
        if db_user.issuer != actor.issuer or db_user.external_subject != actor.external_subject:
            raise AuthenticationError(
                "Authenticated identity could not be verified.",
                error_code="IDENTITY_MISMATCH",
            )

        active_rows = self._membership_repo.get_active_for_user(
            session,
            user_id=db_user.id,
            now_utc=now_utc,
            for_update=lock_for_registration,
        )
        grants = tuple(
            ProgramMembershipGrant(
                study_program_id=membership.study_program_id,
                institution_id=institution_id,
                role=ProgramMembershipRole(membership.role),
                status=MembershipStatus(membership.status),
                granted_at=membership.granted_at,
                expires_at=membership.expires_at,
            )
            for membership, institution_id in active_rows
        )
        global_role = GlobalRole(db_user.global_role) if db_user.global_role is not None else None
        return HumanPrincipal(
            user_id=db_user.id,
            issuer=db_user.issuer,
            external_subject=db_user.external_subject,
            global_role=global_role,
            is_active=db_user.is_active,
            memberships=grants,
            token_expires_at=token_exp,
        )

    def _has_any_upload_capability(self, actor: HumanPrincipal) -> bool:
        if actor.is_platform_admin:
            return True
        now_utc = datetime.now(UTC)
        return any(
            grant.role == ProgramMembershipRole.PROGRAM_COORDINATOR
            and grant.status == MembershipStatus.ACTIVE
            and (grant.expires_at is None or grant.expires_at > now_utc)
            for grant in actor.memberships
        )

    def _inspect_upload_scope(
        self,
        session: Session,
        *,
        regulation_version_id: uuid.UUID,
        lock_regulation: bool = False,
    ) -> _UploadAuthContext | None:
        version = self._version_repo.get_by_id(session, regulation_version_id)
        if version is None:
            return None
        if lock_regulation and hasattr(self._applicability_repo, "lock_regulation"):
            regulation = self._applicability_repo.lock_regulation(session, version.regulation_id)
        else:
            regulation = self._regulation_repo.get_by_id(session, version.regulation_id)
        if regulation is None:
            raise RegistrationIntegrityError(
                "Regulation for target RegulationVersion was not found.",
                error_code="REGULATION_NOT_FOUND",
            )

        try:
            scope = parse_applicability_scope(regulation.applicability_scope)
        except DomainValidationError as exc:
            raise RegistrationIntegrityError(str(exc), error_code=exc.error_code) from exc

        links = self._applicability_repo.list_links_for_regulation(session, regulation.id)
        raw_program_ids: list[uuid.UUID] = []
        for link in links:
            if link.institution_id != regulation.institution_id:
                raise RegistrationIntegrityError(
                    "Applicability link belongs to a different institution.",
                    error_code="INSTITUTION_MISMATCH",
                )
            raw_program_ids.append(link.study_program_id)

        unique_program_ids = list(dict.fromkeys(raw_program_ids))
        programs_by_id: dict[uuid.UUID, uuid.UUID] = {}
        if unique_program_ids:
            for idx in range(0, len(unique_program_ids), 500):
                batch_ids = unique_program_ids[idx : idx + 500]
                loaded_programs = self._program_repo.list_by_ids(
                    session,
                    batch_ids,
                    active_only=False,
                    limit=max(len(batch_ids), 1),
                    offset=0,
                )
                for program in loaded_programs:
                    programs_by_id[program.id] = program.institution_id

        linked_program_institutions: list[uuid.UUID] = []
        for pid in raw_program_ids:
            prog_inst_id = programs_by_id.get(pid)
            if prog_inst_id is None:
                raise RegistrationIntegrityError(
                    "Linked study program for regulation applicability was not found.",
                    error_code="LINKED_PROGRAM_NOT_FOUND",
                )
            linked_program_institutions.append(prog_inst_id)

        try:
            evaluation = validate_regulation_applicability(
                scope=scope,
                linked_program_ids=raw_program_ids,
                is_published_or_active=True,
                regulation_id=regulation.id,
                regulation_institution_id=regulation.institution_id,
                linked_program_institution_ids=linked_program_institutions,
            )
        except DomainValidationError as exc:
            raise RegistrationIntegrityError(str(exc), error_code=exc.error_code) from exc

        audit_program_id = (
            evaluation.linked_program_ids[0]
            if scope == ApplicabilityScope.PROGRAM_SPECIFIC
            else None
        )
        return _UploadAuthContext(
            institution_id=regulation.institution_id,
            regulation_id=regulation.id,
            regulation_version_id=regulation_version_id,
            applicability_scope=scope,
            linked_program_ids=evaluation.linked_program_ids,
            audit_study_program_id=audit_program_id,
        )

    def _authorize_resolved_scope(
        self,
        *,
        actor: HumanPrincipal,
        auth_ctx: _UploadAuthContext | None,
    ) -> _UploadAuthContext:
        if auth_ctx is None:
            if not self._has_any_upload_capability(actor):
                raise CoordinatorAuthorizationError(
                    "Platform administrator or active program coordinator role is required.",
                    error_code="COORDINATOR_ROLE_REQUIRED",
                )
            raise EntityNotFoundError(
                "Target RegulationVersion was not found.",
                error_code="REGULATION_VERSION_NOT_FOUND",
            )

        if auth_ctx.applicability_scope == ApplicabilityScope.INSTITUTION_WIDE:
            self._policy.require_institution_wide_write_access(actor)
        else:
            self._policy.require_multi_program_write_access(
                actor,
                study_program_ids=auth_ctx.linked_program_ids,
            )
        return auth_ctx

    def _try_record_outcome_audit(
        self,
        *,
        actor: HumanPrincipal,
        request_id: str | None,
        regulation_version_id: uuid.UUID,
        outcome: AuditOutcome,
        error_code: str,
        auth_ctx: _UploadAuthContext | None,
        document_type: DocumentType,
        language: str,
    ) -> None:
        try:
            audit_actor = AuditActorContext.from_human_principal(actor, request_id=request_id)
            meta: dict[str, object] = {
                "regulation_version_id": regulation_version_id,
                "document_type": document_type.value,
                "language": language,
                "error_code": error_code,
            }
            if auth_ctx is not None:
                meta["regulation_id"] = auth_ctx.regulation_id
                meta["applicability_scope"] = auth_ctx.applicability_scope.value

            with db_session(self._session_factory) as session:  # type: ignore[arg-type]
                self._security_audit_service.record_event(
                    session,
                    actor=audit_actor,
                    action="document.uploaded",
                    resource_type="regulation_version",
                    resource_id=regulation_version_id,
                    institution_id=auth_ctx.institution_id if auth_ctx is not None else None,
                    study_program_id=(
                        auth_ctx.audit_study_program_id if auth_ctx is not None else None
                    ),
                    outcome=outcome,
                    metadata=meta,
                )
                session.commit()
        except Exception as exc:
            logger.warning(
                "Could not record document upload failure audit event (error=%s).",
                type(exc).__name__,
            )

    def _authorize_preflight(
        self,
        *,
        actor: HumanPrincipal,
        request_id: str | None,
        regulation_version_id: uuid.UUID,
        document_type: DocumentType,
        language: str,
    ) -> tuple[HumanPrincipal, _UploadAuthContext]:
        resolved_ctx: _UploadAuthContext | None = None
        refreshed_actor: HumanPrincipal | None = None
        try:
            with db_session(self._session_factory) as session:  # type: ignore[arg-type]
                refreshed_actor = self._refresh_human_principal(
                    session,
                    actor=actor,
                    lock_for_registration=False,
                )
                resolved_ctx = self._inspect_upload_scope(
                    session,
                    regulation_version_id=regulation_version_id,
                    lock_regulation=False,
                )
                authorized_ctx = self._authorize_resolved_scope(
                    actor=refreshed_actor,
                    auth_ctx=resolved_ctx,
                )
                return refreshed_actor, authorized_ctx
        except (AuthenticationError, AuthorizationError) as exc:
            self._try_record_outcome_audit(
                actor=refreshed_actor or actor,
                request_id=request_id,
                regulation_version_id=regulation_version_id,
                outcome=AuditOutcome.DENIED,
                error_code=exc.error_code,
                auth_ctx=resolved_ctx,
                document_type=document_type,
                language=language,
            )
            raise
        except ServiceError as exc:
            self._try_record_outcome_audit(
                actor=refreshed_actor or actor,
                request_id=request_id,
                regulation_version_id=regulation_version_id,
                outcome=AuditOutcome.FAILED,
                error_code=exc.error_code,
                auth_ctx=resolved_ctx,
                document_type=document_type,
                language=language,
            )
            raise
        except SQLAlchemyError as exc:
            raise UploadOrchestrationError(
                "Authorization lookup failed due to a database error.",
                error_code="AUTHORIZATION_DB_ERROR",
            ) from exc

    def _commit_durable_intent(
        self,
        *,
        upload_id: uuid.UUID,
        source_document_id: uuid.UUID,
        regulation_version_id: uuid.UUID,
        storage_key: str,
        expected_sha256: str,
        worker_id: str,
        actor: HumanPrincipal | None = None,
    ) -> tuple[HumanPrincipal | None, _UploadAuthContext | None]:
        try:
            with db_session(self._session_factory) as session:  # type: ignore[arg-type]
                auth_ctx: _UploadAuthContext | None = None
                refreshed_actor: HumanPrincipal | None = actor
                if actor is not None:
                    refreshed_actor = self._refresh_human_principal(
                        session,
                        actor=actor,
                        lock_for_registration=False,
                    )
                    auth_ctx = self._authorize_resolved_scope(
                        actor=refreshed_actor,
                        auth_ctx=self._inspect_upload_scope(
                            session,
                            regulation_version_id=regulation_version_id,
                            lock_regulation=False,
                        ),
                    )
                else:
                    version = self._version_repo.get_by_id(session, regulation_version_id)
                    if version is None:
                        raise EntityNotFoundError(
                            f"RegulationVersion {regulation_version_id} was not found.",
                            error_code="REGULATION_VERSION_NOT_FOUND",
                        )

                existing_doc = self._document_repo.get_by_version_and_checksum(
                    session,
                    regulation_version_id,
                    expected_sha256,
                )
                if existing_doc is not None:
                    raise DuplicateRegistrationError(
                        "A document with this SHA-256 already exists for this regulation version.",
                        conflict_reason="duplicate_version_checksum",
                    )

                lease_expires_at = datetime.now(UTC) + self._lease_duration
                self._intent_service.create_promoting_intent(
                    session,
                    upload_id=upload_id,
                    regulation_version_id=regulation_version_id,
                    source_document_id=source_document_id,
                    target_storage_key=storage_key,
                    expected_sha256=expected_sha256,
                    worker_id=worker_id,
                    lease_expires_at=lease_expires_at,
                )
                session.commit()
                return refreshed_actor, auth_ctx
        except (AuthenticationError, AuthorizationError, ServiceError):
            raise
        except SQLAlchemyError as exc:
            raise UploadOrchestrationError(
                "Failed to persist durable upload intent before promotion.",
                error_code="UPLOAD_INTENT_COMMIT_FAILED",
            ) from exc

    def _try_mark_intent_failed(self, *, upload_id: uuid.UUID, worker_id: str) -> None:
        try:
            with db_session(self._session_factory) as session:  # type: ignore[arg-type]
                self._intent_service.mark_failed(session, upload_id=upload_id, worker_id=worker_id)
                session.commit()
        except (ServiceError, SQLAlchemyError) as exc:
            logger.warning(
                "Could not mark upload intent failed; leaving for recovery "
                "(upload_id=%s, error=%s).",
                upload_id,
                type(exc).__name__,
            )

    def _try_mark_intent_cleanup_pending(self, *, upload_id: uuid.UUID, worker_id: str) -> None:
        try:
            with db_session(self._session_factory) as session:  # type: ignore[arg-type]
                lease_expires_at = datetime.now(UTC) + self._lease_duration
                self._intent_service.transition_to_cleanup_pending(
                    session,
                    upload_id=upload_id,
                    worker_id=worker_id,
                    lease_expires_at=lease_expires_at,
                    expected_owner_worker_id=worker_id,
                )
                session.commit()
        except (ServiceError, SQLAlchemyError) as exc:
            logger.warning(
                "Could not move upload intent to cleanup_pending; leaving for recovery "
                "(upload_id=%s, error=%s).",
                upload_id,
                type(exc).__name__,
            )

    def _recover_ambiguous_commit(
        self,
        *,
        upload_id: uuid.UUID,
        source_document_id: uuid.UUID,
        regulation_version_id: uuid.UUID,
        storage_key: str,
        staged_sha256: str,
        staged_size_bytes: int,
        promotion_status: PromotionStatus,
    ) -> UploadRegistrationResult:
        """Inspect fresh DB state after an ambiguous Transaction A `commit()` failure."""
        try:
            with db_session(self._session_factory) as session:  # type: ignore[arg-type]
                reconciled_ok = False
                try:
                    self._intent_service.reconcile_registered_from_existing_document(
                        session,
                        upload_id=upload_id,
                    )
                    session.commit()
                    reconciled_ok = True
                except InvalidStateTransitionError:
                    current_intent = self._intent_repo.get_by_id(
                        session, upload_id, populate_existing=True
                    )
                    if (
                        current_intent is not None
                        and current_intent.status == UploadIntentStatus.REGISTERED.value
                    ):
                        reconciled_ok = True

                if not reconciled_ok:
                    raise AmbiguousRegistrationError(
                        "Transaction A outcome remains ambiguous; preserving permanent file and "
                        "upload intent for reconciliation."
                    )

                doc = self._document_repo.get_by_id(session, source_document_id)
                if (
                    doc is None
                    or doc.id != source_document_id
                    or doc.regulation_version_id != regulation_version_id
                    or doc.storage_key != storage_key
                    or doc.sha256_checksum != staged_sha256
                ):
                    raise AmbiguousRegistrationError(
                        "Registered document identity could not be verified after commit error."
                    )

                jobs = self._job_repo.list_for_document(session, doc.id)
                job_id = jobs[0].id if jobs else None
                return UploadRegistrationResult(
                    upload_id=upload_id,
                    source_document_id=doc.id,
                    ingestion_job_id=job_id,
                    regulation_version_id=regulation_version_id,
                    storage_key=storage_key,
                    sha256_checksum=staged_sha256,
                    size_bytes=staged_size_bytes,
                    promotion_status=promotion_status,
                    reconciled=True,
                )
        except AmbiguousRegistrationError:
            raise
        except (ServiceError, SQLAlchemyError) as exc:
            raise AmbiguousRegistrationError(
                "Transaction A outcome could not be verified safely; preserving permanent file "
                "and upload intent for recovery."
            ) from exc

    def upload_and_register(
        self,
        *,
        regulation_version_id: uuid.UUID,
        language: str,
        document_type: DocumentType | str,
        original_filename: str,
        chunks: Iterable[bytes],
        max_bytes: int | None = None,
        actor: HumanPrincipal | None = None,
        request_id: str | None = None,
    ) -> UploadRegistrationResult:
        """Stream, validate, authorize, commit intent, promote, verify, and run Transaction A."""
        if not isinstance(regulation_version_id, uuid.UUID):
            raise RegistrationIntegrityError("regulation_version_id must be a UUID.")
        if not isinstance(language, str) or language.strip().lower() not in SUPPORTED_LANGUAGES:
            allowed = ", ".join(sorted(SUPPORTED_LANGUAGES))
            raise RegistrationIntegrityError(f"Unsupported language; expected one of: {allowed}.")
        normalized_language = language.strip().lower()

        try:
            normalized_doc_type = DocumentType(document_type)
        except ValueError as exc:
            raise RegistrationIntegrityError("Unsupported document_type.") from exc

        display_filename = normalize_original_filename(original_filename)
        if isinstance(chunks, (str, bytes, bytearray, memoryview)) or not isinstance(
            chunks, Iterable
        ):
            raise InvalidUploadError(
                "chunks must be an iterable of byte chunks, not a single bytes or str object."
            )

        effective_max_bytes = self._resolve_max_bytes(max_bytes)

        auth_ctx: _UploadAuthContext | None = None
        current_actor: HumanPrincipal | None = actor
        if actor is not None:
            # 0. Short read-only preflight auth/scope check BEFORE streaming bytes or files.
            current_actor, auth_ctx = self._authorize_preflight(
                actor=actor,
                request_id=request_id,
                regulation_version_id=regulation_version_id,
                document_type=normalized_doc_type,
                language=normalized_language,
            )

        upload_id = uuid.uuid4()
        source_document_id = upload_id
        worker_id = f"upload-{upload_id}"
        storage_key = f"documents/{regulation_version_id}/{source_document_id}.pdf"

        staging_session = self._storage.create_staging_session(
            upload_id=upload_id,
            max_bytes=effective_max_bytes,
        )
        durable_intent_committed = False
        promoted_created_new = False
        promotion_result: PromotionResult | None = None

        try:
            # 1. Stream & validate payload in staging (zero open DB transactions).
            staged_meta = self._stage_and_finalize(staging_session, chunks=chunks)

            # 2. Re-check fresh DB auth/scope + duplicate check + durable UploadIntent short DB tx.
            refreshed_actor, refreshed_ctx = self._commit_durable_intent(
                upload_id=upload_id,
                source_document_id=source_document_id,
                regulation_version_id=regulation_version_id,
                storage_key=storage_key,
                expected_sha256=staged_meta.sha256,
                worker_id=worker_id,
                actor=current_actor,
            )
            if refreshed_actor is not None:
                current_actor = refreshed_actor
            if refreshed_ctx is not None:
                auth_ctx = refreshed_ctx
            durable_intent_committed = True

            # 3. Promote to permanent storage & verify SHA-256 (zero open DB transactions).
            promotion_result = self._storage.promote_staged_upload(
                staging_session,
                storage_key=storage_key,
                expected_sha256=staged_meta.sha256,
                cleanup_staged_payload=False,
            )
            promoted_created_new = promotion_result.created

            if promotion_result.status not in {
                PromotionStatus.PROMOTED,
                PromotionStatus.DUPLICATE_IDENTICAL,
            }:
                raise ChecksumMismatchError(
                    "Permanent storage key already holds a file with a different SHA-256.",
                    error_code="PERMANENT_STORAGE_CHECKSUM_CONFLICT",
                )

            verify_result = self._storage.verify_permanent_file(
                storage_key,
                expected_sha256=staged_meta.sha256,
            )
            if (
                not verify_result.exists
                or not verify_result.checksum_matches
                or verify_result.actual_sha256 != staged_meta.sha256
            ):
                raise ChecksumMismatchError(
                    "Promoted permanent PDF failed SHA-256 verification.",
                    error_code="PERMANENT_VERIFICATION_FAILED",
                )

            # 4. Transaction A atomic DB registration + lock-guarded auth + audit (no file I/O).
            commit_attempted = False
            try:
                with db_session(self._session_factory) as session:  # type: ignore[arg-type]
                    audit_actor_ctx: AuditActorContext | None = None
                    if current_actor is not None:
                        locked_actor = self._refresh_human_principal(
                            session,
                            actor=current_actor,
                            lock_for_registration=True,
                        )
                        current_actor = locked_actor
                        auth_ctx = self._authorize_resolved_scope(
                            actor=locked_actor,
                            auth_ctx=self._inspect_upload_scope(
                                session,
                                regulation_version_id=regulation_version_id,
                                lock_regulation=True,
                            ),
                        )
                        audit_actor_ctx = AuditActorContext.from_human_principal(
                            locked_actor,
                            request_id=request_id,
                        )
                    tx_a = self._registration_service.register_uploaded_document(
                        session,
                        upload_id=upload_id,
                        expected_worker_id=worker_id,
                        regulation_version_id=regulation_version_id,
                        language=normalized_language,
                        document_type=normalized_doc_type,
                        original_filename=display_filename,
                        storage_key=storage_key,
                        sha256_checksum=staged_meta.sha256,
                        audit_actor=audit_actor_ctx,
                        audit_institution_id=(
                            auth_ctx.institution_id if auth_ctx is not None else None
                        ),
                        audit_study_program_id=(
                            auth_ctx.audit_study_program_id if auth_ctx is not None else None
                        ),
                        audit_regulation_id=(
                            auth_ctx.regulation_id if auth_ctx is not None else None
                        ),
                        audit_applicability_scope=(
                            auth_ctx.applicability_scope.value if auth_ctx is not None else None
                        ),
                        audit_size_bytes=staged_meta.size_bytes,
                    )
                    commit_attempted = True
                    session.commit()
            except SQLAlchemyError:
                if not commit_attempted:
                    raise
                reconciled = self._recover_ambiguous_commit(
                    upload_id=upload_id,
                    source_document_id=source_document_id,
                    regulation_version_id=regulation_version_id,
                    storage_key=storage_key,
                    staged_sha256=staged_meta.sha256,
                    staged_size_bytes=staged_meta.size_bytes,
                    promotion_status=promotion_result.status,
                )
                self._safe_cleanup_staging_payload(staging_session, upload_id=upload_id)
                return reconciled

            self._safe_cleanup_staging_payload(staging_session, upload_id=upload_id)
            return UploadRegistrationResult(
                upload_id=tx_a.upload_intent.id,
                source_document_id=tx_a.source_document.id,
                ingestion_job_id=tx_a.ingestion_job.id,
                regulation_version_id=regulation_version_id,
                storage_key=tx_a.source_document.storage_key,
                sha256_checksum=tx_a.source_document.sha256_checksum,
                size_bytes=staged_meta.size_bytes,
                promotion_status=promotion_result.status,
                reconciled=False,
            )

        except AmbiguousRegistrationError:
            self._safe_cleanup_staging_payload(staging_session, upload_id=upload_id)
            raise
        except (AuthenticationError, AuthorizationError, ServiceError, StorageError) as exc:
            if durable_intent_committed:
                if promotion_result is None:
                    # Promotion failed before creating target -> safe to mark failed if leased.
                    self._try_mark_intent_failed(upload_id=upload_id, worker_id=worker_id)
                elif not isinstance(exc, (LeaseOwnershipError, InvalidStateTransitionError)):
                    if promoted_created_new:
                        # Promoted a new unreferenced PDF and Transaction A failed cleanly.
                        self._try_mark_intent_cleanup_pending(
                            upload_id=upload_id,
                            worker_id=worker_id,
                        )
                    elif promotion_result.status == PromotionStatus.CONFLICT_CHECKSUM_MISMATCH:
                        # Existing permanent target differs; never mark for cleanup.
                        self._try_mark_intent_failed(upload_id=upload_id, worker_id=worker_id)
            self._safe_cleanup_staging_payload(staging_session, upload_id=upload_id)
            if current_actor is not None:
                self._try_record_outcome_audit(
                    actor=current_actor,
                    request_id=request_id,
                    regulation_version_id=regulation_version_id,
                    outcome=(
                        AuditOutcome.DENIED
                        if isinstance(exc, (AuthenticationError, AuthorizationError))
                        else AuditOutcome.FAILED
                    ),
                    error_code=getattr(exc, "error_code", type(exc).__name__),
                    auth_ctx=auth_ctx,
                    document_type=normalized_doc_type,
                    language=normalized_language,
                )
            raise
        except SQLAlchemyError as exc:
            if durable_intent_committed and promoted_created_new:
                self._try_mark_intent_cleanup_pending(upload_id=upload_id, worker_id=worker_id)
            elif durable_intent_committed and promotion_result is None:
                self._try_mark_intent_failed(upload_id=upload_id, worker_id=worker_id)
            self._safe_cleanup_staging_payload(staging_session, upload_id=upload_id)
            if current_actor is not None:
                self._try_record_outcome_audit(
                    actor=current_actor,
                    request_id=request_id,
                    regulation_version_id=regulation_version_id,
                    outcome=AuditOutcome.FAILED,
                    error_code="REGISTRATION_DB_ERROR",
                    auth_ctx=auth_ctx,
                    document_type=normalized_doc_type,
                    language=normalized_language,
                )
            raise UploadOrchestrationError(
                "Upload registration failed due to a database error.",
                error_code="REGISTRATION_DB_ERROR",
            ) from exc
        except Exception:
            if not durable_intent_committed:
                self._safe_cleanup_staging_payload(staging_session, upload_id=upload_id)
            else:
                self._safe_cleanup_staging_payload(staging_session, upload_id=upload_id)
            raise
        finally:
            self._safe_close_staging_session(staging_session, upload_id=upload_id)
