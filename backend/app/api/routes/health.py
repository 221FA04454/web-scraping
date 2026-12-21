"""Health check endpoints for API, PostgreSQL, Redis, Storage, and Celery worker."""

import logging

import redis
from fastapi import APIRouter, Response, status
from pydantic import BaseModel

from app.core.config import Settings, get_settings
from app.db.session import check_database_health
from app.storage.factory import get_storage_backend
from app.worker.celery_app import check_worker_health

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


class DependencyStatus(BaseModel):
    """Health status for an individual infrastructure dependency."""

    healthy: bool
    detail: str


class HealthResponse(BaseModel):
    """Aggregated platform health status response."""

    status: str
    service: str
    version: str
    environment: str
    dependencies: dict[str, DependencyStatus]


def check_redis_health(settings: Settings) -> tuple[bool, str]:
    """Verify Redis connectivity with PING."""
    try:
        client = redis.Redis.from_url(
            settings.effective_redis_url,
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
        )
        try:
            if client.ping():
                return True, "ok"
            return False, "ping returned false"
        finally:
            client.close()
    except Exception as exc:
        logger.warning("Redis health check failed: %s", exc)
        return False, str(exc)


def _collect_dependency_statuses(settings: Settings) -> dict[str, DependencyStatus]:
    db_ok, db_detail = check_database_health()
    redis_ok, redis_detail = check_redis_health(settings)

    try:
        storage_backend = get_storage_backend(settings)
        storage_ok, storage_detail = storage_backend.health_check()
    except Exception as exc:
        storage_ok, storage_detail = False, str(exc)

    worker_ok, worker_detail = check_worker_health(timeout=1.0)

    return {
        "database": DependencyStatus(healthy=db_ok, detail=db_detail),
        "redis": DependencyStatus(healthy=redis_ok, detail=redis_detail),
        "storage": DependencyStatus(healthy=storage_ok, detail=storage_detail),
        "worker": DependencyStatus(healthy=worker_ok, detail=worker_detail),
    }


@router.get("/health/live", response_model=dict[str, str])
def liveness() -> dict[str, str]:
    """Lightweight liveness probe confirming the API process is responsive."""
    return {"status": "ok"}


@router.get("/health/ready", response_model=HealthResponse)
def readiness(response: Response) -> HealthResponse:
    """Readiness probe requiring database, Redis, and storage to be healthy."""
    settings = get_settings()
    deps = _collect_dependency_statuses(settings)
    critical_ok = (
        deps["database"].healthy and deps["redis"].healthy and deps["storage"].healthy
    )
    if not critical_ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    overall = "ok" if (critical_ok and deps["worker"].healthy) else (
        "degraded" if critical_ok else "unhealthy"
    )
    return HealthResponse(
        status=overall,
        service=settings.APP_NAME,
        version="2.0.0",
        environment=settings.APP_ENV,
        dependencies=deps,
    )


@router.get("/health", response_model=HealthResponse)
def health_overview() -> HealthResponse:
    """Detailed health overview for API, PostgreSQL, Redis, Storage, and Celery worker."""
    settings = get_settings()
    deps = _collect_dependency_statuses(settings)
    critical_ok = (
        deps["database"].healthy and deps["redis"].healthy and deps["storage"].healthy
    )
    overall = "ok" if (critical_ok and deps["worker"].healthy) else (
        "degraded" if critical_ok else "unhealthy"
    )
    return HealthResponse(
        status=overall,
        service=settings.APP_NAME,
        version="2.0.0",
        environment=settings.APP_ENV,
        dependencies=deps,
    )

