"""API route modules package."""

from __future__ import annotations

from studyreg.api.routes.admin import router as admin_router
from studyreg.api.routes.auth import router as auth_router
from studyreg.api.routes.catalog import router as catalog_router
from studyreg.api.routes.citations import router as citations_router
from studyreg.api.routes.documents import router as documents_router
from studyreg.api.routes.health import router as health_router
from studyreg.api.routes.me import router as me_router
from studyreg.api.routes.programs import router as programs_router
from studyreg.api.routes.qa import router as qa_router

__all__ = [
    "admin_router",
    "auth_router",
    "catalog_router",
    "citations_router",
    "documents_router",
    "health_router",
    "me_router",
    "programs_router",
    "qa_router",
]
