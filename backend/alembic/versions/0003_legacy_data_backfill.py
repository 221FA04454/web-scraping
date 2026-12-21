"""Legacy data backfill from crawl_jobs into the v2 relational schema.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-21 00:02:00.000000
"""

from collections.abc import Sequence
import hashlib
import uuid

from alembic import context, op
import sqlalchemy as sa

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LEGACY_SOURCE_NAME = "legacy-crawl-jobs-v1"


def upgrade() -> None:
    """Idempotently backfill legacy crawl_jobs rows into v2 tables if any exist."""
    if context.is_offline_mode():
        return

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("crawl_jobs"):
        return

    legacy_rows = bind.execute(
        sa.text(
            "SELECT id, url, status, title, raw_content_path, pdf_path, "
            "error_message, created_at, updated_at FROM crawl_jobs"
        )
    ).mappings().all()

    if not legacy_rows:
        return

    existing_source = bind.execute(
        sa.text("SELECT id FROM sources WHERE name = :name LIMIT 1"),
        {"name": LEGACY_SOURCE_NAME},
    ).scalar()

    if existing_source is None:
        source_id = uuid.uuid4()
        bind.execute(
            sa.text(
                "INSERT INTO sources (id, name, source_type, description, is_active, respect_robots_txt, crawl_config) "
                "VALUES (:id, :name, 'url', 'Backfilled from legacy v1 crawl_jobs', true, true, '{}')"
            ).bindparams(sa.bindparam("id", type_=sa.Uuid())),
            {"id": source_id, "name": LEGACY_SOURCE_NAME},
        )
    else:
        source_id = existing_source

    for row in legacy_rows:
        doc_id = uuid.uuid5(uuid.NAMESPACE_URL, f"legacy-doc:{row['url']}")
        existing_doc = bind.execute(
            sa.text("SELECT id FROM documents WHERE id = :id").bindparams(
                sa.bindparam("id", type_=sa.Uuid())
            ),
            {"id": doc_id},
        ).scalar()

        if existing_doc is None:
            bind.execute(
                sa.text(
                    "INSERT INTO documents (id, source_id, canonical_url, title, document_type, status, created_at, updated_at) "
                    "VALUES (:id, :source_id, :url, :title, 'html', 'active', :created_at, :updated_at)"
                ).bindparams(
                    sa.bindparam("id", type_=sa.Uuid()),
                    sa.bindparam("source_id", type_=sa.Uuid()),
                ),
                {
                    "id": doc_id,
                    "source_id": source_id,
                    "url": row["url"],
                    "title": row["title"] or row["url"],
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                },
            )

        version_id = None
        if row["raw_content_path"]:
            candidate_version_id = uuid.uuid5(uuid.NAMESPACE_URL, f"legacy-ver:{row['id']}")
            existing_ver = bind.execute(
                sa.text("SELECT id FROM document_versions WHERE id = :id").bindparams(
                    sa.bindparam("id", type_=sa.Uuid())
                ),
                {"id": candidate_version_id},
            ).scalar()
            if existing_ver is not None:
                version_id = existing_ver
            else:
                synthetic_hash = hashlib.sha256(
                    f"legacy:{row['id']}:{row['raw_content_path']}".encode("utf-8")
                ).hexdigest()
                existing_by_hash = bind.execute(
                    sa.text(
                        "SELECT id FROM document_versions "
                        "WHERE document_id = :doc_id AND content_hash = :content_hash LIMIT 1"
                    ).bindparams(sa.bindparam("doc_id", type_=sa.Uuid())),
                    {"doc_id": doc_id, "content_hash": synthetic_hash},
                ).scalar()
                if existing_by_hash is not None:
                    version_id = existing_by_hash
                else:
                    next_version_number = bind.execute(
                        sa.text(
                            "SELECT COALESCE(MAX(version_number), 0) + 1 "
                            "FROM document_versions WHERE document_id = :doc_id"
                        ).bindparams(sa.bindparam("doc_id", type_=sa.Uuid())),
                        {"doc_id": doc_id},
                    ).scalar_one()
                    bind.execute(
                        sa.text(
                            "INSERT INTO document_versions "
                            "(id, document_id, version_number, content_hash, raw_storage_key, mime_type, byte_size, source_url, metadata_json, created_at, updated_at) "
                            "VALUES (:id, :document_id, :version_number, :content_hash, :raw_storage_key, 'text/html', 0, :source_url, '{}', :created_at, :updated_at)"
                        ).bindparams(
                            sa.bindparam("id", type_=sa.Uuid()),
                            sa.bindparam("document_id", type_=sa.Uuid()),
                        ),
                        {
                            "id": candidate_version_id,
                            "document_id": doc_id,
                            "version_number": next_version_number,
                            "content_hash": synthetic_hash,
                            "raw_storage_key": row["raw_content_path"],
                            "source_url": row["url"],
                            "created_at": row["created_at"],
                            "updated_at": row["updated_at"],
                        },
                    )
                    version_id = candidate_version_id

                bind.execute(
                    sa.text(
                        "UPDATE documents SET current_version_id = :ver_id WHERE id = :doc_id AND current_version_id IS NULL"
                    ).bindparams(
                        sa.bindparam("ver_id", type_=sa.Uuid()),
                        sa.bindparam("doc_id", type_=sa.Uuid()),
                    ),
                    {"ver_id": version_id, "doc_id": doc_id},
                )

        job_id = uuid.uuid5(uuid.NAMESPACE_URL, f"legacy-job:{row['id']}")
        existing_job = bind.execute(
            sa.text("SELECT id FROM processing_jobs WHERE id = :id").bindparams(
                sa.bindparam("id", type_=sa.Uuid())
            ),
            {"id": job_id},
        ).scalar()
        if existing_job is None:
            mapped_status = "completed" if row["status"] == "completed" else (
                "failed" if row["status"] == "failed" else "queued"
            )
            mapped_outcome = "succeeded" if mapped_status == "completed" else (
                "failed_permanent" if mapped_status == "failed" else None
            )
            bind.execute(
                sa.text(
                    "INSERT INTO processing_jobs "
                    "(id, document_id, document_version_id, job_type, idempotency_key, status, current_stage, outcome, attempt_count, max_attempts, error_message, payload_json, created_at, updated_at) "
                    "VALUES (:id, :doc_id, :ver_id, 'ingest_url', :idem, :status, 'finalizing', :outcome, 0, 3, :err, '{}', :created_at, :updated_at)"
                ).bindparams(
                    sa.bindparam("id", type_=sa.Uuid()),
                    sa.bindparam("doc_id", type_=sa.Uuid()),
                    sa.bindparam("ver_id", type_=sa.Uuid()),
                ),
                {
                    "id": job_id,
                    "doc_id": doc_id,
                    "ver_id": version_id,
                    "idem": f"legacy-crawl-job:{row['id']}",
                    "status": mapped_status,
                    "outcome": mapped_outcome,
                    "err": row["error_message"],
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                },
            )


def downgrade() -> None:
    """Remove backfilled legacy records identified by the legacy source and idempotency prefix."""
    if context.is_offline_mode():
        return

    bind = op.get_bind()
    bind.execute(
        sa.text("DELETE FROM processing_jobs WHERE idempotency_key LIKE 'legacy-crawl-job:%'")
    )
    legacy_source_id = bind.execute(
        sa.text("SELECT id FROM sources WHERE name = :name LIMIT 1"),
        {"name": LEGACY_SOURCE_NAME},
    ).scalar()
    if legacy_source_id is not None:
        bind.execute(
            sa.text("UPDATE documents SET current_version_id = NULL WHERE source_id = :sid"),
            {"sid": legacy_source_id},
        )
        bind.execute(
            sa.text("DELETE FROM documents WHERE source_id = :sid"),
            {"sid": legacy_source_id},
        )
        bind.execute(
            sa.text("DELETE FROM sources WHERE id = :sid"),
            {"sid": legacy_source_id},
        )

