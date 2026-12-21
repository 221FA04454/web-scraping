"""Documentation URL discovery API endpoints."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_api_key
from app.db.session import get_db
from app.models.enums import JobStage, JobStatus, JobType
from app.models.ingestion import DiscoveredUrl, Source
from app.models.processing import ProcessingJob
from app.schemas.ingestion import (
    DiscoveredUrlResponse,
    DiscoveryStartRequest,
    JobDetailResponse,
    JobResponse,
)
from app.worker.tasks import discover_source_task

router = APIRouter(prefix="/discovery", tags=["discovery"])


@router.post(
    "/start",
    response_model=JobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_api_key)],
)
def start_discovery(payload: DiscoveryStartRequest, db: Session = Depends(get_db)) -> ProcessingJob:
    """Queue an asynchronous URL discovery job for a registered source."""
    source = db.get(Source, payload.source_id)
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found.")
    if not source.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Source is disabled.")
    if not source.base_url:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Source has no base_url.")

    job = ProcessingJob(
        id=uuid.uuid4(),
        job_type=JobType.DISCOVER_SOURCE.value,
        idempotency_key=f"discover:{source.id}:{uuid.uuid4()}",
        status=JobStatus.QUEUED.value,
        current_stage=JobStage.PENDING.value,
        payload_json={
            "source_id": str(source.id),
            "max_depth": payload.max_depth if payload.max_depth is not None else source.max_depth,
            "max_pages": payload.max_pages if payload.max_pages is not None else source.max_pages,
            "include_sitemap": payload.include_sitemap,
            "auto_ingest": payload.auto_ingest,
        },
    )
    db.add(job)
    db.flush()

    task = discover_source_task.delay(str(job.id))
    job.celery_task_id = task.id
    db.commit()
    db.refresh(job)
    return job


@router.get("/jobs", response_model=list[JobResponse])
def list_discovery_jobs(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[ProcessingJob]:
    """List source discovery jobs."""
    stmt = (
        select(ProcessingJob)
        .where(ProcessingJob.job_type == JobType.DISCOVER_SOURCE.value)
        .order_by(ProcessingJob.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


@router.get("/jobs/{job_id}", response_model=JobDetailResponse)
def get_discovery_job(job_id: uuid.UUID, db: Session = Depends(get_db)) -> ProcessingJob:
    """Get discovery job details and processing history."""
    stmt = (
        select(ProcessingJob)
        .options(selectinload(ProcessingJob.history_entries))
        .where(
            ProcessingJob.id == job_id,
            ProcessingJob.job_type == JobType.DISCOVER_SOURCE.value,
        )
    )
    job = db.scalar(stmt)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Discovery job not found.")
    return job


@router.get("/urls", response_model=list[DiscoveredUrlResponse])
def list_discovered_urls(
    source_id: uuid.UUID | None = None,
    url_status: str | None = Query(default=None, alias="status"),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[DiscoveredUrl]:
    """List discovered documentation URLs."""
    stmt = select(DiscoveredUrl).order_by(DiscoveredUrl.created_at.desc())
    if source_id is not None:
        stmt = stmt.where(DiscoveredUrl.source_id == source_id)
    if url_status:
        stmt = stmt.where(DiscoveredUrl.status == url_status)
    return list(db.scalars(stmt.offset(skip).limit(limit)).all())

