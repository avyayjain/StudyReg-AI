"""FastAPI dependency providers for authentication and application services."""

from __future__ import annotations

from studyreg.api.dependencies.admin import (
    get_request_settings,
    require_admin,
    verify_admin_bearer_token,
)
from studyreg.api.dependencies.auth import (
    get_authorization_policy,
    get_current_human_principal,
    get_current_worker_principal,
    get_human_identity_provider,
    get_identity_resolution_service,
    get_optional_principal,
    get_worker_identity_provider,
    make_program_access_dependency,
    make_worker_scope_dependency,
    require_platform_admin,
    require_program_access,
    require_program_coordinator,
)
from studyreg.api.dependencies.documents import (
    get_document_storage,
    get_upload_orchestration_service,
)
from studyreg.api.dependencies.services import (
    extract_request_id,
    get_institution_repository,
    get_membership_admin_service,
    get_program_admin_service,
    get_security_audit_service,
    get_study_program_repository,
    map_authorization_error_to_response,
    map_service_error_to_response,
)

__all__ = [
    "extract_request_id",
    "get_authorization_policy",
    "get_current_human_principal",
    "get_current_worker_principal",
    "get_document_storage",
    "get_human_identity_provider",
    "get_identity_resolution_service",
    "get_institution_repository",
    "get_membership_admin_service",
    "get_optional_principal",
    "get_program_admin_service",
    "get_request_settings",
    "get_security_audit_service",
    "get_study_program_repository",
    "get_upload_orchestration_service",
    "get_worker_identity_provider",
    "make_program_access_dependency",
    "make_worker_scope_dependency",
    "map_authorization_error_to_response",
    "map_service_error_to_response",
    "require_admin",
    "require_platform_admin",
    "require_program_access",
    "require_program_coordinator",
    "verify_admin_bearer_token",
]
