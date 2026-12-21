"""End-to-end URL ingestion pipeline: download, deduplicate, version, store, and extract."""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.enums import (
    DiscoveredUrlStatus,
    DocumentStatus,
    ExtractionStatus,
    JobOutcome,
    JobStage,
    JobStatus,
)
from app.models.extraction import ExtractedContent, ExtractedSection
from app.models.ingestion import DiscoveredUrl, Document, DocumentVersion, Source
from app.models.processing import ProcessingHistory, ProcessingJob
from app.services.downloader import DocumentDownloader, DownloadedDocument
from app.services.extractor import ContentExtractor, ExtractionResult
from app.services.robots import RobotsPolicyChecker
from app.services.security import build_storage_key, normalize_url
from app.storage.base import StorageBackend

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class IngestionOutcome:
    """Result summary of ingesting a single URL."""

    document_id: uuid.UUID | None
    document_version_id: uuid.UUID | None
    outcome: str
    is_duplicate: bool
    version_number: int | None = None
    message: str = ""


class IngestionPipelineService:
    """Coordinates download, multi-level deduplication, versioning, storage, and extraction."""

    def __init__(
        self,
        db: Session,
        storage: StorageBackend,
        downloader: DocumentDownloader | None = None,
        extractor: ContentExtractor | None = None,
        robots_checker: RobotsPolicyChecker | None = None,
    ) -> None:
        self.db = db
        self.storage = storage
        self.downloader = downloader or DocumentDownloader()
        self.extractor = extractor or ContentExtractor()
        self.robots = robots_checker or RobotsPolicyChecker()

    def _record_history(
        self,
        job: ProcessingJob | None,
        *,
        stage: str,
        status: str,
        message: str,
        outcome: str | None = None,
        document_version_id: uuid.UUID | None = None,
        details: dict | None = None,
    ) -> None:
        if job is None:
            return
        job.current_stage = stage
        job.status = status
        if outcome is not None:
            job.outcome = outcome
        self.db.add(
            ProcessingHistory(
                job_id=job.id,
                document_version_id=document_version_id,
                stage=stage,
                status=status,
                outcome=outcome,
                message=message,
                details_json=details or {},
            )
        )

    def _find_existing_document(
        self,
        source_id: uuid.UUID,
        *,
        canonical_url: str,
        original_url: str,
    ) -> Document | None:
        """Level 1 & 2 deduplication: match by canonical URL or original URL within source."""
        doc = self.db.scalar(
            select(Document).where(
                Document.source_id == source_id,
                Document.canonical_url == canonical_url,
            )
        )
        if doc is not None:
            return doc

        return self.db.scalar(
            select(Document).where(
                Document.source_id == source_id,
                Document.original_url == original_url,
            )
        )

    def ingest_url(
        self,
        *,
        source: Source,
        url: str,
        job: ProcessingJob | None = None,
        discovered_url: DiscoveredUrl | None = None,
    ) -> IngestionOutcome:
        """Execute full ingestion pipeline for a single URL within a DB session."""
        norm_requested = normalize_url(url)

        if not self.robots.is_allowed(url, respect_robots_txt=source.respect_robots_txt):
            msg = f"Blocked by robots.txt: {url}"
            if discovered_url is not None:
                discovered_url.status = DiscoveredUrlStatus.BLOCKED_ROBOTS.value
                discovered_url.last_error = msg
            if job is not None:
                job.completed_at = datetime.now(UTC)
            self._record_history(
                job,
                stage=JobStage.FETCHING.value,
                status=JobStatus.FAILED.value,
                outcome=JobOutcome.BLOCKED_ROBOTS.value,
                message=msg,
            )
            self.db.commit()
            return IngestionOutcome(
                document_id=None,
                document_version_id=None,
                outcome=JobOutcome.BLOCKED_ROBOTS.value,
                is_duplicate=False,
                message=msg,
            )

        # Stage 1: Fetch
        self._record_history(
            job,
            stage=JobStage.FETCHING.value,
            status=JobStatus.RUNNING.value,
            message=f"Downloading {url}",
        )
        self.db.flush()

        allowed_domains = source.allowed_domains or None
        downloaded: DownloadedDocument = self.downloader.download(
            url,
            allowed_domains=allowed_domains,
        )

        # Stage 2: Extract (needed early for canonical URL & fingerprint)
        self._record_history(
            job,
            stage=JobStage.EXTRACTING.value,
            status=JobStatus.RUNNING.value,
            message=f"Extracting {downloaded.document_type} content ({downloaded.byte_size} bytes)",
        )
        extraction: ExtractionResult = self.extractor.extract(
            downloaded.content,
            downloaded.document_type,
            base_url=downloaded.final_url,
        )

        canonical_candidate = extraction.canonical_url or downloaded.final_url
        canonical_norm = normalize_url(canonical_candidate)

        # Level 1 & 2: Find existing logical Document
        document = self._find_existing_document(
            source.id,
            canonical_url=canonical_norm,
            original_url=norm_requested,
        )

        if document is None:
            document = Document(
                id=uuid.uuid4(),
                source_id=source.id,
                canonical_url=canonical_norm,
                original_url=norm_requested,
                title=(extraction.title or downloaded.suggested_filename)[:512],
                document_type=downloaded.document_type,
                sap_product_category=source.sap_product_category,
                language=extraction.language,
                status=DocumentStatus.ACTIVE.value,
                extraction_status=extraction.status,
                processing_status=JobStatus.RUNNING.value,
            )
            self.db.add(document)
            self.db.flush()
        else:
            # Level 3: SHA-256 content hash deduplication on existing Document
            existing_version = self.db.scalar(
                select(DocumentVersion).where(
                    DocumentVersion.document_id == document.id,
                    DocumentVersion.content_hash == downloaded.content_hash,
                )
            )
            if existing_version is not None:
                document.processing_status = JobStatus.COMPLETED.value
                if discovered_url is not None:
                    discovered_url.status = DiscoveredUrlStatus.SKIPPED_DUPLICATE.value
                    discovered_url.document_id = document.id
                if job is not None:
                    job.document_id = document.id
                    job.document_version_id = existing_version.id
                    job.completed_at = datetime.now(UTC)
                self._record_history(
                    job,
                    stage=JobStage.FINALIZING.value,
                    status=JobStatus.COMPLETED.value,
                    outcome=JobOutcome.SKIPPED_DUPLICATE.value,
                    document_version_id=existing_version.id,
                    message=f"Duplicate content hash {downloaded.content_hash[:12]}...; preserved v{existing_version.version_number}",
                )
                self.db.commit()
                return IngestionOutcome(
                    document_id=document.id,
                    document_version_id=existing_version.id,
                    outcome=JobOutcome.SKIPPED_DUPLICATE.value,
                    is_duplicate=True,
                    version_number=existing_version.version_number,
                    message="Identical content already preserved.",
                )

        # Level 4: Check normalized content fingerprint across existing versions
        fingerprint_matched = False
        if extraction.content_fingerprint:
            fp_match = self.db.scalar(
                select(DocumentVersion.id).where(
                    DocumentVersion.document_id == document.id,
                    DocumentVersion.content_fingerprint == extraction.content_fingerprint,
                )
            )
            fingerprint_matched = fp_match is not None

        # Compute next version number (never overwrite previous versions)
        max_ver = self.db.scalar(
            select(func.coalesce(func.max(DocumentVersion.version_number), 0)).where(
                DocumentVersion.document_id == document.id
            )
        )
        next_version = int(max_ver or 0) + 1

        # Stage 3: Preserve raw file in StorageBackend
        storage_key = build_storage_key(
            product_category=source.sap_product_category,
            document_type=downloaded.document_type,
            document_id=str(document.id),
            version_number=next_version,
            filename=downloaded.suggested_filename,
        )
        self.storage.save(storage_key, downloaded.content, content_type=downloaded.mime_type)

        self._record_history(
            job,
            stage=JobStage.PRESERVING.value,
            status=JobStatus.RUNNING.value,
            message=f"Stored v{next_version} at {storage_key}",
        )

        new_version = DocumentVersion(
            id=uuid.uuid4(),
            document_id=document.id,
            version_number=next_version,
            content_hash=downloaded.content_hash,
            content_fingerprint=extraction.content_fingerprint or None,
            raw_storage_key=storage_key,
            mime_type=downloaded.mime_type,
            byte_size=downloaded.byte_size,
            source_url=downloaded.final_url,
            etag=downloaded.etag,
            last_modified=downloaded.last_modified,
            published_at=downloaded.published_at,
            downloaded_at=downloaded.downloaded_at,
            metadata_json={
                "requested_url": downloaded.requested_url,
                "status_code": downloaded.status_code,
                "fingerprint_matched": fingerprint_matched,
                "extraction_warning": extraction.warning,
            },
        )
        self.db.add(new_version)
        self.db.flush()

        # Persist ExtractedContent + ExtractedSections
        extracted_content = ExtractedContent(
            id=uuid.uuid4(),
            document_version_id=new_version.id,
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
        self.db.add(extracted_content)
        self.db.flush()

        for sec in extraction.sections:
            self.db.add(
                ExtractedSection(
                    extracted_content_id=extracted_content.id,
                    section_order=sec.section_order,
                    heading_level=sec.heading_level,
                    heading=sec.heading,
                    anchor=sec.anchor,
                    content_text=sec.content_text,
                    page_number=sec.page_number,
                )
            )

        # Update document pointers and statuses
        document.current_version_id = new_version.id
        if extraction.title:
            document.title = extraction.title[:512]
        if extraction.language:
            document.language = extraction.language
        document.extraction_status = extraction.status
        document.processing_status = JobStatus.COMPLETED.value
        document.last_error = extraction.warning

        if discovered_url is not None:
            discovered_url.status = DiscoveredUrlStatus.INGESTED.value
            discovered_url.document_id = document.id
            discovered_url.last_error = None

        if job is not None:
            job.document_id = document.id
            job.document_version_id = new_version.id
            job.completed_at = datetime.now(UTC)

        self._record_history(
            job,
            stage=JobStage.FINALIZING.value,
            status=JobStatus.COMPLETED.value,
            outcome=JobOutcome.SUCCEEDED.value,
            document_version_id=new_version.id,
            message=f"Ingested v{next_version} ({extraction.word_count} words extracted)",
        )
        self.db.commit()

        return IngestionOutcome(
            document_id=document.id,
            document_version_id=new_version.id,
            outcome=JobOutcome.SUCCEEDED.value,
            is_duplicate=False,
            version_number=next_version,
            message="Ingested and extracted successfully.",
        )

