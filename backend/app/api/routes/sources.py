"""Documentation source management API endpoints."""

import uuid
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_api_key
from app.db.session import get_db
from app.models.ingestion import Source
from app.schemas.ingestion import SourceCreate, SourceResponse, SourceUpdate
from app.services.security import SSRFError, validate_url_ssrf

router = APIRouter(prefix="/sources", tags=["sources"])


@router.get("", response_model=list[SourceResponse])
def list_sources(
    sap_product_category: str | None = None,
    is_active: bool | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[Source]:
    """List registered SAP documentation sources."""
    stmt = select(Source).order_by(Source.created_at.desc())
    if sap_product_category:
        stmt = stmt.where(Source.sap_product_category == sap_product_category)
    if is_active is not None:
        stmt = stmt.where(Source.is_active == is_active)
    return list(db.scalars(stmt.offset(skip).limit(limit)).all())


@router.post(
    "",
    response_model=SourceResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_api_key)],
)
def create_source(payload: SourceCreate, db: Session = Depends(get_db)) -> Source:
    """Register a new SAP documentation source after SSRF validation."""
    try:
        validate_url_ssrf(payload.base_url, allowed_domains=payload.allowed_domains or None, resolve_dns=False)
    except SSRFError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.message) from exc

    allowed_domains = payload.allowed_domains
    if not allowed_domains:
        host = urlparse(payload.base_url).hostname
        if host:
            allowed_domains = [host.lower()]

    source = Source(
        id=uuid.uuid4(),
        name=payload.name,
        source_type=payload.source_type.value,
        sap_product_category=payload.sap_product_category.value,
        base_url=payload.base_url,
        description=payload.description,
        is_active=payload.is_active,
        respect_robots_txt=payload.respect_robots_txt,
        max_depth=payload.max_depth,
        max_pages=payload.max_pages,
        crawl_frequency_minutes=payload.crawl_frequency_minutes,
        allowed_domains=allowed_domains,
    )
    db.add(source)
    db.commit()
    db.refresh(source)
    return source


@router.get("/{source_id}", response_model=SourceResponse)
def get_source(source_id: uuid.UUID, db: Session = Depends(get_db)) -> Source:
    """Fetch a single documentation source by ID."""
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found.")
    return source


@router.put(
    "/{source_id}",
    response_model=SourceResponse,
    dependencies=[Depends(require_api_key)],
)
def update_source(
    source_id: uuid.UUID,
    payload: SourceUpdate,
    db: Session = Depends(get_db),
) -> Source:
    """Update a documentation source configuration."""
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found.")

    update_data = payload.model_dump(exclude_unset=True)
    if "base_url" in update_data and update_data["base_url"]:
        try:
            validate_url_ssrf(
                update_data["base_url"],
                allowed_domains=update_data.get("allowed_domains") or source.allowed_domains or None,
                resolve_dns=False,
            )
        except SSRFError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.message) from exc

    if "sap_product_category" in update_data and update_data["sap_product_category"] is not None:
        update_data["sap_product_category"] = update_data["sap_product_category"].value

    for field, value in update_data.items():
        setattr(source, field, value)

    db.commit()
    db.refresh(source)
    return source


@router.delete(
    "/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_api_key)],
)
def delete_source(source_id: uuid.UUID, db: Session = Depends(get_db)) -> None:
    """Delete a documentation source."""
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found.")
    db.delete(source)
    db.commit()

