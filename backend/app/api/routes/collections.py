"""Sprint 2 REST API endpoints for topic-based SAP documentation collection."""

import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_api_key
from app.db.session import get_db
from app.models.enums import JobStage, JobStatus, JobType
from app.models.ingestion import Document, DocumentTopic
from app.models.processing import ProcessingJob
from app.schemas.collection import (
    CollectedDocumentResponse,
    TopicCollectionStartRequest,
    UploadCollectionResponse,
)
from app.schemas.ingestion import JobDetailResponse, JobResponse
from app.services.topic_collection import (
    CollectionValidationError,
    ingest_uploaded_document,
    validate_collection_selection,
)
from app.storage.factory import get_storage_backend
from app.worker.tasks import collect_topic_task

router = APIRouter(prefix="/collections", tags=["collections"])


def _to_collected_doc(doc: Document) -> CollectedDocumentResponse:
    user_sel = list(
        dict.fromkeys(
            tl.topic.code
            for tl in doc.topic_links
            if tl.topic is not None and tl.mapping_source == "user_selected"
        )
    )
    auto_det = list(
        dict.fromkeys(
            tl.topic.code
            for tl in doc.topic_links
            if tl.topic is not None and tl.mapping_source == "auto_detected"
        )
    )
    human_app = list(
        dict.fromkeys(
            tl.topic.code
            for tl in doc.topic_links
            if tl.topic is not None and tl.mapping_source == "human_approved" and tl.is_verified
        )
    )
    unique_all = list(dict.fromkeys(user_sel + auto_det + human_app))
    return CollectedDocumentResponse(
        id=doc.id,
        source_id=doc.source_id,
        product_id=doc.product_id,
        release_id=doc.release_id,
        topic_id=doc.topic_id,
        acquisition_method=doc.acquisition_method,
        title=doc.title,
        document_type=doc.document_type,
        sap_product_category=doc.sap_product_category,
        extraction_status=doc.extraction_status,
        processing_status=doc.processing_status,
        canonical_url=doc.canonical_url,
        topic_codes=unique_all,
        user_selected_topics=user_sel,
        auto_detected_topics=auto_det,
        human_approved_topics=human_app,
        updated_at=doc.updated_at,
    )


@router.post(
    "/start",
    response_model=JobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_api_key)],
)
def start_topic_collection(
    payload: TopicCollectionStartRequest,
    db: Session = Depends(get_db),
) -> ProcessingJob:
    """Validate product/release/topic/subtopics/source access and queue a topic collection job."""
    try:
        selection = validate_collection_selection(
            db,
            product_id=payload.product_id,
            release_id=payload.release_id,
            topic_id=payload.topic_id,
            subtopic_ids=payload.subtopic_ids,
            source_id=payload.source_id,
            require_crawlable_source=True,
        )
    except CollectionValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    job = ProcessingJob(
        id=uuid.uuid4(),
        job_type=JobType.COLLECT_TOPIC.value,
        idempotency_key=f"collect:{payload.product_id}:{payload.release_id}:{payload.topic_id}:{uuid.uuid4()}",
        status=JobStatus.QUEUED.value,
        current_stage=JobStage.PENDING.value,
        payload_json={
            "product_id": str(selection.product.id),
            "release_id": str(selection.release.id),
            "topic_id": str(selection.topic.id),
            "subtopic_ids": [str(s.id) for s in selection.subtopics],
            "source_id": str(selection.source.id) if selection.source else None,
            "urls": payload.urls,
            "max_depth": payload.max_depth,
            "max_pages": payload.max_pages,
        },
    )
    db.add(job)
    db.flush()

    task = collect_topic_task.delay(str(job.id))
    job.celery_task_id = task.id
    db.commit()
    db.refresh(job)
    return job


@router.post(
    "/upload",
    response_model=UploadCollectionResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_api_key)],
)
async def upload_topic_document(
    product_id: uuid.UUID = Form(...),
    release_id: uuid.UUID = Form(...),
    topic_id: uuid.UUID = Form(...),
    subtopic_ids: str = Form(default=""),
    source_id: uuid.UUID | None = Form(default=None),
    title: str | None = Form(default=None),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> UploadCollectionResponse:
    """Upload an official SAP documentation file (PDF/HTML/XML/TXT) mapped to product/release/topic."""
    parsed_subtopics: list[uuid.UUID] = []
    if subtopic_ids.strip():
        try:
            parsed_subtopics = [uuid.UUID(s.strip()) for s in subtopic_ids.split(",") if s.strip()]
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid UUID in subtopic_ids.",
            ) from exc

    try:
        selection = validate_collection_selection(
            db,
            product_id=product_id,
            release_id=release_id,
            topic_id=topic_id,
            subtopic_ids=parsed_subtopics,
            source_id=source_id,
            require_crawlable_source=False,
        )
        raw_bytes = await file.read()
        storage = get_storage_backend()
        doc, ver, job, is_dup = ingest_uploaded_document(
            db,
            storage=storage,
            selection=selection,
            filename=file.filename or "document",
            content_type=file.content_type,
            raw_bytes=raw_bytes,
            title=title,
        )
    except CollectionValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    loaded_doc = db.scalar(
        select(Document)
        .options(selectinload(Document.topic_links).selectinload(DocumentTopic.topic))
        .where(Document.id == doc.id)
    )
    assert loaded_doc is not None
    return UploadCollectionResponse(
        document=_to_collected_doc(loaded_doc),
        job_id=job.id,
        is_duplicate=is_dup,
        version_number=ver.version_number,
    )


@router.get("/jobs", response_model=list[JobResponse])
def list_collection_jobs(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[ProcessingJob]:
    """List Sprint 2 topic collection jobs."""
    stmt = (
        select(ProcessingJob)
        .where(ProcessingJob.job_type == JobType.COLLECT_TOPIC.value)
        .order_by(ProcessingJob.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


@router.get("/jobs/{job_id}", response_model=JobDetailResponse)
def get_collection_job(job_id: uuid.UUID, db: Session = Depends(get_db)) -> ProcessingJob:
    """Get topic collection job details and history."""
    stmt = (
        select(ProcessingJob)
        .options(selectinload(ProcessingJob.history_entries))
        .where(
            ProcessingJob.id == job_id,
            ProcessingJob.job_type == JobType.COLLECT_TOPIC.value,
        )
    )
    job = db.scalar(stmt)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Collection job not found.")
    return job


@router.get("/documents", response_model=list[CollectedDocumentResponse])
def list_collected_documents(
    product_id: uuid.UUID | None = None,
    release_id: uuid.UUID | None = None,
    topic_id: uuid.UUID | None = None,
    subtopic_id: uuid.UUID | None = None,
    acquisition_method: str | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[CollectedDocumentResponse]:
    """List collected documents filtered by product, release, topic, subtopic, and method."""
    stmt = (
        select(Document)
        .options(selectinload(Document.topic_links).selectinload(DocumentTopic.topic))
        .order_by(Document.updated_at.desc())
    )
    if product_id is not None:
        stmt = stmt.where(Document.product_id == product_id)
    if release_id is not None:
        stmt = stmt.where(Document.release_id == release_id)
    if topic_id is not None:
        stmt = stmt.where(
            (Document.topic_id == topic_id)
            | Document.topic_links.any(DocumentTopic.topic_id == topic_id)
        )
    if subtopic_id is not None:
        stmt = stmt.where(Document.topic_links.any(DocumentTopic.topic_id == subtopic_id))
    if acquisition_method:
        stmt = stmt.where(Document.acquisition_method == acquisition_method)

    docs = list(db.scalars(stmt.offset(skip).limit(limit)).all())
    return [_to_collected_doc(d) for d in docs]

