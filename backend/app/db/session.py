"""Database engine, session factory, and health check helpers."""

import logging
from collections.abc import Generator

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)


def create_db_engine(settings: Settings | None = None) -> Engine:
    """Create a SQLAlchemy engine from application settings."""
    cfg = settings or get_settings()
    uri = cfg.sqlalchemy_database_uri
    connect_args: dict[str, object] = {}
    if uri.startswith("sqlite"):
        connect_args["check_same_thread"] = False
        return create_engine(uri, echo=cfg.DB_ECHO, connect_args=connect_args)

    return create_engine(
        uri,
        echo=cfg.DB_ECHO,
        pool_size=cfg.DB_POOL_SIZE,
        max_overflow=cfg.DB_MAX_OVERFLOW,
        pool_pre_ping=True,
    )


engine = create_db_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_database_health(db_engine: Engine | None = None) -> tuple[bool, str]:
    """Verify database connectivity with a lightweight SELECT 1 query."""
    target_engine = db_engine or engine
    try:
        with target_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, "ok"
    except Exception as exc:
        logger.warning("Database health check failed: %s", exc)
        return False, str(exc)

