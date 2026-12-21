"""PDF generation, generated document download/versioning, and template API endpoints."""

from datetime import UTC, datetime
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_api_key
from app.core.exceptions import StorageNotFoundError
from app.db.session import get_db
from app.models.artifact import GeneratedArtifact, PdfTemplate
from app.models.enums import JobOutcome, JobStage, JobStatus, JobType
from app.models.ingestion import Document
from app.models.processing import ProcessingJob
from app.schemas.ingestion import JobDetailResponse, JobResponse
from app.schemas.pdf import (
    GeneratedPdfResponse,
    PdfBatchGenerateRequest,
    PdfGenerateRequest,
    PdfStatisticsResponse,
    PdfTemplateCreate,
    PdfTemplateResponse,
    PdfTemplateUpdate,
)
from app.services.pdf_templates import ensure_default_templates
from app.storage.factory import get_storage_backend
from app.worker.celery_app import celery_app
from app.worker.tasks import generate_pdf_task

router = APIRouter(prefix="/pdf", tags=["pdf"])


def _queue_pdf_job(
    db: Session,
    *,
    document_id: uuid.UUID,
    document_version_id: uuid.UUID | None,
    template_id: uuid.UUID | None,
    template_code: str | None,
    module_or_component: str | None,
) -> ProcessingJob:
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Document {document_id} not found.")

    target_ver_id = document_version_id or doc.current_version_id
    if target_ver_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Document {document_id} has no preserved version.",
        )

    # Prevent duplicate active generation jobs for the same document version
    active_job = db.scalar(
        select(ProcessingJob).where(
            ProcessingJob.job_type == JobType.GENERATE_PDF.value,
            ProcessingJob.document_version_id == target_ver_id,
            ProcessingJob.status.in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value]),
        )
    )
    if active_job is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"An active PDF generation job ({active_job.id}) already exists for this version.",
        )

    job = ProcessingJob(
        id=uuid.uuid4(),
        document_id=doc.id,
        document_version_id=target_ver_id,
        job_type=JobType.GENERATE_PDF.value,
        idempotency_key=f"pdf:{target_ver_id}:{uuid.uuid4()}",
        status=JobStatus.QUEUED.value,
        current_stage=JobStage.PENDING.value,
        payload_json={
            "document_id": str(doc.id),
            "document_version_id": str(target_ver_id),
            "template_id": str(template_id) if template_id else None,
            "template_code": template_code,
            "module_or_component": module_or_component,
        },
    )
    db.add(job)
    db.flush()

    task = generate_pdf_task.delay(str(job.id))
    job.celery_task_id = task.id
    return job


# ---------------------------------------------------------------------------
# PDF Generation & Jobs
# ---------------------------------------------------------------------------


@router.post(
    "/generate",
    response_model=JobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_api_key)],
)
def generate_single_pdf(payload: PdfGenerateRequest, db: Session = Depends(get_db)) -> ProcessingJob:
    """Queue asynchronous PDF generation for a document version."""
    job = _queue_pdf_job(
        db,
        document_id=payload.document_id,
        document_version_id=payload.document_version_id,
        template_id=payload.template_id,
        template_code=payload.template_code,
        module_or_component=payload.module_or_component,
    )
    db.commit()
    db.refresh(job)
    return job


@router.post(
    "/generate/batch",
    response_model=list[JobResponse],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_api_key)],
)
def generate_batch_pdfs(
    payload: PdfBatchGenerateRequest,
    db: Session = Depends(get_db),
) -> list[ProcessingJob]:
    """Queue asynchronous PDF generation jobs for multiple documents."""
    jobs: list[ProcessingJob] = []
    for doc_id in payload.document_ids:
        job = _queue_pdf_job(
            db,
            document_id=doc_id,
            document_version_id=None,
            template_id=payload.template_id,
            template_code=payload.template_code,
            module_or_component=None,
        )
        jobs.append(job)
    db.commit()
    for job in jobs:
        db.refresh(job)
    return jobs


@router.get("/jobs", response_model=list[JobResponse])
def list_pdf_jobs(
    job_status: str | None = Query(default=None, alias="status"),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[ProcessingJob]:
    """List PDF generation jobs."""
    stmt = (
        select(ProcessingJob)
        .where(ProcessingJob.job_type == JobType.GENERATE_PDF.value)
        .order_by(ProcessingJob.created_at.desc())
    )
    if job_status:
        stmt = stmt.where(ProcessingJob.status == job_status)
    return list(db.scalars(stmt.offset(skip).limit(limit)).all())


@router.get("/jobs/{job_id}", response_model=JobDetailResponse)
def get_pdf_job(job_id: uuid.UUID, db: Session = Depends(get_db)) -> ProcessingJob:
    """Get PDF generation job details and processing history."""
    stmt = (
        select(ProcessingJob)
        .options(selectinload(ProcessingJob.history_entries))
        .where(
            ProcessingJob.id == job_id,
            ProcessingJob.job_type == JobType.GENERATE_PDF.value,
        )
    )
    job = db.scalar(stmt)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="PDF job not found.")
    return job


@router.post(
    "/jobs/{job_id}/retry",
    response_model=JobResponse,
    dependencies=[Depends(require_api_key)],
)
def retry_pdf_job(job_id: uuid.UUID, db: Session = Depends(get_db)) -> ProcessingJob:
    """Retry a failed or cancelled PDF generation job."""
    job = db.scalar(
        select(ProcessingJob).where(
            ProcessingJob.id == job_id,
            ProcessingJob.job_type == JobType.GENERATE_PDF.value,
        )
    )
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="PDF job not found.")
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

    task = generate_pdf_task.delay(str(job.id))
    job.celery_task_id = task.id
    db.commit()
    db.refresh(job)
    return job


@router.post(
    "/jobs/{job_id}/cancel",
    response_model=JobResponse,
    dependencies=[Depends(require_api_key)],
)
def cancel_pdf_job(job_id: uuid.UUID, db: Session = Depends(get_db)) -> ProcessingJob:
    """Cancel a queued or running PDF generation job."""
    job = db.scalar(
        select(ProcessingJob).where(
            ProcessingJob.id == job_id,
            ProcessingJob.job_type == JobType.GENERATE_PDF.value,
        )
    )
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="PDF job not found.")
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


@router.get("/statistics", response_model=PdfStatisticsResponse)
def get_pdf_statistics(db: Session = Depends(get_db)) -> PdfStatisticsResponse:
    """Return aggregated PDF generation metrics."""
    today_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    total_pdfs = db.scalar(select(func.count(GeneratedArtifact.id))) or 0
    pdfs_today = (
        db.scalar(
            select(func.count(GeneratedArtifact.id)).where(
                GeneratedArtifact.created_at >= today_start
            )
        )
        or 0
    )
    active_jobs = (
        db.scalar(
            select(func.count(ProcessingJob.id)).where(
                ProcessingJob.job_type == JobType.GENERATE_PDF.value,
                ProcessingJob.status.in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value]),
            )
        )
        or 0
    )
    failed_jobs = (
        db.scalar(
            select(func.count(ProcessingJob.id)).where(
                ProcessingJob.job_type == JobType.GENERATE_PDF.value,
                ProcessingJob.status == JobStatus.FAILED.value,
            )
        )
        or 0
    )
    total_bytes = db.scalar(select(func.coalesce(func.sum(GeneratedArtifact.byte_size), 0))) or 0

    return PdfStatisticsResponse(
        total_generated_pdfs=int(total_pdfs),
        pdfs_generated_today=int(pdfs_today),
        active_jobs=int(active_jobs),
        failed_jobs=int(failed_jobs),
        total_pdf_bytes=int(total_bytes),
    )


# ---------------------------------------------------------------------------
# Generated PDFs
# ---------------------------------------------------------------------------


@router.get("/documents", response_model=list[GeneratedPdfResponse])
def list_generated_pdfs(
    sap_product_category: str | None = None,
    latest_only: bool = False,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[GeneratedArtifact]:
    """List generated PDF artifacts."""
    stmt = select(GeneratedArtifact).order_by(GeneratedArtifact.created_at.desc())
    if sap_product_category:
        stmt = stmt.where(GeneratedArtifact.sap_product_category == sap_product_category)
    if latest_only:
        stmt = stmt.where(GeneratedArtifact.is_latest.is_(True))
    return list(db.scalars(stmt.offset(skip).limit(limit)).all())


@router.get("/documents/{artifact_id}", response_model=GeneratedPdfResponse)
def get_generated_pdf(artifact_id: uuid.UUID, db: Session = Depends(get_db)) -> GeneratedArtifact:
    """Get metadata for a generated PDF artifact."""
    artifact = db.get(GeneratedArtifact, artifact_id)
    if artifact is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Generated PDF not found.")
    return artifact


@router.get("/documents/{artifact_id}/versions", response_model=list[GeneratedPdfResponse])
def list_generated_pdf_versions(
    artifact_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> list[GeneratedArtifact]:
    """List all generated PDF versions for the same source document version."""
    artifact = db.get(GeneratedArtifact, artifact_id)
    if artifact is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Generated PDF not found.")
    if artifact.document_version_id is None:
        return [artifact]
    stmt = (
        select(GeneratedArtifact)
        .where(GeneratedArtifact.document_version_id == artifact.document_version_id)
        .order_by(GeneratedArtifact.generation_number.desc())
    )
    return list(db.scalars(stmt).all())


@router.get("/documents/{artifact_id}/download")
def download_generated_pdf(artifact_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    """Download the generated PDF binary from storage."""
    artifact = db.get(GeneratedArtifact, artifact_id)
    if artifact is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Generated PDF not found.")

    storage = get_storage_backend()
    try:
        pdf_bytes = storage.read(artifact.storage_key)
    except StorageNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="PDF file missing in storage.") from exc

    return Response(
        content=pdf_bytes,
        media_type=artifact.mime_type,
        headers={"Content-Disposition": f'attachment; filename="{artifact.file_name}"'},
    )


# ---------------------------------------------------------------------------
# PDF Templates
# ---------------------------------------------------------------------------


@router.get("/templates", response_model=list[PdfTemplateResponse])
def list_pdf_templates(db: Session = Depends(get_db)) -> list[PdfTemplate]:
    """List available SAP PDF templates (auto-seeding defaults if empty)."""
    return ensure_default_templates(db)


@router.post(
    "/templates",
    response_model=PdfTemplateResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_api_key)],
)
def create_pdf_template(
    payload: PdfTemplateCreate,
    db: Session = Depends(get_db),
) -> PdfTemplate:
    """Create a custom PDF template."""
    existing = db.scalar(select(PdfTemplate).where(PdfTemplate.code == payload.code))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Template code '{payload.code}' already exists.",
        )
    tpl = PdfTemplate(id=uuid.uuid4(), is_system=False, **payload.model_dump())
    db.add(tpl)
    db.commit()
    db.refresh(tpl)
    return tpl


@router.put(
    "/templates/{template_id}",
    response_model=PdfTemplateResponse,
    dependencies=[Depends(require_api_key)],
)
def update_pdf_template(
    template_id: uuid.UUID,
    payload: PdfTemplateUpdate,
    db: Session = Depends(get_db),
) -> PdfTemplate:
    """Update a PDF template."""
    tpl = db.get(PdfTemplate, template_id)
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found.")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(tpl, field, value)
    db.commit()
    db.refresh(tpl)
    return tpl


@router.delete(
    "/templates/{template_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_api_key)],
)
def delete_pdf_template(template_id: uuid.UUID, db: Session = Depends(get_db)) -> None:
    """Delete a custom PDF template (built-in system templates cannot be deleted)."""
    tpl = db.get(PdfTemplate, template_id)
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found.")
    if tpl.is_system:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Built-in system templates cannot be deleted.",
        )
    db.delete(tpl)
    db.commit()

