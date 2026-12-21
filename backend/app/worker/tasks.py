"""Celery background tasks for source discovery, URL ingestion, and extraction."""

import logging
import uuid
from datetime import UTC, datetime

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.enums import (
    DiscoveredUrlStatus,
    JobOutcome,
    JobStage,
    JobStatus,
    JobType,
)
from app.models.ingestion import DiscoveredUrl, Source
from app.models.processing import ProcessingHistory, ProcessingJob
from app.services.discovery import DiscoveryEngine
from app.services.downloader import DownloadError
from app.services.archive_publishing import ArchivePublishingError, ArchivePublishingService
from app.services.classification_pipeline import ClassificationError, ClassificationPipelineService
from app.services.ingestion_pipeline import IngestionPipelineService
from app.services.pdf_pipeline import PdfGenerationError, PdfPublishingService
from app.services.security import SSRFError
from app.services.topic_collection import CollectionValidationError, execute_topic_collection_job
from app.services.topic_pdf_publishing import TopicPdfPublishingService, TopicPublishingError
from app.storage.factory import get_storage_backend
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)


def _append_history(
    db,
    job: ProcessingJob,
    *,
    stage: str,
    status: str,
    message: str,
    outcome: str | None = None,
    details: dict | None = None,
) -> None:
    job.current_stage = stage
    job.status = status
    if outcome is not None:
        job.outcome = outcome
    db.add(
        ProcessingHistory(
            job_id=job.id,
            stage=stage,
            status=status,
            outcome=outcome,
            message=message,
            details_json=details or {},
        )
    )


@celery_app.task(bind=True, name="worker.discover_source", max_retries=3)
def discover_source_task(self, job_id: str) -> dict[str, object]:
    """Discover documentation URLs for a registered Source."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        source_id_str = job.payload_json.get("source_id")
        source = db.get(Source, uuid.UUID(str(source_id_str))) if source_id_str else None
        if source is None or not source.base_url:
            job.completed_at = datetime.now(UTC)
            job.error_code = "INVALID_SOURCE"
            job.error_message = "Source not found or missing base_url."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        _append_history(
            db,
            job,
            stage=JobStage.FETCHING.value,
            status=JobStatus.RUNNING.value,
            message=f"Starting discovery for {source.base_url}",
        )
        db.commit()

        settings = get_settings()
        engine = DiscoveryEngine(settings=settings)
        report = engine.discover_with_report(
            source.base_url,
            allowed_domains=source.allowed_domains or None,
            max_depth=int(job.payload_json.get("max_depth", source.max_depth)),
            max_pages=int(job.payload_json.get("max_pages", source.max_pages)),
            respect_robots_txt=source.respect_robots_txt,
            include_sitemap=bool(job.payload_json.get("include_sitemap", True)),
        )
        discovered = report.links

        created_urls: list[DiscoveredUrl] = []
        for link in discovered:
            existing = db.scalar(
                select(DiscoveredUrl).where(
                    DiscoveredUrl.source_id == source.id,
                    DiscoveredUrl.normalized_url == link.normalized_url,
                )
            )
            if existing is not None:
                continue
            row = DiscoveredUrl(
                id=uuid.uuid4(),
                source_id=source.id,
                discovery_job_id=job.id,
                url=link.url,
                normalized_url=link.normalized_url,
                depth=link.depth,
                discovered_from_url=link.discovered_from_url,
                discovery_method=link.discovery_method,
                status=DiscoveredUrlStatus.PENDING.value,
            )
            db.add(row)
            created_urls.append(row)

        source.last_crawled_at = datetime.now(UTC)
        job.completed_at = datetime.now(UTC)

        diag_details = {
            "candidate_count": report.candidate_count,
            "accepted_count": report.accepted_count,
            "rejected_count": report.rejected_count,
            "rejection_reasons": report.rejection_reasons,
            "persisted_count": len(created_urls),
            "spa_detected": report.spa_detected,
            "warnings": report.warnings,
        }

        if not discovered:
            blocked_by_robots = report.rejection_reasons.get("blocked_robots", 0) > 0
            outcome = (
                JobOutcome.BLOCKED_ROBOTS.value
                if blocked_by_robots
                else JobOutcome.FAILED_PERMANENT.value
            )
            error_code = "BLOCKED_BY_ROBOTS_TXT" if blocked_by_robots else "ZERO_URLS_DISCOVERED"
            diag_msg = "; ".join(report.warnings) if report.warnings else (
                f"0 URLs discovered (candidates={report.candidate_count}, "
                f"rejected={report.rejected_count}, reasons={report.rejection_reasons})."
            )
            source.health_status = "degraded"
            source.last_error = diag_msg
            job.error_code = error_code
            job.error_message = diag_msg
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=outcome,
                message=diag_msg,
                details=diag_details,
            )
            db.commit()
            return {
                "status": "failed",
                "error_code": error_code,
                "reason": diag_msg,
                **diag_details,
            }

        source.health_status = "healthy"
        source.last_error = None
        _append_history(
            db,
            job,
            stage=JobStage.FINALIZING.value,
            status=JobStatus.COMPLETED.value,
            outcome=JobOutcome.SUCCEEDED.value,
            message=(
                f"Discovered {len(discovered)} URLs ({len(created_urls)} new, "
                f"candidates={report.candidate_count}, rejected={report.rejected_count})."
            ),
            details=diag_details,
        )
        db.commit()

        if job.payload_json.get("auto_ingest") and created_urls:
            for d_url in created_urls:
                ingest_job = ProcessingJob(
                    id=uuid.uuid4(),
                    job_type=JobType.INGEST_URL.value,
                    idempotency_key=f"ingest:{source.id}:{d_url.normalized_url}",
                    status=JobStatus.QUEUED.value,
                    current_stage=JobStage.PENDING.value,
                    payload_json={
                        "source_id": str(source.id),
                        "url": d_url.url,
                        "discovered_url_id": str(d_url.id),
                    },
                )
                db.add(ingest_job)
                d_url.status = DiscoveredUrlStatus.QUEUED.value
                db.flush()
                task = ingest_url_task.delay(str(ingest_job.id))
                ingest_job.celery_task_id = task.id
            db.commit()

        return {
            "status": "completed",
            "discovered_total": len(discovered),
            "new_urls": len(created_urls),
        }

    except SoftTimeLimitExceeded as exc:
        db.rollback()
        logger.warning("Discovery task timed out for job %s", job_id)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "TIMEOUT"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_RETRYABLE.value,
                message="Discovery task exceeded soft time limit.",
            )
            db.commit()
        return {"status": "failed", "reason": "timeout"}
    except Exception as exc:
        db.rollback()
        logger.exception("Discovery task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "DISCOVERY_ERROR"
            job.error_message = str(exc)
            if job.attempt_count < job.max_attempts:
                _append_history(
                    db,
                    job,
                    stage=job.current_stage,
                    status=JobStatus.QUEUED.value,
                    outcome=JobOutcome.FAILED_RETRYABLE.value,
                    message=f"Retrying discovery after error: {exc}",
                )
                db.commit()
                raise self.retry(exc=exc, countdown=min(2**job.attempt_count * 5, 120))
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Discovery failed permanently: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.analyze_document", max_retries=2)
def analyze_document_task(self, job_id: str) -> dict[str, object]:
    """Run Sprint 3 rule-based content analysis, topic classification, and version validation."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        document_id = job.payload_json.get("document_id")
        if not document_id:
            job.completed_at = datetime.now(UTC)
            job.error_code = "INVALID_PAYLOAD"
            job.error_message = "Analysis job missing document_id."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        version_id = job.payload_json.get("document_version_id")
        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.CLASSIFYING.value
        db.commit()

        service = ClassificationPipelineService(db=db)
        cls_record = service.analyze_and_classify(
            document_id=uuid.UUID(str(document_id)),
            version_id=uuid.UUID(str(version_id)) if version_id else None,
            job=job,
        )
        return {
            "status": "completed",
            "classification_id": str(cls_record.id),
            "confidence_score": cls_record.confidence_score,
        }

    except ClassificationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Document analysis task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ANALYSIS_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected analysis error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.collect_topic", max_retries=2)
def collect_topic_task(self, job_id: str) -> dict[str, object]:
    """Execute a Sprint 2 topic-based collection job asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FETCHING.value
        db.commit()

        storage = get_storage_backend()
        return execute_topic_collection_job(db=db, job=job, storage=storage)

    except CollectionValidationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic collection task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "COLLECTION_ERROR"
            job.error_message = str(exc)
            if job.attempt_count < job.max_attempts:
                _append_history(
                    db,
                    job,
                    stage=job.current_stage,
                    status=JobStatus.QUEUED.value,
                    outcome=JobOutcome.FAILED_RETRYABLE.value,
                    message=f"Retrying topic collection after error: {exc}",
                )
                db.commit()
                raise self.retry(exc=exc, countdown=min(2**job.attempt_count * 5, 60))
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Topic collection failed permanently: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.analyze_document", max_retries=2)
def analyze_document_task(self, job_id: str) -> dict[str, object]:
    """Run Sprint 3 rule-based content analysis, topic classification, and version validation."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        document_id = job.payload_json.get("document_id")
        if not document_id:
            job.completed_at = datetime.now(UTC)
            job.error_code = "INVALID_PAYLOAD"
            job.error_message = "Analysis job missing document_id."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        version_id = job.payload_json.get("document_version_id")
        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.CLASSIFYING.value
        db.commit()

        service = ClassificationPipelineService(db=db)
        cls_record = service.analyze_and_classify(
            document_id=uuid.UUID(str(document_id)),
            version_id=uuid.UUID(str(version_id)) if version_id else None,
            job=job,
        )
        return {
            "status": "completed",
            "classification_id": str(cls_record.id),
            "confidence_score": cls_record.confidence_score,
        }

    except ClassificationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Document analysis task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ANALYSIS_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected analysis error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.generate_pdf", max_retries=2)
def generate_pdf_task(self, job_id: str) -> dict[str, object]:
    """Generate and store a versioned PDF artifact for an ingested document version."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        document_id = job.payload_json.get("document_id")
        if not document_id:
            job.completed_at = datetime.now(UTC)
            job.error_code = "INVALID_PAYLOAD"
            job.error_message = "PDF job missing document_id."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        version_id = job.payload_json.get("document_version_id")
        template_id = job.payload_json.get("template_id")
        template_code = job.payload_json.get("template_code")
        module_or_component = job.payload_json.get("module_or_component")

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        db.commit()

        storage = get_storage_backend()
        service = PdfPublishingService(db=db, storage=storage)
        artifact = service.generate_pdf(
            document_id=uuid.UUID(str(document_id)),
            version_id=uuid.UUID(str(version_id)) if version_id else None,
            template_id=uuid.UUID(str(template_id)) if template_id else None,
            template_code=str(template_code) if template_code else None,
            module_or_component=str(module_or_component) if module_or_component else None,
            job=job,
        )
        return {
            "status": "completed",
            "artifact_id": str(artifact.id),
            "generation_number": artifact.generation_number,
            "storage_key": artifact.storage_key,
        }

    except SoftTimeLimitExceeded as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "TIMEOUT"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_RETRYABLE.value,
                message="PDF generation exceeded soft time limit.",
            )
            db.commit()
        return {"status": "failed", "reason": "timeout"}

    except PdfGenerationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("PDF generation task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PDF_ERROR"
            job.error_message = str(exc)
            if job.attempt_count < job.max_attempts:
                _append_history(
                    db,
                    job,
                    stage=job.current_stage,
                    status=JobStatus.QUEUED.value,
                    outcome=JobOutcome.FAILED_RETRYABLE.value,
                    message=f"Retrying PDF generation after error: {exc}",
                )
                db.commit()
                raise self.retry(exc=exc, countdown=min(2**job.attempt_count * 5, 60))
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"PDF generation failed permanently: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.analyze_document", max_retries=2)
def analyze_document_task(self, job_id: str) -> dict[str, object]:
    """Run Sprint 3 rule-based content analysis, topic classification, and version validation."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        document_id = job.payload_json.get("document_id")
        if not document_id:
            job.completed_at = datetime.now(UTC)
            job.error_code = "INVALID_PAYLOAD"
            job.error_message = "Analysis job missing document_id."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        version_id = job.payload_json.get("document_version_id")
        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.CLASSIFYING.value
        db.commit()

        service = ClassificationPipelineService(db=db)
        cls_record = service.analyze_and_classify(
            document_id=uuid.UUID(str(document_id)),
            version_id=uuid.UUID(str(version_id)) if version_id else None,
            job=job,
        )
        return {
            "status": "completed",
            "classification_id": str(cls_record.id),
            "confidence_score": cls_record.confidence_score,
        }

    except ClassificationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Document analysis task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ANALYSIS_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected analysis error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.collect_topic", max_retries=2)
def collect_topic_task(self, job_id: str) -> dict[str, object]:
    """Execute a Sprint 2 topic-based collection job asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FETCHING.value
        db.commit()

        storage = get_storage_backend()
        return execute_topic_collection_job(db=db, job=job, storage=storage)

    except CollectionValidationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic collection task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "COLLECTION_ERROR"
            job.error_message = str(exc)
            if job.attempt_count < job.max_attempts:
                _append_history(
                    db,
                    job,
                    stage=job.current_stage,
                    status=JobStatus.QUEUED.value,
                    outcome=JobOutcome.FAILED_RETRYABLE.value,
                    message=f"Retrying topic collection after error: {exc}",
                )
                db.commit()
                raise self.retry(exc=exc, countdown=min(2**job.attempt_count * 5, 60))
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Topic collection failed permanently: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.analyze_document", max_retries=2)
def analyze_document_task(self, job_id: str) -> dict[str, object]:
    """Run Sprint 3 rule-based content analysis, topic classification, and version validation."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        document_id = job.payload_json.get("document_id")
        if not document_id:
            job.completed_at = datetime.now(UTC)
            job.error_code = "INVALID_PAYLOAD"
            job.error_message = "Analysis job missing document_id."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        version_id = job.payload_json.get("document_version_id")
        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.CLASSIFYING.value
        db.commit()

        service = ClassificationPipelineService(db=db)
        cls_record = service.analyze_and_classify(
            document_id=uuid.UUID(str(document_id)),
            version_id=uuid.UUID(str(version_id)) if version_id else None,
            job=job,
        )
        return {
            "status": "completed",
            "classification_id": str(cls_record.id),
            "confidence_score": cls_record.confidence_score,
        }

    except ClassificationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Document analysis task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ANALYSIS_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected analysis error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.ingest_url", max_retries=3)
def ingest_url_task(self, job_id: str) -> dict[str, object]:
    """Download, deduplicate, version, store, and extract a single documentation URL."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        source_id = job.payload_json.get("source_id")
        url = job.payload_json.get("url")
        discovered_url_id = job.payload_json.get("discovered_url_id")

        source = db.get(Source, uuid.UUID(str(source_id))) if source_id else None
        discovered_url = (
            db.get(DiscoveredUrl, uuid.UUID(str(discovered_url_id)))
            if discovered_url_id
            else None
        )

        if source is None or not url:
            job.completed_at = datetime.now(UTC)
            job.error_code = "INVALID_PAYLOAD"
            job.error_message = "Ingestion job missing source_id or url."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        db.commit()

        storage = get_storage_backend()
        pipeline = IngestionPipelineService(db=db, storage=storage)
        outcome = pipeline.ingest_url(
            source=source,
            url=str(url),
            job=job,
            discovered_url=discovered_url,
        )
        return {
            "status": "completed",
            "outcome": outcome.outcome,
            "document_id": str(outcome.document_id) if outcome.document_id else None,
            "version_number": outcome.version_number,
        }

    except (SSRFError, DownloadError) as exc:
        db.rollback()
        retryable = isinstance(exc, DownloadError) and exc.retryable
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            discovered_url_id = job.payload_json.get("discovered_url_id")
            if discovered_url_id:
                d_url = db.get(DiscoveredUrl, uuid.UUID(str(discovered_url_id)))
                if d_url is not None:
                    d_url.status = DiscoveredUrlStatus.FAILED.value
                    d_url.last_error = exc.message

            if retryable and job.attempt_count < job.max_attempts:
                _append_history(
                    db,
                    job,
                    stage=job.current_stage,
                    status=JobStatus.QUEUED.value,
                    outcome=JobOutcome.FAILED_RETRYABLE.value,
                    message=f"Retrying after transient error: {exc.message}",
                )
                db.commit()
                raise self.retry(exc=exc, countdown=min(2**job.attempt_count * 5, 120))

            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Ingestion task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "INGESTION_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.analyze_document", max_retries=2)
def analyze_document_task(self, job_id: str) -> dict[str, object]:
    """Run Sprint 3 rule-based content analysis, topic classification, and version validation."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        document_id = job.payload_json.get("document_id")
        if not document_id:
            job.completed_at = datetime.now(UTC)
            job.error_code = "INVALID_PAYLOAD"
            job.error_message = "Analysis job missing document_id."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        version_id = job.payload_json.get("document_version_id")
        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.CLASSIFYING.value
        db.commit()

        service = ClassificationPipelineService(db=db)
        cls_record = service.analyze_and_classify(
            document_id=uuid.UUID(str(document_id)),
            version_id=uuid.UUID(str(version_id)) if version_id else None,
            job=job,
        )
        return {
            "status": "completed",
            "classification_id": str(cls_record.id),
            "confidence_score": cls_record.confidence_score,
        }

    except ClassificationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Document analysis task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ANALYSIS_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected analysis error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.collect_topic", max_retries=2)
def collect_topic_task(self, job_id: str) -> dict[str, object]:
    """Execute a Sprint 2 topic-based collection job asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FETCHING.value
        db.commit()

        storage = get_storage_backend()
        return execute_topic_collection_job(db=db, job=job, storage=storage)

    except CollectionValidationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic collection task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "COLLECTION_ERROR"
            job.error_message = str(exc)
            if job.attempt_count < job.max_attempts:
                _append_history(
                    db,
                    job,
                    stage=job.current_stage,
                    status=JobStatus.QUEUED.value,
                    outcome=JobOutcome.FAILED_RETRYABLE.value,
                    message=f"Retrying topic collection after error: {exc}",
                )
                db.commit()
                raise self.retry(exc=exc, countdown=min(2**job.attempt_count * 5, 60))
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Topic collection failed permanently: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.analyze_document", max_retries=2)
def analyze_document_task(self, job_id: str) -> dict[str, object]:
    """Run Sprint 3 rule-based content analysis, topic classification, and version validation."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        document_id = job.payload_json.get("document_id")
        if not document_id:
            job.completed_at = datetime.now(UTC)
            job.error_code = "INVALID_PAYLOAD"
            job.error_message = "Analysis job missing document_id."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        version_id = job.payload_json.get("document_version_id")
        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.CLASSIFYING.value
        db.commit()

        service = ClassificationPipelineService(db=db)
        cls_record = service.analyze_and_classify(
            document_id=uuid.UUID(str(document_id)),
            version_id=uuid.UUID(str(version_id)) if version_id else None,
            job=job,
        )
        return {
            "status": "completed",
            "classification_id": str(cls_record.id),
            "confidence_score": cls_record.confidence_score,
        }

    except ClassificationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Document analysis task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ANALYSIS_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected analysis error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.generate_pdf", max_retries=2)
def generate_pdf_task(self, job_id: str) -> dict[str, object]:
    """Generate and store a versioned PDF artifact for an ingested document version."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        document_id = job.payload_json.get("document_id")
        if not document_id:
            job.completed_at = datetime.now(UTC)
            job.error_code = "INVALID_PAYLOAD"
            job.error_message = "PDF job missing document_id."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        version_id = job.payload_json.get("document_version_id")
        template_id = job.payload_json.get("template_id")
        template_code = job.payload_json.get("template_code")
        module_or_component = job.payload_json.get("module_or_component")

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        db.commit()

        storage = get_storage_backend()
        service = PdfPublishingService(db=db, storage=storage)
        artifact = service.generate_pdf(
            document_id=uuid.UUID(str(document_id)),
            version_id=uuid.UUID(str(version_id)) if version_id else None,
            template_id=uuid.UUID(str(template_id)) if template_id else None,
            template_code=str(template_code) if template_code else None,
            module_or_component=str(module_or_component) if module_or_component else None,
            job=job,
        )
        return {
            "status": "completed",
            "artifact_id": str(artifact.id),
            "generation_number": artifact.generation_number,
            "storage_key": artifact.storage_key,
        }

    except SoftTimeLimitExceeded as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "TIMEOUT"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_RETRYABLE.value,
                message="PDF generation exceeded soft time limit.",
            )
            db.commit()
        return {"status": "failed", "reason": "timeout"}

    except PdfGenerationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("PDF generation task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PDF_ERROR"
            job.error_message = str(exc)
            if job.attempt_count < job.max_attempts:
                _append_history(
                    db,
                    job,
                    stage=job.current_stage,
                    status=JobStatus.QUEUED.value,
                    outcome=JobOutcome.FAILED_RETRYABLE.value,
                    message=f"Retrying PDF generation after error: {exc}",
                )
                db.commit()
                raise self.retry(exc=exc, countdown=min(2**job.attempt_count * 5, 60))
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"PDF generation failed permanently: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.analyze_document", max_retries=2)
def analyze_document_task(self, job_id: str) -> dict[str, object]:
    """Run Sprint 3 rule-based content analysis, topic classification, and version validation."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        document_id = job.payload_json.get("document_id")
        if not document_id:
            job.completed_at = datetime.now(UTC)
            job.error_code = "INVALID_PAYLOAD"
            job.error_message = "Analysis job missing document_id."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        version_id = job.payload_json.get("document_version_id")
        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.CLASSIFYING.value
        db.commit()

        service = ClassificationPipelineService(db=db)
        cls_record = service.analyze_and_classify(
            document_id=uuid.UUID(str(document_id)),
            version_id=uuid.UUID(str(version_id)) if version_id else None,
            job=job,
        )
        return {
            "status": "completed",
            "classification_id": str(cls_record.id),
            "confidence_score": cls_record.confidence_score,
        }

    except ClassificationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Document analysis task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ANALYSIS_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected analysis error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.collect_topic", max_retries=2)
def collect_topic_task(self, job_id: str) -> dict[str, object]:
    """Execute a Sprint 2 topic-based collection job asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FETCHING.value
        db.commit()

        storage = get_storage_backend()
        return execute_topic_collection_job(db=db, job=job, storage=storage)

    except CollectionValidationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic collection task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "COLLECTION_ERROR"
            job.error_message = str(exc)
            if job.attempt_count < job.max_attempts:
                _append_history(
                    db,
                    job,
                    stage=job.current_stage,
                    status=JobStatus.QUEUED.value,
                    outcome=JobOutcome.FAILED_RETRYABLE.value,
                    message=f"Retrying topic collection after error: {exc}",
                )
                db.commit()
                raise self.retry(exc=exc, countdown=min(2**job.attempt_count * 5, 60))
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Topic collection failed permanently: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.analyze_document", max_retries=2)
def analyze_document_task(self, job_id: str) -> dict[str, object]:
    """Run Sprint 3 rule-based content analysis, topic classification, and version validation."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        document_id = job.payload_json.get("document_id")
        if not document_id:
            job.completed_at = datetime.now(UTC)
            job.error_code = "INVALID_PAYLOAD"
            job.error_message = "Analysis job missing document_id."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        version_id = job.payload_json.get("document_version_id")
        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.CLASSIFYING.value
        db.commit()

        service = ClassificationPipelineService(db=db)
        cls_record = service.analyze_and_classify(
            document_id=uuid.UUID(str(document_id)),
            version_id=uuid.UUID(str(version_id)) if version_id else None,
            job=job,
        )
        return {
            "status": "completed",
            "classification_id": str(cls_record.id),
            "confidence_score": cls_record.confidence_score,
        }

    except ClassificationError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Document analysis task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ANALYSIS_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected analysis error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.publish_topic_pdf", max_retries=2)
def publish_topic_pdf_task(self, job_id: str) -> dict[str, object]:
    """Execute Sprint 4 topic-based PDF publishing asynchronously."""
    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.GENERATING_PDF.value
        db.commit()

        storage = get_storage_backend()
        service = TopicPdfPublishingService(db=db, storage=storage)
        return service.execute_publishing_job(job=job)

    except TopicPublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}

    except Exception as exc:
        db.rollback()
        logger.exception("Topic PDF publishing task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "PUBLISHING_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected publishing error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()


@celery_app.task(bind=True, name="worker.create_zip_archive", max_retries=2)
def create_zip_archive_task(self, job_id: str) -> dict[str, object]:
    """Asynchronously package approved generated PDFs into a ZIP archive with manifest.json."""
    from app.models.artifact import PublishedArchive

    db = SessionLocal()
    try:
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status in (JobStatus.CANCELLED.value, JobStatus.COMPLETED.value):
            return {"status": job.status, "job_id": job_id}

        archive_id = job.payload_json.get("archive_id")
        archive = db.get(PublishedArchive, uuid.UUID(str(archive_id))) if archive_id else None
        if archive is None:
            job.completed_at = datetime.now(UTC)
            job.error_code = "ARCHIVE_NOT_FOUND"
            job.error_message = "PublishedArchive record not found."
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=job.error_message,
            )
            db.commit()
            return {"status": "failed", "reason": job.error_message}

        job.started_at = job.started_at or datetime.now(UTC)
        job.attempt_count += 1
        job.status = JobStatus.RUNNING.value
        job.current_stage = JobStage.FINALIZING.value
        db.commit()

        storage = get_storage_backend()
        service = ArchivePublishingService(db=db, storage=storage)
        updated = service.execute_archive_job(archive=archive, job=job)
        return {
            "status": updated.status,
            "archive_id": str(updated.id),
            "included_count": updated.included_count,
            "failed_count": updated.failed_count,
        }
    except ArchivePublishingError as exc:
        db.rollback()
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = exc.code
            job.error_message = exc.message
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=exc.message,
            )
            db.commit()
        return {"status": "failed", "reason": exc.message}
    except Exception as exc:
        db.rollback()
        logger.exception("ZIP archive task failed for job %s: %s", job_id, exc)
        job = db.get(ProcessingJob, uuid.UUID(job_id))
        if job is not None:
            job.error_code = "ARCHIVE_ERROR"
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            _append_history(
                db,
                job,
                stage=JobStage.FINALIZING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.FAILED_PERMANENT.value,
                message=f"Unexpected archive error: {exc}",
            )
            db.commit()
        return {"status": "failed", "reason": str(exc)}
    finally:
        db.close()

