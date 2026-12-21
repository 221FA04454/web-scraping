"""Sprint 1 REST API endpoints for SAP Product Catalogue, Releases, Topics, and Source Registry."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_api_key
from app.db.session import get_db
from app.models.enums import SourceAccessStatus
from app.models.ingestion import Source, SourceRelease, SourceTopic
from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic
from app.schemas.catalogue import (
    RegistrySourceResponse,
    SapProductCreate,
    SapProductResponse,
    SapReleaseCreate,
    SapReleaseResponse,
    SapTopicCreate,
    SapTopicResponse,
    SourceAccessStatusResponse,
)

router = APIRouter(prefix="/sap", tags=["sap-catalogue"])


@router.get("/products", response_model=list[SapProductResponse])
def list_sap_products(
    active_only: bool = True,
    db: Session = Depends(get_db),
) -> list[SapProduct]:
    """List SAP products in the catalogue."""
    stmt = select(SapProduct).order_by(SapProduct.name)
    if active_only:
        stmt = stmt.where(SapProduct.is_active.is_(True))
    return list(db.scalars(stmt).all())


@router.post(
    "/products",
    response_model=SapProductResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_api_key)],
)
def create_sap_product(payload: SapProductCreate, db: Session = Depends(get_db)) -> SapProduct:
    """Register a new SAP product in the catalogue."""
    existing = db.scalar(select(SapProduct).where(SapProduct.code == payload.code))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"SAP product code '{payload.code}' already exists.",
        )
    prod = SapProduct(id=uuid.uuid4(), **payload.model_dump())
    db.add(prod)
    db.commit()
    db.refresh(prod)
    return prod


@router.get("/products/{product_id}/releases", response_model=list[SapReleaseResponse])
def list_product_releases(
    product_id: uuid.UUID,
    active_only: bool = True,
    db: Session = Depends(get_db),
) -> list[SapRelease]:
    """List registered releases for a specific SAP product."""
    prod = db.get(SapProduct, product_id)
    if prod is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SAP product not found.")
    stmt = (
        select(SapRelease)
        .where(SapRelease.product_id == product_id)
        .order_by(SapRelease.is_default.desc(), SapRelease.code.desc())
    )
    if active_only:
        stmt = stmt.where(SapRelease.is_active.is_(True))
    return list(db.scalars(stmt).all())


@router.post(
    "/products/{product_id}/releases",
    response_model=SapReleaseResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_api_key)],
)
def create_product_release(
    product_id: uuid.UUID,
    payload: SapReleaseCreate,
    db: Session = Depends(get_db),
) -> SapRelease:
    """Register a new release for an SAP product."""
    prod = db.get(SapProduct, product_id)
    if prod is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SAP product not found.")
    existing = db.scalar(
        select(SapRelease).where(
            SapRelease.product_id == product_id,
            SapRelease.code == payload.code,
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Release '{payload.code}' already exists for product '{prod.code}'.",
        )
    rel = SapRelease(id=uuid.uuid4(), product_id=product_id, **payload.model_dump())
    db.add(rel)
    db.commit()
    db.refresh(rel)
    return rel


@router.get("/topics", response_model=list[SapTopicResponse])
def list_sap_topics(
    product_id: uuid.UUID | None = None,
    release_id: uuid.UUID | None = None,
    parent_topic_id: uuid.UUID | None = None,
    topic_type: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[SapTopic]:
    """List SAP topics or subtopics filtered by product, release, or parent topic."""
    stmt = select(SapTopic).where(SapTopic.is_active.is_(True)).order_by(SapTopic.sort_order, SapTopic.name)
    if product_id is not None:
        stmt = stmt.where(SapTopic.product_id == product_id)
    if release_id is not None:
        stmt = stmt.where(SapTopic.release_id == release_id)
    if parent_topic_id is not None:
        stmt = stmt.where(SapTopic.parent_topic_id == parent_topic_id)
    if topic_type:
        stmt = stmt.where(SapTopic.topic_type == topic_type)
    return list(db.scalars(stmt).all())


@router.get("/topics/{topic_id}/subtopics", response_model=list[SapTopicResponse])
def list_topic_subtopics(topic_id: uuid.UUID, db: Session = Depends(get_db)) -> list[SapTopic]:
    """List child subtopics for a given parent topic."""
    parent = db.get(SapTopic, topic_id)
    if parent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SAP topic not found.")
    stmt = (
        select(SapTopic)
        .where(SapTopic.parent_topic_id == topic_id, SapTopic.is_active.is_(True))
        .order_by(SapTopic.sort_order, SapTopic.name)
    )
    return list(db.scalars(stmt).all())


@router.post(
    "/topics",
    response_model=SapTopicResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_api_key)],
)
def create_sap_topic(payload: SapTopicCreate, db: Session = Depends(get_db)) -> SapTopic:
    """Create a new SAP topic or subtopic."""
    existing = db.scalar(select(SapTopic).where(SapTopic.code == payload.code))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"SAP topic code '{payload.code}' already exists.",
        )
    if payload.parent_topic_id is not None and db.get(SapTopic, payload.parent_topic_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Parent topic not found.")
    topic = SapTopic(id=uuid.uuid4(), **payload.model_dump())
    db.add(topic)
    db.commit()
    db.refresh(topic)
    return topic


@router.get("/sources", response_model=list[RegistrySourceResponse])
def list_registry_sources(
    product_id: uuid.UUID | None = None,
    release_id: uuid.UUID | None = None,
    topic_id: uuid.UUID | None = None,
    db: Session = Depends(get_db),
) -> list[RegistrySourceResponse]:
    """List registered SAP sources with their associated releases, topics, and access status."""
    stmt = (
        select(Source)
        .options(
            selectinload(Source.release_links).selectinload(SourceRelease.release),
            selectinload(Source.topic_links).selectinload(SourceTopic.topic),
        )
        .order_by(Source.created_at.desc())
    )
    if product_id is not None:
        stmt = stmt.where(Source.product_id == product_id)
    if release_id is not None:
        stmt = stmt.where(Source.release_links.any(SourceRelease.release_id == release_id))
    if topic_id is not None:
        stmt = stmt.where(Source.topic_links.any(SourceTopic.topic_id == topic_id))

    sources = list(db.scalars(stmt).all())
    return [
        RegistrySourceResponse(
            id=s.id,
            name=s.name,
            base_url=s.base_url,
            product_id=s.product_id,
            sap_product_category=s.sap_product_category,
            source_type=s.source_type,
            acquisition_method=s.acquisition_method,
            respect_robots_txt=s.respect_robots_txt,
            access_status=s.access_status,
            health_status=s.health_status,
            last_validated_at=s.last_validated_at,
            last_collected_at=s.last_collected_at,
            last_error=s.last_error,
            is_active=s.is_active,
            releases=[rl.release.code for rl in s.release_links if rl.release is not None],
            topics=[tl.topic.code for tl in s.topic_links if tl.topic is not None],
        )
        for s in sources
    ]


@router.get("/sources/{source_id}/access-status", response_model=SourceAccessStatusResponse)
def get_source_access_status(
    source_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> SourceAccessStatusResponse:
    """Retrieve access policy and robots.txt restriction status for a registered source."""
    src = db.get(Source, source_id)
    if src is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found.")

    note_map = {
        SourceAccessStatus.ACCESSIBLE.value: "Source is accessible under configured acquisition method.",
        SourceAccessStatus.RESTRICTED_ROBOTS.value: "Automated web crawling is restricted by robots.txt; use approved API, official download, or user upload.",
        SourceAccessStatus.AUTH_REQUIRED.value: "Authentication or SAP S-User credentials required; automated bypass is disabled.",
        SourceAccessStatus.UNAVAILABLE.value: "Source endpoint is currently unavailable.",
        SourceAccessStatus.UNKNOWN.value: "Source access status has not been validated yet.",
    }
    return SourceAccessStatusResponse(
        source_id=src.id,
        name=src.name,
        base_url=src.base_url,
        acquisition_method=src.acquisition_method,
        respect_robots_txt=src.respect_robots_txt,
        access_status=src.access_status,
        last_validated_at=src.last_validated_at,
        last_error=src.last_error,
        restriction_note=note_map.get(src.access_status, "Status unknown."),
    )

