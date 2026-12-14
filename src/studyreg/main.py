"""Application entry point for StudyReg AI (`uvicorn studyreg.main:create_app --factory`)."""

from __future__ import annotations

from studyreg.api.main import create_app

__all__ = ["create_app"]
