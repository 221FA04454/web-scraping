"""Ingestion jobs, statistics, and operational health API endpoints."""

import uuid

import redis
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_api_key
from app.core.config import get_settings
from app.db.session import check_database_health, get_db
from app.models.enums import (
    DiscoveredUrlStatus,
    ExtractionStatus,
    JobOutcome,
    JobStage,
    JobStatus,
    JobType,
)
from app.models.ingestion import DiscoveredUrl, Document, DocumentVersion, Source
from app.models.processing import ProcessingJob
from app.schemas.ingestion import (
    IngestionStartRequest,
    IngestionStatisticsResponse,
    JobDetailResponse,
    JobResponse,
)
from app.services.security import SSRFError, normalize_url, validate_url_ssrf
from app.storage.factory import get_storage_backend
from app.worker.celery_app import celery_app, check_worker_health
from app.worker.tasks import discover_source_task, ingest_url_task

router = APIRouter(prefix="/ingestion", tags=["ingestion"])


@router.post(
    "/start",
    response_model=list[JobResponse],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_api_key)],
)
def start_ingestion(payload: IngestionStartRequest, db: Session = Depends(get_db)) -> list[ProcessingJob]:
    """Queue asynchronous ingestion jobs for explicit URLs or pending discovered URLs."""
    source = db.get(Source, payload.source_id)
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found.")
    if not source.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Source is disabled.")

    target_urls: list[tuple[str, DiscoveredUrl | None]] = []
    explicit = ([payload.url] if payload.url else []) + list(payload.urls)
    allowed_domains = source.allowed_domains or None

    for raw_url in explicit:
        try:
            validate_url_ssrf(raw_url, allowed_domains=allowed_domains, resolve_dns=False)
        except SSRFError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.message) from exc
        target_urls.append((raw_url, None))

    if payload.ingest_pending or not explicit:
        pending_rows = db.scalars(
            select(DiscoveredUrl)
            .where(
                DiscoveredUrl.source_id == source.id,
                DiscoveredUrl.status == DiscoveredUrlStatus.PENDING.value,
            )
            .order_by(DiscoveredUrl.depth.asc(), DiscoveredUrl.created_at.asc())
            .limit(payload.limit)
        ).all()
        for row in pending_rows:
            target_urls.append((row.url, row))

    if not target_urls and source.base_url:
        try:
            validate_url_ssrf(source.base_url, allowed_domains=allowed_domains, resolve_dns=False)
        except SSRFError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.message) from exc
        target_urls.append((source.base_url, None))

    if not target_urls:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No URLs provided or pending for ingestion.",
        )

    created_jobs: list[ProcessingJob] = []
    for target_url, d_url in target_urls:
        norm = normalize_url(target_url)
        job = ProcessingJob(
            id=uuid.uuid4(),
            job_type=JobType.INGEST_URL.value,
            idempotency_key=f"ingest:{source.id}:{norm}:{uuid.uuid4()}",
            status=JobStatus.QUEUED.value,
            current_stage=JobStage.PENDING.value,
            payload_json={
                "source_id": str(source.id),
                "url": target_url,
                "discovered_url_id": str(d_url.id) if d_url else None,
            },
        )
        db.add(job)
        if d_url is not None:
            d_url.status = DiscoveredUrlStatus.QUEUED.value
        db.flush()

        task = ingest_url_task.delay(str(job.id))
        job.celery_task_id = task.id
        created_jobs.append(job)

    db.commit()
    for job in created_jobs:
        db.refresh(job)
    return created_jobs


@router.get("/jobs", response_model=list[JobResponse])
def list_ingestion_jobs(
    job_status: str | None = Query(default=None, alias="status"),
    job_type: str | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[ProcessingJob]:
    """List processing jobs with optional status and type filters."""
    stmt = select(ProcessingJob).order_by(ProcessingJob.created_at.desc())
    if job_status:
        stmt = stmt.where(ProcessingJob.status == job_status)
    if job_type:
        stmt = stmt.where(ProcessingJob.job_type == job_type)
    return list(db.scalars(stmt.offset(skip).limit(limit)).all())


@router.get("/statistics", response_model=IngestionStatisticsResponse)
def get_ingestion_statistics(db: Session = Depends(get_db)) -> IngestionStatisticsResponse:
    """Return aggregated ingestion, discovery, document, and job statistics."""
    total_sources = db.scalar(select(func.count(Source.id))) or 0
    active_sources = db.scalar(select(func.count(Source.id)).where(Source.is_active.is_(True))) or 0
    total_discovered = db.scalar(select(func.count(DiscoveredUrl.id))) or 0
    total_docs = db.scalar(select(func.count(Document.id))) or 0
    processed_docs = (
        db.scalar(
            select(func.count(Document.id)).where(
                Document.extraction_status.in_(
                    [ExtractionStatus.COMPLETED.value, ExtractionStatus.PARTIAL.value]
                )
            )
        )
        or 0
    )
    failed_docs = (
        db.scalar(
            select(func.count(Document.id)).where(
                Document.extraction_status == ExtractionStatus.FAILED.value
            )
        )
        or 0
    )
    duplicate_events = (
        db.scalar(
            select(func.count(ProcessingJob.id)).where(
                ProcessingJob.outcome == JobOutcome.SKIPPED_DUPLICATE.value
            )
        )
        or 0
    )
    queued_jobs = (
        db.scalar(
            select(func.count(ProcessingJob.id)).where(ProcessingJob.status == JobStatus.QUEUED.value)
        )
        or 0
    )
    running_jobs = (
        db.scalar(
            select(func.count(ProcessingJob.id)).where(ProcessingJob.status == JobStatus.RUNNING.value)
        )
        or 0
    )
    failed_jobs = (
        db.scalar(
            select(func.count(ProcessingJob.id)).where(ProcessingJob.status == JobStatus.FAILED.value)
        )
        or 0
    )
    completed_jobs = (
        db.scalar(
            select(func.count(ProcessingJob.id)).where(
                ProcessingJob.status == JobStatus.COMPLETED.value
            )
        )
        or 0
    )
    total_storage_bytes = db.scalar(select(func.coalesce(func.sum(DocumentVersion.byte_size), 0))) or 0

    return IngestionStatisticsResponse(
        total_sources=int(total_sources),
        active_sources=int(active_sources),
        total_discovered_urls=int(total_discovered),
        total_documents=int(total_docs),
        processed_documents=int(processed_docs),
        failed_documents=int(failed_docs),
        duplicate_events=int(duplicate_events),
        queued_jobs=int(queued_jobs),
        running_jobs=int(running_jobs),
        failed_jobs=int(failed_jobs),
        completed_jobs=int(completed_jobs),
        total_storage_bytes=int(total_storage_bytes),
    )


@router.get("/health")
def get_ingestion_health(db: Session = Depends(get_db)) -> dict[str, object]:
    """Detailed operational health for ingestion worker, queue depth, storage, and DB."""
    settings = get_settings()
    db_ok, db_detail = check_database_health()
    worker_ok, worker_detail = check_worker_health(timeout=1.0)
    storage_ok, storage_detail = get_storage_backend(settings).health_check()

    queue_depth: int | None = None
    try:
        r_client = redis.Redis.from_url(settings.effective_celery_broker_url, socket_timeout=1.5)
        try:
            queue_depth = int(r_client.llen("celery"))
        finally:
            r_client.close()
    except Exception:
        queue_depth = None

    running_jobs = (
        db.scalar(
            select(func.count(ProcessingJob.id)).where(ProcessingJob.status == JobStatus.RUNNING.value)
        )
        or 0
    )
    failed_jobs = (
        db.scalar(
            select(func.count(ProcessingJob.id)).where(ProcessingJob.status == JobStatus.FAILED.value)
        )
        or 0
    )

    overall = "ok" if (db_ok and storage_ok and worker_ok) else ("degraded" if db_ok and storage_ok else "unhealthy")
    return {
        "status": overall,
        "database": {"healthy": db_ok, "detail": db_detail},
        "storage": {"healthy": storage_ok, "detail": storage_detail},
        "worker": {"healthy": worker_ok, "detail": worker_detail},
        "queue_depth": queue_depth,
        "running_jobs": int(running_jobs),
        "failed_jobs": int(failed_jobs),
    }


@router.get("/jobs/{job_id}", response_model=JobDetailResponse)
def get_ingestion_job(job_id: uuid.UUID, db: Session = Depends(get_db)) -> ProcessingJob:
    """Get ingestion job details and stage history."""
    stmt = (
        select(ProcessingJob)
        .options(selectinload(ProcessingJob.history_entries))
        .where(ProcessingJob.id == job_id)
    )
    job = db.scalar(stmt)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
    return job


@router.post(
    "/jobs/{job_id}/retry",
    response_model=JobResponse,
    dependencies=[Depends(require_api_key)],
)
def retry_ingestion_job(job_id: uuid.UUID, db: Session = Depends(get_db)) -> ProcessingJob:
    """Retry a failed or cancelled job."""
    job = db.get(ProcessingJob, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
    if job.status not in (JobStatus.FAILED.value, JobStatus.CANCELLED.value):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot retry job in '{job.status}' status.",
        )

    job.status = JobStatus.QUEUED.value
    job.current_stage = JobStage.PENDING.value
    job.outcome = None
    job.error_code = None
    job.error_message = None
    job.completed_at = None

    if job.job_type == JobType.DISCOVER_SOURCE.value:
        task = discover_source_task.delay(str(job.id))
    else:
        task = ingest_url_task.delay(str(job.id))
    job.celery_task_id = task.id
    db.commit()
    db.refresh(job)
    return job


@router.post(
    "/jobs/{job_id}/cancel",
    response_model=JobResponse,
    dependencies=[Depends(require_api_key)],
)
def cancel_ingestion_job(job_id: uuid.UUID, db: Session = Depends(get_db)) -> ProcessingJob:
    """Cancel a queued or running job."""
    job = db.get(ProcessingJob, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
    if job.status in (JobStatus.COMPLETED.value, JobStatus.CANCELLED.value):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job is already '{job.status}'.",
        )

    if job.celery_task_id:
        try:
            celery_app.control.revoke(job.celery_task_id, terminate=False)
        except Exception:
            pass

    job.status = JobStatus.CANCELLED.value
    job.outcome = JobOutcome.CANCELLED.value
    db.commit()
    db.refresh(job)
    return job

