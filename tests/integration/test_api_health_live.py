"""Integration tests for FastAPI health endpoints against live PostgreSQL 15."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from studyreg.main import create_app

pytestmark = pytest.mark.integration


def test_live_fastapi_health_endpoints() -> None:
    """TestClient with lifespan reports 200 for both /health/live and /health/ready."""
    app = create_app()
    with TestClient(app) as client:
        live_resp = client.get("/health/live")
        assert live_resp.status_code == 200
        live_body = live_resp.json()
        assert live_body["status"] == "ok"

        ready_resp = client.get("/health/ready")
        assert ready_resp.status_code == 200
        ready_body = ready_resp.json()
        assert ready_body == {
            "status": "healthy",
            "database": "studyreg_ai",
            "schema": "studyreg",
            "vector_extension_version": "1.0.0",
            "embedding_dimension": 384,
            "error_code": None,
        }
        assert "diagnostic" not in ready_body
