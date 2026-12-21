"""Tests for FastAPI health check endpoints."""

from fastapi.testclient import TestClient

from app.api.routes import health as health_routes
from app.main import app


class _HealthyStorage:
    def health_check(self) -> tuple[bool, str]:
        return True, "ok (local)"


def test_health_live() -> None:
    """Verify /health/live returns 200 OK."""
    client = TestClient(app)
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_ready_all_healthy(monkeypatch) -> None:
    """Verify /health/ready returns 200 when DB, Redis, and Storage are healthy."""
    monkeypatch.setattr(health_routes, "check_database_health", lambda: (True, "ok"))
    monkeypatch.setattr(health_routes, "check_redis_health", lambda _s: (True, "ok"))
    monkeypatch.setattr(health_routes, "get_storage_backend", lambda _s: _HealthyStorage())
    monkeypatch.setattr(health_routes, "check_worker_health", lambda timeout=1.0: (True, "ok"))

    client = TestClient(app)
    response = client.get("/health/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["dependencies"]["database"]["healthy"] is True
    assert body["dependencies"]["redis"]["healthy"] is True
    assert body["dependencies"]["storage"]["healthy"] is True
    assert body["dependencies"]["worker"]["healthy"] is True


def test_health_ready_returns_503_when_db_down(monkeypatch) -> None:
    """Verify /health/ready returns 503 when a critical dependency fails."""
    monkeypatch.setattr(
        health_routes,
        "check_database_health",
        lambda: (False, "connection refused"),
    )
    monkeypatch.setattr(health_routes, "check_redis_health", lambda _s: (True, "ok"))
    monkeypatch.setattr(health_routes, "get_storage_backend", lambda _s: _HealthyStorage())
    monkeypatch.setattr(health_routes, "check_worker_health", lambda timeout=1.0: (False, "offline"))

    client = TestClient(app)
    response = client.get("/health/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unhealthy"
    assert body["dependencies"]["database"]["healthy"] is False

