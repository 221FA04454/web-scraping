"""Explicit, idempotent CLI command to seed the SAP Product Catalogue and Source Registry.

Usage (inside the backend/api container after `alembic upgrade head`):
    python -m app.cli.seed_sap_catalogue
"""

from dataclasses import asdict
import json
import logging
import sys

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.session import SessionLocal
from app.services.sap_catalogue import SeedSummary, ensure_sap_catalogue_seeded

logger = logging.getLogger(__name__)


def run_seed() -> SeedSummary:
    """Execute idempotent SAP catalogue seeding inside an explicit DB transaction."""
    db = SessionLocal()
    try:
        summary = ensure_sap_catalogue_seeded(db)
        logger.info("SAP catalogue seeded successfully: %s", asdict(summary))
        return summary
    except Exception:
        db.rollback()
        logger.exception("SAP catalogue seeding failed; transaction rolled back.")
        raise
    finally:
        db.close()


def main() -> int:
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)
    try:
        summary = run_seed()
        print(json.dumps(asdict(summary), indent=2))
        return 0
    except Exception as exc:
        print(f"Error seeding SAP catalogue: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

