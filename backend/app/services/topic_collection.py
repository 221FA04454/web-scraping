"""Sprint 2 topic-based collection validation, execution, upload ingestion, and provenance mapping."""

from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import logging
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import AppError
from app.models.enums import (
    AcquisitionMethod,
    DocumentStatus,
    JobOutcome,
    JobStage,
    JobStatus,
    JobType,
    SourceAccessStatus,
    SourceType,
)
from app.models.extraction import ExtractedContent, ExtractedSection
from app.models.ingestion import Document, DocumentTopic, DocumentVersion, Source
from app.models.processing import ProcessingHistory, ProcessingJob
from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic
from app.services.discovery import DiscoveryEngine
from app.services.downloader import DownloadError, detect_document_type
from app.services.extractor import ContentExtractor
from app.services.ingestion_pipeline import IngestionPipelineService
from app.services.robots import RobotsPolicyChecker
from app.services.security import (
    SSRFError,
    build_storage_key,
    sanitize_filename,
    validate_url_ssrf,
)
from app.storage.base import StorageBackend

logger = logging.getLogger(__name__)


class CollectionValidationError(AppError):
    """Raised when product/release/topic/source selection or access validation fails."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message, code="COLLECTION_VALIDATION_ERROR")
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class ValidatedCollectionSelection:
    """Validated product, release, topic, subtopics, and optional source."""

    product: SapProduct
    release: SapRelease
    topic: SapTopic
    subtopics: list[SapTopic]
    source: Source | None


def validate_collection_selection(
    db: Session,
    *,
    product_id: uuid.UUID,
    release_id: uuid.UUID,
    topic_id: uuid.UUID,
    subtopic_ids: list[uuid.UUID],
    source_id: uuid.UUID | None,
    require_crawlable_source: bool = False,
) -> ValidatedCollectionSelection:
    """Validate product -> release -> topic -> subtopics hierarchy and source access policy."""
    product = db.get(SapProduct, product_id)
    if product is None or not product.is_active:
        raise CollectionValidationError("Selected SAP product not found or inactive.", status_code=404)

    release = db.get(SapRelease, release_id)
    if release is None or not release.is_active or release.product_id != product.id:
        raise CollectionValidationError(
            f"Release {release_id} is invalid or does not belong to product '{product.code}'.",
            status_code=400,
        )

    topic = db.get(SapTopic, topic_id)
    if topic is None or not topic.is_active:
        raise CollectionValidationError("Selected SAP topic not found or inactive.", status_code=404)
    if topic.product_id is not None and topic.product_id != product.id:
        raise CollectionValidationError(
            f"Topic '{topic.code}' does not belong to product '{product.code}'.",
            status_code=400,
        )

    subtopics: list[SapTopic] = []
    for sub_id in dict.fromkeys(subtopic_ids):
        sub = db.get(SapTopic, sub_id)
        if sub is None or not sub.is_active or sub.parent_topic_id != topic.id:
            raise CollectionValidationError(
                f"Subtopic {sub_id} is invalid or does not belong to topic '{topic.code}'.",
                status_code=400,
            )
        subtopics.append(sub)

    source: Source | None = None
    if source_id is not None:
        source = db.get(Source, source_id)
        if source is None or not source.is_active:
            raise CollectionValidationError("Selected source not found or inactive.", status_code=404)
        if source.product_id is not None and source.product_id != product.id:
            raise CollectionValidationError(
                f"Source '{source.name}' is not associated with product '{product.code}'.",
                status_code=400,
            )

        if require_crawlable_source:
            if source.acquisition_method == AcquisitionMethod.WEB_CRAWL.value:
                if source.access_status in (
                    SourceAccessStatus.RESTRICTED_ROBOTS.value,
                    SourceAccessStatus.AUTH_REQUIRED.value,
                    SourceAccessStatus.UNAVAILABLE.value,
                ):
                    raise CollectionValidationError(
                        f"Source '{source.name}' cannot be crawled (access_status='{source.access_status}'). "
                        "Use an approved API, official download, or user upload instead.",
                        status_code=403,
                    )
                if not source.base_url:
                    raise CollectionValidationError("Web crawl source is missing a base_url.", status_code=400)
                try:
                    validate_url_ssrf(
                        source.base_url,
                        allowed_domains=source.allowed_domains or None,
                        resolve_dns=False,
                    )
                except SSRFError as exc:
                    raise CollectionValidationError(exc.message, status_code=400) from exc

    return ValidatedCollectionSelection(
        product=product,
        release=release,
        topic=topic,
        subtopics=subtopics,
        source=source,
    )


def map_document_to_catalogue(
    db: Session,
    *,
    document: Document,
    product: SapProduct,
    release: SapRelease,
    topic: SapTopic,
    subtopics: list[SapTopic],
    acquisition_method: str,
) -> None:
    """Attach product, release, topic, subtopics, and acquisition method to a Document."""
    document.product_id = product.id
    document.release_id = release.id
    document.topic_id = topic.id
    document.sap_product_category = product.code
    document.acquisition_method = acquisition_method

    all_topic_ids = [topic.id] + [s.id for s in subtopics]
    for tid in dict.fromkeys(all_topic_ids):
        exists = db.scalar(
            select(DocumentTopic.id).where(
                DocumentTopic.document_id == document.id,
                DocumentTopic.topic_id == tid,
                DocumentTopic.mapping_source == "user_selected",
            )
        )
        if exists is None:
            db.add(
                DocumentTopic(
                    id=uuid.uuid4(),
                    document_id=document.id,
                    topic_id=tid,
                    mapping_source="user_selected",
                    review_status="pending",
                    is_verified=False,
                )
            )


def _get_or_create_upload_source(db: Session, product: SapProduct) -> Source:
    """Get or create a system upload-tracking source for user-uploaded documents (no fake URL)."""
    upload_name = f"{product.name} — User Uploads"
    src = db.scalar(
        select(Source).where(
            Source.name == upload_name,
            Source.acquisition_method == AcquisitionMethod.USER_UPLOAD.value,
        )
    )
    if src is None:
        src = Source(
            id=uuid.uuid4(),
            name=upload_name,
            source_type=SourceType.UPLOAD.value,
            sap_product_category=product.code,
            product_id=product.id,
            base_url=None,
            description="User-uploaded official SAP documentation files.",
            is_active=True,
            respect_robots_txt=True,
            acquisition_method=AcquisitionMethod.USER_UPLOAD.value,
            access_status=SourceAccessStatus.ACCESSIBLE.value,
            allowed_domains=[],
        )
        db.add(src)
        db.flush()
    return src


def ingest_uploaded_document(
    db: Session,
    *,
    storage: StorageBackend,
    selection: ValidatedCollectionSelection,
    filename: str,
    content_type: str | None,
    raw_bytes: bytes,
    title: str | None = None,
) -> tuple[Document, DocumentVersion, ProcessingJob, bool]:
    """Validate, store, extract, and map a user-uploaded documentation file."""
    settings = get_settings()
    if not raw_bytes:
        raise CollectionValidationError("Uploaded file is empty.", status_code=400)
    if len(raw_bytes) > settings.MAX_DOWNLOAD_BYTES:
        raise CollectionValidationError(
            f"Uploaded file exceeds max size limit of {settings.MAX_DOWNLOAD_BYTES} bytes.",
            status_code=400,
        )

    try:
        doc_type, validated_mime = detect_document_type(raw_bytes, content_type)
    except DownloadError as exc:
        raise CollectionValidationError(exc.message, status_code=400) from exc

    upload_source = selection.source or _get_or_create_upload_source(db, selection.product)
    content_hash = hashlib.sha256(raw_bytes).hexdigest()
    now = datetime.now(UTC)

    # Deduplicate uploaded file by SHA-256 within upload_source
    existing_ver = db.scalar(
        select(DocumentVersion)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            Document.source_id == upload_source.id,
            DocumentVersion.content_hash == content_hash,
        )
    )
    if existing_ver is not None:
        existing_doc = db.get(Document, existing_ver.document_id)
        assert existing_doc is not None
        map_document_to_catalogue(
            db,
            document=existing_doc,
            product=selection.product,
            release=selection.release,
            topic=selection.topic,
            subtopics=selection.subtopics,
            acquisition_method=AcquisitionMethod.USER_UPLOAD.value,
        )
        job = ProcessingJob(
            id=uuid.uuid4(),
            document_id=existing_doc.id,
            document_version_id=existing_ver.id,
            job_type=JobType.COLLECT_TOPIC.value,
            status=JobStatus.COMPLETED.value,
            current_stage=JobStage.FINALIZING.value,
            outcome=JobOutcome.SKIPPED_DUPLICATE.value,
            started_at=now,
            completed_at=now,
            payload_json={
                "product_id": str(selection.product.id),
                "release_id": str(selection.release.id),
                "topic_id": str(selection.topic.id),
                "acquisition_method": AcquisitionMethod.USER_UPLOAD.value,
            },
        )
        db.add(job)
        db.commit()
        return existing_doc, existing_ver, job, True

    extractor = ContentExtractor()
    extraction = extractor.extract(raw_bytes, doc_type)
    safe_name = sanitize_filename(filename or "uploaded_doc", default="uploaded_doc")
    doc_title = (title or extraction.title or safe_name)[:512]

    doc_id = uuid.uuid4()
    document = Document(
        id=doc_id,
        source_id=upload_source.id,
        canonical_url=None,
        original_url=None,
        title=doc_title,
        document_type=doc_type,
        sap_product_category=selection.product.code,
        product_id=selection.product.id,
        release_id=selection.release.id,
        topic_id=selection.topic.id,
        acquisition_method=AcquisitionMethod.USER_UPLOAD.value,
        language=extraction.language,
        status=DocumentStatus.ACTIVE.value,
        extraction_status=extraction.status,
        processing_status=JobStatus.COMPLETED.value,
        last_error=extraction.warning,
    )
    db.add(document)
    db.flush()

    storage_key = build_storage_key(
        product_category=selection.product.code,
        document_type=doc_type,
        document_id=str(doc_id),
        version_number=1,
        filename=safe_name,
    )
    storage.save(storage_key, raw_bytes, content_type=validated_mime)

    version = DocumentVersion(
        id=uuid.uuid4(),
        document_id=doc_id,
        version_number=1,
        content_hash=content_hash,
        content_fingerprint=extraction.content_fingerprint or None,
        raw_storage_key=storage_key,
        mime_type=validated_mime,
        byte_size=len(raw_bytes),
        downloaded_at=now,
        metadata_json={"uploaded_filename": safe_name},
    )
    db.add(version)
    db.flush()
    document.current_version_id = version.id

    ext_content = ExtractedContent(
        id=uuid.uuid4(),
        document_version_id=version.id,
        extractor_name=extraction.extractor_name,
        extractor_version=extraction.extractor_version,
        language=extraction.language,
        title=extraction.title,
        summary=extraction.summary,
        full_text=extraction.full_text,
        word_count=extraction.word_count,
        char_count=extraction.char_count,
        metadata_json=extraction.metadata_json,
    )
    db.add(ext_content)
    db.flush()

    for sec in extraction.sections:
        db.add(
            ExtractedSection(
                extracted_content_id=ext_content.id,
                section_order=sec.section_order,
                heading_level=sec.heading_level,
                heading=sec.heading,
                anchor=sec.anchor,
                content_text=sec.content_text,
                page_number=sec.page_number,
            )
        )

    map_document_to_catalogue(
        db,
        document=document,
        product=selection.product,
        release=selection.release,
        topic=selection.topic,
        subtopics=selection.subtopics,
        acquisition_method=AcquisitionMethod.USER_UPLOAD.value,
    )

    upload_source.last_collected_at = now
    job = ProcessingJob(
        id=uuid.uuid4(),
        document_id=document.id,
        document_version_id=version.id,
        job_type=JobType.COLLECT_TOPIC.value,
        status=JobStatus.COMPLETED.value,
        current_stage=JobStage.FINALIZING.value,
        outcome=JobOutcome.SUCCEEDED.value,
        started_at=now,
        completed_at=now,
        payload_json={
            "product_id": str(selection.product.id),
            "release_id": str(selection.release.id),
            "topic_id": str(selection.topic.id),
            "subtopic_ids": [str(s.id) for s in selection.subtopics],
            "acquisition_method": AcquisitionMethod.USER_UPLOAD.value,
        },
    )
    db.add(job)
    db.commit()
    db.refresh(document)
    db.refresh(version)
    db.refresh(job)
    return document, version, job, False


def execute_topic_collection_job(
    db: Session,
    *,
    job: ProcessingJob,
    storage: StorageBackend,
    discovery_engine: DiscoveryEngine | None = None,
    pipeline_service: IngestionPipelineService | None = None,
    robots_checker: RobotsPolicyChecker | None = None,
) -> dict[str, object]:
    """Execute a topic-based collection job with strict robots/SSRF enforcement and partial-failure reporting."""
    payload = job.payload_json or {}
    product_id = uuid.UUID(str(payload["product_id"]))
    release_id = uuid.UUID(str(payload["release_id"]))
    topic_id = uuid.UUID(str(payload["topic_id"]))
    subtopic_ids = [uuid.UUID(str(s)) for s in payload.get("subtopic_ids", [])]
    source_id = uuid.UUID(str(payload["source_id"]))

    selection = validate_collection_selection(
        db,
        product_id=product_id,
        release_id=release_id,
        topic_id=topic_id,
        subtopic_ids=subtopic_ids,
        source_id=source_id,
        require_crawlable_source=True,
    )
    source = selection.source
    assert source is not None

    explicit_urls: list[str] = [str(u) for u in payload.get("urls", []) if u]
    robots = robots_checker or RobotsPolicyChecker()

    # Live robots.txt check for web_crawl sources before doing anything
    if source.acquisition_method == AcquisitionMethod.WEB_CRAWL.value and source.base_url:
        if not robots.is_allowed(source.base_url, respect_robots_txt=source.respect_robots_txt):
            source.access_status = SourceAccessStatus.RESTRICTED_ROBOTS.value
            source.last_validated_at = datetime.now(UTC)
            msg = f"Source '{source.name}' blocked by robots.txt ({source.base_url})."
            job.status = JobStatus.FAILED.value
            job.outcome = JobOutcome.BLOCKED_ROBOTS.value
            job.error_code = "BLOCKED_BY_ROBOTS_TXT"
            job.error_message = msg
            job.completed_at = datetime.now(UTC)
            db.add(
                ProcessingHistory(
                    job_id=job.id,
                    stage=JobStage.FETCHING.value,
                    status=JobStatus.FAILED.value,
                    outcome=JobOutcome.BLOCKED_ROBOTS.value,
                    message=msg,
                )
            )
            db.commit()
            return {"status": "failed", "outcome": JobOutcome.BLOCKED_ROBOTS.value, "reason": msg}

    # Discover URLs if none explicitly provided
    target_urls = list(explicit_urls)
    if not target_urls and source.base_url:
        engine = discovery_engine or DiscoveryEngine(robots_checker=robots)
        report = engine.discover_with_report(
            source.base_url,
            allowed_domains=source.allowed_domains or None,
            max_depth=int(payload.get("max_depth", source.max_depth)),
            max_pages=int(payload.get("max_pages", source.max_pages)),
            respect_robots_txt=source.respect_robots_txt,
        )
        target_urls = [link.url for link in report.links]
        if not target_urls:
            blocked = report.rejection_reasons.get("blocked_robots", 0) > 0
            outcome = JobOutcome.BLOCKED_ROBOTS.value if blocked else JobOutcome.FAILED_PERMANENT.value
            msg = "; ".join(report.warnings) or "Zero documents discovered for topic collection."
            job.status = JobStatus.FAILED.value
            job.outcome = outcome
            job.error_code = "BLOCKED_BY_ROBOTS_TXT" if blocked else "ZERO_DOCUMENTS_COLLECTED"
            job.error_message = msg
            job.completed_at = datetime.now(UTC)
            db.add(
                ProcessingHistory(
                    job_id=job.id,
                    stage=JobStage.FINALIZING.value,
                    status=JobStatus.FAILED.value,
                    outcome=outcome,
                    message=msg,
                )
            )
            db.commit()
            return {"status": "failed", "outcome": outcome, "reason": msg}

    pipeline = pipeline_service or IngestionPipelineService(
        db=db,
        storage=storage,
        robots_checker=robots,
    )

    succeeded_count = 0
    duplicate_count = 0
    failed_count = 0
    errors: list[str] = []

    for url in target_urls:
        try:
            out = pipeline.ingest_url(source=source, url=url)
            if out.document_id is not None:
                doc = db.get(Document, out.document_id)
                if doc is not None:
                    map_document_to_catalogue(
                        db,
                        document=doc,
                        product=selection.product,
                        release=selection.release,
                        topic=selection.topic,
                        subtopics=selection.subtopics,
                        acquisition_method=source.acquisition_method,
                    )
                    db.commit()
            if out.is_duplicate:
                duplicate_count += 1
            elif out.outcome == JobOutcome.SUCCEEDED.value:
                succeeded_count += 1
            else:
                failed_count += 1
                errors.append(f"{url}: {out.message}")
        except Exception as exc:
            db.rollback()
            failed_count += 1
            errors.append(f"{url}: {exc}")

    now = datetime.now(UTC)
    job.completed_at = now
    total_collected = succeeded_count + duplicate_count

    if total_collected == 0:
        job.status = JobStatus.FAILED.value
        job.outcome = JobOutcome.FAILED_PERMANENT.value
        job.error_code = "ZERO_DOCUMENTS_COLLECTED"
        job.error_message = "; ".join(errors[:5]) or "All collection URLs failed."
        final_status = JobStatus.FAILED.value
    elif failed_count > 0:
        source.last_collected_at = now
        job.status = JobStatus.COMPLETED.value
        job.outcome = JobOutcome.PARTIAL_SUCCESS.value
        job.error_code = "PARTIAL_FAILURE"
        job.error_message = "; ".join(errors[:5])
        final_status = JobStatus.COMPLETED.value
    else:
        source.last_collected_at = now
        job.status = JobStatus.COMPLETED.value
        job.outcome = JobOutcome.SUCCEEDED.value
        final_status = JobStatus.COMPLETED.value

    summary_msg = (
        f"Topic collection finished: succeeded={succeeded_count}, "
        f"duplicates={duplicate_count}, failed={failed_count}."
    )
    job.current_stage = JobStage.FINALIZING.value
    db.add(
        ProcessingHistory(
            job_id=job.id,
            stage=JobStage.FINALIZING.value,
            status=final_status,
            outcome=job.outcome,
            message=summary_msg,
            details_json={
                "succeeded": succeeded_count,
                "duplicates": duplicate_count,
                "failed": failed_count,
                "errors": errors[:10],
            },
        )
    )
    db.commit()

    return {
        "status": final_status,
        "outcome": job.outcome,
        "succeeded": succeeded_count,
        "duplicates": duplicate_count,
        "failed": failed_count,
    }

