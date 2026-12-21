# Universal SAP Documentation Scraper v2

An architecture-led SAP documentation ingestion, preservation, PDF generation, and knowledge management platform.

**Current Status:** Phase 1 — Project Foundation, Database, and Storage.

## Architecture Overview

- **Backend:** Python 3.12, FastAPI, SQLAlchemy 2.x, Alembic, Pydantic Settings, Celery
- **Frontend:** React 18, Vite, TypeScript
- **Infrastructure:** PostgreSQL 16, Redis 7, Docker Compose
- **Storage:** `StorageBackend` abstraction with Local Filesystem (default) and optional S3-compatible object storage (`boto3`)

## Database Schema (19 Core Tables)

1. `sources`
2. `documents` (with deferred composite FK `documents(id, current_version_id) -> document_versions(document_id, id)`)
3. `document_versions`
4. `processing_jobs` (separates `status`, `current_stage`, and `outcome`)
5. `processing_history`
6. `extracted_contents`
7. `extracted_sections`
8. `extracted_images`
9. `sap_products`
10. `sap_modules`
11. `sap_topics`
12. `sap_transaction_codes`
13. `sap_tables`
14. `document_classifications` (version-specific, partial unique index for active classification)
15. `classification_transaction_codes`
16. `classification_sap_tables`
17. `review_records` (partial unique index for current review)
18. `generated_artifacts` (partial unique index for transactional latest artifact)
19. `artifact_document_versions` (provenance for aggregated PDFs)

## Quick Start

### 1. Configure Environment

```bash
cp .env.example .env
# Edit .env and set POSTGRES_PASSWORD and any S3 settings if STORAGE_BACKEND=s3
```

### 2. Start Stack with Docker Compose

```bash
docker compose up --build -d
```

### 3. Run Alembic Migrations

```bash
docker compose exec api alembic upgrade head
```

### 4. Verify Health Checks

- API Liveness: `GET http://localhost:8000/health/live`
- API Readiness: `GET http://localhost:8000/health/ready`
- Full Infrastructure Overview: `GET http://localhost:8000/health`
- Frontend Dashboard: `http://localhost:5173`

## Local Development & Testing (Backend)

```bash
cd backend
python -m venv .venv
# Activate venv, then:
pip install -r requirements-dev.txt
pytest
```

See [docs/PHASE1_OPERATIONS.md](docs/PHASE1_OPERATIONS.md) for detailed migration, storage, and troubleshooting instructions.

