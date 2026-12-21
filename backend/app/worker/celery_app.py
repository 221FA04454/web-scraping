"""Celery application configuration and Phase 1 worker health tasks."""

import logging

from celery import Celery

from app.core.config import get_settings

logger = logging.getLogger(__name__)


def create_celery_app() -> Celery:
    """Create and configure the Celery application."""
    settings = get_settings()
    app = Celery(
        "universal_sap_scraper",
        broker=settings.effective_celery_broker_url,
        backend=settings.effective_celery_result_backend,
        include=["app.worker.tasks"],
    )
    app.conf.update(
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        timezone="UTC",
        enable_utc=True,
        task_track_started=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        task_soft_time_limit=540,
        task_time_limit=600,
        worker_prefetch_multiplier=1,
        broker_connection_retry_on_startup=True,
    )
    return app


celery_app = create_celery_app()


@celery_app.task(name="worker.health_ping")
def health_ping() -> dict[str, str]:
    """Lightweight worker health check task."""
    return {"status": "ok", "service": "celery_worker"}


def check_worker_health(timeout: float = 1.5) -> tuple[bool, str]:
    """Inspect active Celery workers via broker control ping."""
    try:
        inspector = celery_app.control.inspect(timeout=timeout)
        pong = inspector.ping()
        if pong:
            workers = ", ".join(sorted(pong.keys()))
            return True, f"ok ({workers})"
        return False, "no active workers responded"
    except Exception as exc:
        logger.warning("Celery worker health check failed: %s", exc)
        return False, str(exc)

