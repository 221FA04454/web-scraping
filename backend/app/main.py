"""FastAPI application entrypoint for Universal SAP Documentation Scraper v2."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes.catalogue import router as catalogue_router
from app.api.routes.classification import router as classification_router
from app.api.routes.collections import router as collections_router
from app.api.routes.discovery import router as discovery_router
from app.api.routes.documents import router as documents_router
from app.api.routes.health import router as health_router
from app.api.routes.ingestion import router as ingestion_router
from app.api.routes.pdf import router as pdf_router
from app.api.routes.publishing import router as publishing_router
from app.api.routes.sources import router as sources_router
from app.core.config import get_settings
from app.core.logging import configure_logging

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Application startup and shutdown lifecycle."""
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)
    logger.info("Starting %s (%s)", settings.APP_NAME, settings.APP_ENV)
    yield
    logger.info("Shutting down %s", settings.APP_NAME)


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    settings = get_settings()
    application = FastAPI(
        title=settings.APP_NAME,
        version="2.0.0",
        debug=settings.DEBUG,
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.include_router(health_router)
    application.include_router(health_router, prefix=settings.API_V1_PREFIX)
    application.include_router(sources_router, prefix=settings.API_V1_PREFIX)
    application.include_router(discovery_router, prefix=settings.API_V1_PREFIX)
    application.include_router(ingestion_router, prefix=settings.API_V1_PREFIX)
    application.include_router(documents_router, prefix=settings.API_V1_PREFIX)
    application.include_router(pdf_router, prefix=settings.API_V1_PREFIX)
    application.include_router(catalogue_router, prefix=settings.API_V1_PREFIX)
    application.include_router(collections_router, prefix=settings.API_V1_PREFIX)
    application.include_router(classification_router, prefix=settings.API_V1_PREFIX)
    application.include_router(publishing_router, prefix=settings.API_V1_PREFIX)

    return application


app = create_app()

