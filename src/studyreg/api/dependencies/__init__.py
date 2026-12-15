"""FastAPI dependency providers for authentication and application services."""

from __future__ import annotations

from studyreg.api.dependencies.admin import (
    get_request_settings,
    require_admin,
    verify_admin_bearer_token,
)
from studyreg.api.dependencies.documents import (
    get_document_storage,
    get_upload_orchestration_service,
)

__all__ = [
    "get_document_storage",
    "get_request_settings",
    "get_upload_orchestration_service",
    "require_admin",
    "verify_admin_bearer_token",
]
