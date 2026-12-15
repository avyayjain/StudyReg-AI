"""API route modules package."""

from __future__ import annotations

from studyreg.api.routes.documents import router as documents_router
from studyreg.api.routes.health import router as health_router

__all__ = ["documents_router", "health_router"]
