"""Sprint 4 REST API endpoints for topic-based PDF preview, publishing, and downloads."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_api_key
from app.core.exceptions import StorageNotFoundError
from app.db.session import get_db
from app.models.artifact import GeneratedArtifact, PublishedArchive
from app.models.enums import ArtifactType, JobStage, JobStatus, JobType
from app.models.processing import ProcessingJob
from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic
from app.schemas.ingestion import JobDetailResponse, JobResponse
from app.schemas.publishing import (
    ArchiveCreateRequest,
    EligibleDocPreview,
    ExcludedDocPreview,
    PublishedArchiveResponse,
    TopicEligibilityPreviewResponse,
    TopicPdfArtifactResponse,
    TopicPdfPublishRequest,
)
from app.services.security import sanitize_filename
from app.services.topic_pdf_publishing import TopicPublishingError, evaluate_topic_eligibility
from app.storage.factory import get_storage_backend
from app.worker.tasks import create_zip_archive_task, publish_topic_pdf_task

router = APIRouter(prefix="/publishing", tags=["publishing"])


@router.get("/preview", response_model=list[TopicEligibilityPreviewResponse])
def preview_eligible_documents(
    product_id: uuid.UUID,
    release_id: uuid.UUID,
    topic_id: uuid.UUID,
    subtopic_ids: str = Query(default=""),
    db: Session = Depends(get_db),
) -> list[TopicEligibilityPreviewResponse]:
    """Preview eligible human-approved documents and excluded documents per selected topic."""
    product = db.get(SapProduct, product_id)
    release = db.get(SapRelease, release_id)
    module_topic = db.get(SapTopic, topic_id)
    if product is None or release is None or module_topic is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product, release, or topic not found.",
        )
    if release.product_id != product.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Release does not belong to selected product.",
        )

    target_ids: list[uuid.UUID] = []
    if subtopic_ids.strip():
        try:
            target_ids = [uuid.UUID(s.strip()) for s in subtopic_ids.split(",") if s.strip()]
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid subtopic UUID.") from exc
    else:
        target_ids = [module_topic.id]

    storage = get_storage_backend()
    responses: list[TopicEligibilityPreviewResponse] = []
    for tid in dict.fromkeys(target_ids):
        try:
            elig = evaluate_topic_eligibility(
                db,
                storage=storage,
                product_id=product.id,
                release_id=release.id,
                topic_id=tid,
            )
        except TopicPublishingError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        responses.append(
            TopicEligibilityPreviewResponse(
                topic_id=elig.topic.id,
                topic_code=elig.topic.code,
                topic_name=elig.topic.name,
                eligible_count=len(elig.eligible),
                excluded_count=len(elig.excluded),
                status="ready" if elig.eligible else "no_approved_documents",
                eligible_documents=[
                    EligibleDocPreview(
                        document_id=it.document.id,
                        title=it.document.title,
                        document_type=it.document.document_type,
                        version_number=it.version.version_number,
                        acquisition_method=it.document.acquisition_method,
                        topic_code=it.topic.code,
                    )
                    for it in elig.eligible
                ],
                excluded_documents=[
                    ExcludedDocPreview(
                        document_id=ex.document_id,
                        title=ex.title,
                        reason=ex.reason,
                    )
                    for ex in elig.excluded
                ],
            )
        )
    return responses


@router.post(
    "/generate",
    response_model=JobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_api_key)],
)
def start_topic_pdf_generation(
    payload: TopicPdfPublishRequest,
    db: Session = Depends(get_db),
) -> ProcessingJob:
    """Validate selection and queue asynchronous Sprint 4 topic PDF generation."""
    product = db.get(SapProduct, payload.product_id)
    release = db.get(SapRelease, payload.release_id)
    topic = db.get(SapTopic, payload.topic_id)
    if product is None or release is None or topic is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product, release, or topic not found.",
        )
    if release.product_id != product.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Release does not belong to selected product.",
        )
    for sid in payload.subtopic_ids:
        sub = db.get(SapTopic, sid)
        if sub is None or sub.parent_topic_id != topic.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Subtopic {sid} is invalid or does not belong to topic '{topic.code}'.",
            )
    if payload.output_mode == "bulk" and not payload.subtopic_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select at least one subtopic for bulk PDF generation.",
        )

    idem_prefix = f"publish:{product.id}:{release.id}:{topic.id}:{payload.output_mode}"
    active_job = db.scalar(
        select(ProcessingJob).where(
            ProcessingJob.job_type == JobType.PUBLISH_TOPIC_PDF.value,
            ProcessingJob.status.in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value]),
            ProcessingJob.idempotency_key.like(f"{idem_prefix}:%"),
        )
    )
    if active_job is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"An active publishing job ({active_job.id}) already exists.",
        )

    job = ProcessingJob(
        id=uuid.uuid4(),
        job_type=JobType.PUBLISH_TOPIC_PDF.value,
        idempotency_key=f"{idem_prefix}:{uuid.uuid4()}",
        status=JobStatus.QUEUED.value,
        current_stage=JobStage.PENDING.value,
        payload_json={
            "product_id": str(product.id),
            "release_id": str(release.id),
            "topic_id": str(topic.id),
            "subtopic_ids": [str(s) for s in payload.subtopic_ids],
            "output_mode": payload.output_mode,
            "include_master": payload.include_master,
            "template_id": str(payload.template_id) if payload.template_id else None,
            "template_code": payload.template_code,
        },
    )
    db.add(job)
    db.flush()

    task = publish_topic_pdf_task.delay(str(job.id))
    job.celery_task_id = task.id
    db.commit()
    db.refresh(job)
    return job


@router.get("/jobs", response_model=list[JobResponse])
def list_publishing_jobs(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[ProcessingJob]:
    """List Sprint 4 topic PDF publishing jobs."""
    stmt = (
        select(ProcessingJob)
        .where(ProcessingJob.job_type == JobType.PUBLISH_TOPIC_PDF.value)
        .order_by(ProcessingJob.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


@router.get("/jobs/{job_id}", response_model=JobDetailResponse)
def get_publishing_job(job_id: uuid.UUID, db: Session = Depends(get_db)) -> ProcessingJob:
    """Get publishing job details, per-subtopic results, and history."""
    stmt = (
        select(ProcessingJob)
        .options(selectinload(ProcessingJob.history_entries))
        .where(
            ProcessingJob.id == job_id,
            ProcessingJob.job_type == JobType.PUBLISH_TOPIC_PDF.value,
        )
    )
    job = db.scalar(stmt)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Publishing job not found.")
    return job


@router.get("/artifacts", response_model=list[TopicPdfArtifactResponse])
def list_published_artifacts(
    product_id: uuid.UUID | None = None,
    release_id: uuid.UUID | None = None,
    topic_id: uuid.UUID | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[GeneratedArtifact]:
    """List previously generated topic and master PDFs."""
    stmt = (
        select(GeneratedArtifact)
        .where(
            GeneratedArtifact.artifact_type.in_(
                [ArtifactType.TOPIC_SUBTOPIC_PDF.value, ArtifactType.TOPIC_MASTER_PDF.value]
            )
        )
        .order_by(GeneratedArtifact.created_at.desc())
    )
    if product_id is not None:
        stmt = stmt.where(GeneratedArtifact.product_id == product_id)
    if release_id is not None:
        stmt = stmt.where(GeneratedArtifact.release_id == release_id)
    if topic_id is not None:
        stmt = stmt.where(GeneratedArtifact.topic_id == topic_id)
    return list(db.scalars(stmt.offset(skip).limit(limit)).all())


@router.get("/artifacts/{artifact_id}/download")
def download_published_artifact(artifact_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    """Securely download a generated topic or master PDF without exposing storage paths."""
    artifact = db.get(GeneratedArtifact, artifact_id)
    if artifact is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Published PDF not found.")

    storage = get_storage_backend()
    try:
        pdf_bytes = storage.read(artifact.storage_key)
    except StorageNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="PDF file not found.") from exc

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{artifact.file_name}"'},
    )


# ---------------------------------------------------------------------------
# Sprint 5: ZIP Archive Management
# ---------------------------------------------------------------------------


@router.post(
    "/archives",
    response_model=PublishedArchiveResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_api_key)],
)
def create_zip_archive(
    payload: ArchiveCreateRequest,
    db: Session = Depends(get_db),
) -> PublishedArchive:
    """Create and queue a ZIP archive from completed publishing job results or artifact IDs."""
    product = db.get(SapProduct, payload.product_id)
    release = db.get(SapRelease, payload.release_id)
    if product is None or release is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product or release not found.")
    if release.product_id != product.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Release does not belong to selected product.",
        )

    candidate_ids: list[str] = [str(a) for a in payload.artifact_ids]
    if payload.publishing_job_id is not None:
        pub_job = db.get(ProcessingJob, payload.publishing_job_id)
        if pub_job is None or pub_job.job_type != JobType.PUBLISH_TOPIC_PDF.value:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Publishing job not found.")
        for item in (pub_job.payload_json or {}).get("results", []):
            if isinstance(item, dict) and item.get("status") == "completed" and item.get("artifact_id"):
                candidate_ids.append(str(item["artifact_id"]))

    if payload.topic_ids:
        child_ids = list(
            db.scalars(
                select(SapTopic.id).where(SapTopic.parent_topic_id.in_(payload.topic_ids))
            ).all()
        )
        all_topic_ids = list(set(payload.topic_ids) | set(child_ids))
        matched_arts = db.scalars(
            select(GeneratedArtifact.id).where(
                GeneratedArtifact.product_id == product.id,
                GeneratedArtifact.release_id == release.id,
                GeneratedArtifact.topic_id.in_(all_topic_ids),
                GeneratedArtifact.is_latest.is_(True),
            )
        ).all()
        candidate_ids.extend(str(a) for a in matched_arts)

    if payload.entire_release:
        release_arts = db.scalars(
            select(GeneratedArtifact.id).where(
                GeneratedArtifact.product_id == product.id,
                GeneratedArtifact.release_id == release.id,
                GeneratedArtifact.artifact_type.in_(
                    [ArtifactType.TOPIC_SUBTOPIC_PDF.value, ArtifactType.TOPIC_MASTER_PDF.value]
                ),
                GeneratedArtifact.is_latest.is_(True),
            )
        ).all()
        candidate_ids.extend(str(a) for a in release_arts)

    unique_ids = list(dict.fromkeys(candidate_ids))
    if not unique_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No generated PDF artifacts provided or available for ZIP archive.",
        )

    archive_id = uuid.uuid4()
    job_id = uuid.uuid4()
    title = payload.title or f"{product.name} {release.code} — Documentation Bundle"
    safe_file = sanitize_filename(
        f"SAP_{product.code.upper()}_{release.code}_Bundle_{str(archive_id)[:8]}.zip",
        default="sap_bundle.zip",
    )

    job = ProcessingJob(
        id=job_id,
        job_type=JobType.CREATE_ZIP_ARCHIVE.value,
        idempotency_key=f"archive:{archive_id}",
        status=JobStatus.QUEUED.value,
        current_stage=JobStage.PENDING.value,
        payload_json={
            "archive_id": str(archive_id),
            "product_id": str(product.id),
            "release_id": str(release.id),
            "artifact_ids": unique_ids,
        },
    )
    archive = PublishedArchive(
        id=archive_id,
        product_id=product.id,
        release_id=release.id,
        publishing_job_id=payload.publishing_job_id,
        archive_job_id=job_id,
        title=title,
        file_name=safe_file,
        status="queued",
        included_artifact_ids=unique_ids,
    )
    db.add(job)
    db.flush()
    db.add(archive)
    db.flush()

    task = create_zip_archive_task.delay(str(job.id))
    job.celery_task_id = task.id
    db.commit()
    db.refresh(archive)
    return archive


@router.get("/archives", response_model=list[PublishedArchiveResponse])
def list_zip_archives(
    product_id: uuid.UUID | None = None,
    release_id: uuid.UUID | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[PublishedArchive]:
    """List ZIP archives."""
    stmt = select(PublishedArchive).order_by(PublishedArchive.created_at.desc())
    if product_id is not None:
        stmt = stmt.where(PublishedArchive.product_id == product_id)
    if release_id is not None:
        stmt = stmt.where(PublishedArchive.release_id == release_id)
    return list(db.scalars(stmt.offset(skip).limit(limit)).all())


@router.get("/archives/{archive_id}", response_model=PublishedArchiveResponse)
def get_zip_archive(archive_id: uuid.UUID, db: Session = Depends(get_db)) -> PublishedArchive:
    """Get ZIP archive status and details."""
    archive = db.get(PublishedArchive, archive_id)
    if archive is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Archive not found.")
    return archive


@router.get("/archives/{archive_id}/download")
def download_zip_archive(archive_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    """Download a completed or partially completed ZIP archive."""
    archive = db.get(PublishedArchive, archive_id)
    if archive is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Archive not found.")
    if archive.status not in ("completed", "partial_success") or not archive.storage_key:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Archive is not ready for download (status='{archive.status}').",
        )

    storage = get_storage_backend()
    try:
        zip_bytes = storage.read(archive.storage_key)
    except StorageNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ZIP file not found.") from exc

    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{archive.file_name}"'},
    )

