"""Sprint 3 REST API endpoints for SAP document classification, evidence, review, and conflicts."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_api_key
from app.db.session import get_db
from app.models.classification import DocumentClassification
from app.models.enums import JobStage, JobStatus, JobType, ReviewStatus
from app.models.extraction import ExtractedContent
from app.models.ingestion import Document, DocumentTopic, DocumentVersion
from app.models.processing import ProcessingJob
from app.models.review import ReviewRecord
from app.schemas.classification import (
    ClassificationDocumentDetail,
    ClassificationDocumentSummary,
    ClassificationHistoryItem,
    ClassificationReviewRequest,
    ClassificationStatisticsResponse,
    TopicMappingSummary,
)
from app.schemas.ingestion import JobDetailResponse, JobResponse
from app.services.classification_pipeline import ClassificationError, ClassificationPipelineService
from app.worker.tasks import analyze_document_task

router = APIRouter(prefix="/classification", tags=["classification"])


def _build_doc_summary(db: Session, doc: Document) -> ClassificationDocumentSummary:
    active_cls = None
    review_status = ReviewStatus.PENDING.value
    version_num = None

    if doc.current_version_id is not None:
        ver = db.get(DocumentVersion, doc.current_version_id)
        if ver is not None:
            version_num = ver.version_number
        active_cls = db.scalar(
            select(DocumentClassification).where(
                DocumentClassification.document_version_id == doc.current_version_id,
                DocumentClassification.is_active.is_(True),
            )
        )
        cur_rev = db.scalar(
            select(ReviewRecord).where(
                ReviewRecord.document_version_id == doc.current_version_id,
                ReviewRecord.is_current.is_(True),
            )
        )
        if cur_rev is not None:
            review_status = cur_rev.review_status

    user_sel: list[TopicMappingSummary] = []
    auto_det: list[TopicMappingSummary] = []
    human_app: list[TopicMappingSummary] = []

    for tl in doc.topic_links:
        if tl.topic is None:
            continue
        item = TopicMappingSummary(
            topic_id=tl.topic_id,
            topic_code=tl.topic.code,
            topic_name=tl.topic.name,
            mapping_source=tl.mapping_source,
            confidence_score=tl.confidence_score,
            review_status=tl.review_status,
            is_verified=tl.is_verified,
            evidence_json=tl.evidence_json or {},
        )
        if tl.mapping_source == "user_selected":
            user_sel.append(item)
        elif tl.mapping_source == "auto_detected":
            auto_det.append(item)
        elif tl.mapping_source == "human_approved":
            human_app.append(item)

    analysis_json = active_cls.analysis_json if active_cls else {}
    return ClassificationDocumentSummary(
        document_id=doc.id,
        title=doc.title,
        document_type=doc.document_type,
        sap_product_category=doc.sap_product_category,
        product_id=doc.product_id,
        release_id=doc.release_id,
        analysis_status=doc.analysis_status,
        classification_method=active_cls.classification_method if active_cls else None,
        detected_module=analysis_json.get("detected_module") if analysis_json else None,
        detected_release=analysis_json.get("detected_release") if analysis_json else None,
        document_category=active_cls.document_category if active_cls else None,
        overall_confidence=active_cls.confidence_score if active_cls else None,
        review_status=review_status,
        version_conflict_status=doc.version_conflict_status,
        version_conflict_details=doc.version_conflict_details,
        current_version_number=version_num,
        user_selected_topics=user_sel,
        auto_detected_topics=auto_det,
        human_approved_topics=human_app,
        analysis_json=analysis_json,
    )


def _queue_analysis_job(db: Session, doc: Document) -> ProcessingJob:
    if doc.current_version_id is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Document has no version.")
    active_job = db.scalar(
        select(ProcessingJob).where(
            ProcessingJob.job_type == JobType.ANALYZE_DOCUMENT.value,
            ProcessingJob.document_version_id == doc.current_version_id,
            ProcessingJob.status.in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value]),
        )
    )
    if active_job is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"An active analysis job ({active_job.id}) already exists.",
        )

    job = ProcessingJob(
        id=uuid.uuid4(),
        document_id=doc.id,
        document_version_id=doc.current_version_id,
        job_type=JobType.ANALYZE_DOCUMENT.value,
        idempotency_key=f"analyze:{doc.current_version_id}:{uuid.uuid4()}",
        status=JobStatus.QUEUED.value,
        current_stage=JobStage.PENDING.value,
        payload_json={
            "document_id": str(doc.id),
            "document_version_id": str(doc.current_version_id),
        },
    )
    db.add(job)
    db.flush()
    task = analyze_document_task.delay(str(job.id))
    job.celery_task_id = task.id
    return job


@router.post(
    "/analyze/batch",
    response_model=list[JobResponse],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_api_key)],
)
def start_batch_analysis(db: Session = Depends(get_db)) -> list[ProcessingJob]:
    """Queue Sprint 3 analysis for all documents awaiting analysis."""
    pending_docs = db.scalars(
        select(Document).where(
            Document.analysis_status == "pending",
            Document.current_version_id.is_not(None),
        )
    ).all()
    jobs: list[ProcessingJob] = []
    for doc in pending_docs:
        try:
            jobs.append(_queue_analysis_job(db, doc))
        except HTTPException:
            continue
    db.commit()
    for job in jobs:
        db.refresh(job)
    return jobs


@router.post(
    "/analyze/{document_id}",
    response_model=JobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_api_key)],
)
def start_document_analysis(document_id: uuid.UUID, db: Session = Depends(get_db)) -> ProcessingJob:
    """Queue asynchronous Sprint 3 analysis & classification for a document."""
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
    job = _queue_analysis_job(db, doc)
    db.commit()
    db.refresh(job)
    return job


@router.get("/jobs", response_model=list[JobResponse])
def list_analysis_jobs(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[ProcessingJob]:
    """List Sprint 3 classification jobs."""
    stmt = (
        select(ProcessingJob)
        .where(ProcessingJob.job_type == JobType.ANALYZE_DOCUMENT.value)
        .order_by(ProcessingJob.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


@router.get("/jobs/{job_id}", response_model=JobDetailResponse)
def get_analysis_job(job_id: uuid.UUID, db: Session = Depends(get_db)) -> ProcessingJob:
    """Get classification job status and history."""
    stmt = (
        select(ProcessingJob)
        .options(selectinload(ProcessingJob.history_entries))
        .where(
            ProcessingJob.id == job_id,
            ProcessingJob.job_type == JobType.ANALYZE_DOCUMENT.value,
        )
    )
    job = db.scalar(stmt)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Analysis job not found.")
    return job


@router.get("/statistics", response_model=ClassificationStatisticsResponse)
def get_classification_statistics(db: Session = Depends(get_db)) -> ClassificationStatisticsResponse:
    """Return Sprint 3 analysis, review, duplicate, and version conflict metrics."""
    awaiting_analysis = (
        db.scalar(select(func.count(Document.id)).where(Document.analysis_status == "pending")) or 0
    )
    analysis_completed = (
        db.scalar(select(func.count(Document.id)).where(Document.analysis_status == "completed")) or 0
    )
    awaiting_manual_review = (
        db.scalar(
            select(func.count(ReviewRecord.id)).where(
                ReviewRecord.is_current.is_(True),
                ReviewRecord.review_status == ReviewStatus.PENDING.value,
            )
        )
        or 0
    )
    approved_mappings = (
        db.scalar(
            select(func.count(DocumentTopic.id)).where(
                DocumentTopic.mapping_source == "human_approved",
                DocumentTopic.is_verified.is_(True),
            )
        )
        or 0
    )
    duplicate_documents = (
        db.scalar(
            select(func.count(Document.id)).where(
                Document.version_conflict_status == "duplicate_content"
            )
        )
        or 0
    )
    version_conflicts = (
        db.scalar(
            select(func.count(Document.id)).where(
                Document.version_conflict_status.in_(["release_mismatch", "revision_conflict"])
            )
        )
        or 0
    )
    return ClassificationStatisticsResponse(
        awaiting_analysis=int(awaiting_analysis),
        analysis_completed=int(analysis_completed),
        awaiting_manual_review=int(awaiting_manual_review),
        approved_mappings=int(approved_mappings),
        duplicate_documents=int(duplicate_documents),
        version_conflicts=int(version_conflicts),
    )


@router.get("/documents", response_model=list[ClassificationDocumentSummary])
def list_classification_documents(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[ClassificationDocumentSummary]:
    """List documents with selected, detected, and approved topic mappings and conflict statuses."""
    stmt = (
        select(Document)
        .options(selectinload(Document.topic_links).selectinload(DocumentTopic.topic))
        .execution_options(populate_existing=True)
        .order_by(Document.updated_at.desc())
        .offset(skip)
        .limit(limit)
    )
    docs = list(db.scalars(stmt).all())
    return [_build_doc_summary(db, d) for d in docs]


@router.get("/documents/{document_id}", response_model=ClassificationDocumentDetail)
def get_classification_document_detail(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> ClassificationDocumentDetail:
    """Inspect full classification evidence, history, and extracted text preview for a document."""
    doc = db.scalar(
        select(Document)
        .options(selectinload(Document.topic_links).selectinload(DocumentTopic.topic))
        .execution_options(populate_existing=True)
        .where(Document.id == document_id)
    )
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")

    summary = _build_doc_summary(db, doc)
    preview = ""
    history: list[ClassificationHistoryItem] = []

    if doc.current_version_id is not None:
        ext = db.scalar(
            select(ExtractedContent).where(ExtractedContent.document_version_id == doc.current_version_id)
        )
        if ext is not None:
            preview = ext.full_text[:3000]
        cls_rows = db.scalars(
            select(DocumentClassification)
            .where(DocumentClassification.document_version_id == doc.current_version_id)
            .order_by(DocumentClassification.created_at.desc())
        ).all()
        history = [ClassificationHistoryItem.model_validate(c) for c in cls_rows]

    return ClassificationDocumentDetail(
        **summary.model_dump(),
        extracted_text_preview=preview,
        classification_history=history,
    )


@router.post(
    "/documents/{document_id}/review",
    dependencies=[Depends(require_api_key)],
)
def review_document_classification(
    document_id: uuid.UUID,
    payload: ClassificationReviewRequest,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Approve, reject, or correct a document's proposed SAP topic mappings."""
    service = ClassificationPipelineService(db=db)
    try:
        review = service.submit_review(
            document_id=document_id,
            decision=payload.decision,
            reviewer_name=payload.reviewer_name,
            approved_topic_ids=payload.approved_topic_ids,
            comments=payload.comments,
        )
    except ClassificationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    return {
        "review_id": str(review.id),
        "review_status": review.review_status,
        "reviewer_name": review.reviewer_name,
        "reviewed_at": review.reviewed_at.isoformat(),
    }

