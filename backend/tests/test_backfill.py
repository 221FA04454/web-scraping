"""Tests for 0003 legacy data backfill idempotency and duplicate URL handling."""

import importlib.util
from pathlib import Path
import uuid

from alembic import context
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.engine import Engine


def _load_backfill_module():
    path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0003_legacy_data_backfill.py"
    )
    spec = importlib.util.spec_from_file_location("migration_0003", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_legacy_backfill_handles_duplicate_urls_and_is_idempotent(
    sqlite_engine: Engine,
    monkeypatch,
) -> None:
    """Verify 0003 handles multiple legacy crawl_jobs with the same URL without FK errors."""
    backfill = _load_backfill_module()
    monkeypatch.setattr(context, "is_offline_mode", lambda: False)

    with sqlite_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE crawl_jobs ("
                "id TEXT PRIMARY KEY, url TEXT NOT NULL, status TEXT NOT NULL, "
                "title TEXT, raw_content_path TEXT, pdf_path TEXT, error_message TEXT, "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO crawl_jobs (id, url, status, title, raw_content_path, created_at, updated_at) "
                "VALUES "
                "(:id1, 'https://help.sap.com/doc/a', 'completed', 'Doc A', 'raw/a1.html', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'), "
                "(:id2, 'https://help.sap.com/doc/a', 'completed', 'Doc A', 'raw/a2.html', '2026-01-02T00:00:00Z', '2026-01-02T00:00:00Z')"
            ),
            {"id1": str(uuid.uuid4()), "id2": str(uuid.uuid4())},
        )

    with sqlite_engine.begin() as conn:
        mc = MigrationContext.configure(conn)
        with Operations.context(mc):
            backfill.upgrade()
            # Run a second time to verify idempotency
            backfill.upgrade()

    with sqlite_engine.connect() as conn:
        doc_count = conn.execute(text("SELECT COUNT(*) FROM documents")).scalar_one()
        ver_count = conn.execute(text("SELECT COUNT(*) FROM document_versions")).scalar_one()
        job_count = conn.execute(text("SELECT COUNT(*) FROM processing_jobs")).scalar_one()
        versions = conn.execute(
            text("SELECT version_number FROM document_versions ORDER BY version_number")
        ).scalars().all()

    assert doc_count == 1
    assert ver_count == 2
    assert job_count == 2
    assert versions == [1, 2]

