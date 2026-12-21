# Phase 1 Operations & Architecture Guide

## Migration Plan (`0001` -> `0002` -> `0003`)

1. `0001_legacy_crawl_jobs_baseline`: Creates the legacy `crawl_jobs` baseline table.
2. `0002_new_relational_schema`: Creates all 19 core v2 tables, constraints, partial unique indexes, and the deferred composite foreign key `fk_documents_current_version_composite`.
3. `0003_legacy_data_backfill`: Idempotently backfills rows from `crawl_jobs` into `sources`, `documents`, `document_versions`, and `processing_jobs` if present. On a fresh v2 database, `crawl_jobs` is empty and the backfill safely no-ops.

### Useful Alembic Commands

```bash
# Check current revision
alembic current

# Inspect history
alembic history --verbose

# Generate offline PostgreSQL SQL without connecting to a DB
alembic upgrade head --sql

# Apply all migrations
alembic upgrade head
```

## Storage Configuration

- **Local Storage (Default):** Set `STORAGE_BACKEND=local` and `LOCAL_STORAGE_PATH=./data/storage`.
- **S3-Compatible Storage:** Set `STORAGE_BACKEND=s3`, `S3_BUCKET_NAME`, `S3_REGION`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, and optionally `S3_ENDPOINT_URL` (for MinIO/R2) and `S3_PREFIX`.

## Phase 1 Verification Status

Phase 1 is **not yet fully complete**; live infrastructure and runtime verifications remain pending.

### Consolidated Phase 1 Audit Summary

#### Verified by Automated Tests
- **Backend Test Suite:** `pytest` passed (**19 passed**, 0 failed) covering configuration, health endpoints, 19-table ORM schema/relationships, storage backends, and legacy backfill idempotency/duplicate URL handling.

#### Verified by Source Inspection
- **PostgreSQL Configuration Audit:** Passed by source inspection (`Settings.sqlalchemy_database_uri`, environment-driven `POSTGRES_*` / `DATABASE_URL`, Alembic `env.py` URL resolution, `docker-compose.yml` and `.env.example` consistency, and no legacy DB connections).
- **Redis & Celery Configuration Audit:** Passed by source inspection (environment-driven Redis broker/result backend URLs, `redis` service hostname/port alignment, JSON serialization, UTC configuration, healthchecks, and no external credentials required).
- **Storage Architecture Audit:** Passed by source inspection (local filesystem default, `StorageBackend` abstraction, path traversal protection, atomic local writes, optional S3-compatible backend, and persistent Docker `storage_data` volume).

#### Verified by Offline Tooling
- **Alembic Offline SQL Generation:** `alembic upgrade head --sql` passed for `0001` -> `0002` -> `0003`.
- **Frontend Production Build:** Initial `npm run build` passed; after a targeted upgrade of `vite` to `6.4.6` (remediating vulnerable `vite` and `esbuild` dependencies), `npm run build` passed again using Vite `6.4.6`.
- **Frontend Dependency Security Audit:** `npm audit` reported **0 vulnerabilities** following the Vite `6.4.6` upgrade.

#### Not Verified at Runtime
- **Docker Engine Live Verification:** Blocked by Docker Engine `HTTP 500`.
- **Live PostgreSQL Migrations:** Executing `alembic upgrade head` / `alembic downgrade` against a live PostgreSQL 16 instance (including live deferred composite FK and partial unique index enforcement) remains unverified.
- **Redis & Celery Runtime:** Live Redis connectivity, worker startup, and `inspect ping` / `health_ping` task execution remain unverified.
- **Docker Volume Persistence & End-to-End Runtime:** Live `storage_data` persistence across container restarts, `GET /health/ready` (`200 OK`), and the live frontend-to-backend dashboard remain unverified.
- **Real S3 Integration:** Remains optional and untested against a live S3-compatible endpoint.


