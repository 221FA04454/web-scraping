"""Sprint 5 streaming ZIP archive packaging, manifest generation, and eligibility validation."""

from datetime import UTC, datetime
import hashlib
import json
import logging
from pathlib import Path
import tempfile
from typing import Any
import uuid
import zipfile

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import AppError
from app.models.artifact import ArtifactDocumentVersion, GeneratedArtifact, PublishedArchive
from app.models.enums import JobOutcome, JobStage, JobStatus
from app.models.ingestion import Document, DocumentTopic, DocumentVersion
from app.models.processing import ProcessingHistory, ProcessingJob
from app.models.review import ReviewRecord
from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic
from app.services.security import sanitize_filename
from app.storage.base import StorageBackend

logger = logging.getLogger(__name__)


class ArchivePublishingError(AppError):
    """Raised when ZIP archive validation or creation fails."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message, code="ARCHIVE_PUBLISHING_ERROR")
        self.status_code = status_code


class ArchivePublishingService:
    """Packages eligible published PDFs into a streaming ZIP archive with manifest.json."""

    def __init__(self, db: Session, storage: StorageBackend) -> None:
        self.db = db
        self.storage = storage

    def _validate_artifact_eligibility(
        self,
        artifact: GeneratedArtifact,
        *,
        product_id: uuid.UUID,
        release_id: uuid.UUID,
    ) -> str | None:
        """Return None if artifact is eligible for ZIP packaging, else return exclusion reason."""
        if artifact.product_id != product_id or artifact.release_id != release_id:
            return "Artifact belongs to a different SAP product or release."
        if artifact.include_unreviewed:
            return "Artifact includes unreviewed content."
        if not artifact.document_version_links:
            return "Artifact has no source document provenance links."

        for link in artifact.document_version_links:
            ver = self.db.get(DocumentVersion, link.document_version_id)
            if ver is None:
                return f"Missing source DocumentVersion {link.document_version_id}."
            doc = self.db.get(Document, ver.document_id)
            if doc is None:
                return f"Missing source Document {ver.document_id}."

            cur_rev = self.db.scalar(
                select(ReviewRecord).where(
                    ReviewRecord.document_version_id == ver.id,
                    ReviewRecord.is_current.is_(True),
                )
            )
            if cur_rev is None or cur_rev.review_status != "approved":
                return f"Source document '{doc.title}' does not have an approved ReviewRecord."

            has_approved_topic = (
                self.db.scalar(
                    select(DocumentTopic.id).where(
                        DocumentTopic.document_id == doc.id,
                        DocumentTopic.mapping_source == "human_approved",
                        DocumentTopic.is_verified.is_(True),
                        DocumentTopic.review_status == "approved",
                    )
                )
                is not None
            )
            if not has_approved_topic:
                return f"Source document '{doc.title}' has no verified human_approved topic mapping."

        if not artifact.storage_key or not self.storage.exists(artifact.storage_key):
            return "PDF file missing in storage."

        return None

    def execute_archive_job(
        self,
        *,
        archive: PublishedArchive,
        job: ProcessingJob | None = None,
    ) -> PublishedArchive:
        """Build ZIP archive from requested artifact_ids and persist to StorageBackend."""
        product = self.db.get(SapProduct, archive.product_id)
        release = self.db.get(SapRelease, archive.release_id)
        if product is None or release is None:
            raise ArchivePublishingError("Invalid product or release for archive.", status_code=404)

        archive.status = "running"
        self.db.flush()

        candidate_ids: list[str] = []
        if job and job.payload_json:
            candidate_ids = [str(x) for x in job.payload_json.get("artifact_ids", [])]
        elif archive.included_artifact_ids:
            candidate_ids = [str(x) for x in archive.included_artifact_ids]

        # Deduplicate while preserving order
        unique_ids = list(dict.fromkeys(candidate_ids))

        included_records: list[dict[str, Any]] = []
        excluded_records: list[dict[str, Any]] = []
        seen_zip_names: set[str] = set()
        now = datetime.now(UTC)

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp_file:
                tmp_path = Path(tmp_file.name)

            with zipfile.ZipFile(tmp_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                for raw_id in unique_ids:
                    try:
                        art_uuid = uuid.UUID(raw_id)
                    except ValueError:
                        excluded_records.append(
                            {"artifact_id": raw_id, "reason": "Invalid artifact UUID."}
                        )
                        continue

                    artifact = self.db.scalar(
                        select(GeneratedArtifact)
                        .options(selectinload(GeneratedArtifact.document_version_links))
                        .where(GeneratedArtifact.id == art_uuid)
                    )
                    if artifact is None:
                        excluded_records.append(
                            {"artifact_id": raw_id, "reason": "Artifact not found."}
                        )
                        continue

                    exclusion_reason = self._validate_artifact_eligibility(
                        artifact,
                        product_id=product.id,
                        release_id=release.id,
                    )
                    if exclusion_reason is not None:
                        excluded_records.append(
                            {
                                "artifact_id": str(artifact.id),
                                "title": artifact.title,
                                "reason": exclusion_reason,
                            }
                        )
                        continue

                    # Safe ZIP entry name (prevent path traversal & collisions)
                    base_safe = sanitize_filename(
                        artifact.file_name or f"{artifact.id}.pdf",
                        default=f"{artifact.id}.pdf",
                    )
                    if not base_safe.lower().endswith(".pdf"):
                        base_safe = f"{base_safe}.pdf"
                    entry_name = base_safe
                    counter = 2
                    while entry_name in seen_zip_names:
                        stem = base_safe[:-4]
                        entry_name = f"{stem}_{counter}.pdf"
                        counter += 1
                    seen_zip_names.add(entry_name)

                    # Stream one PDF at a time into the ZIP archive
                    pdf_bytes = self.storage.read(artifact.storage_key)
                    zf.writestr(f"pdfs/{entry_name}", pdf_bytes)

                    topic_obj = self.db.get(SapTopic, artifact.topic_id) if artifact.topic_id else None
                    source_doc_ids = list(
                        dict.fromkeys(
                            str(v.document_id)
                            for l in artifact.document_version_links
                            if (v := self.db.get(DocumentVersion, l.document_version_id)) is not None
                        )
                    )
                    included_records.append(
                        {
                            "artifact_id": str(artifact.id),
                            "title": artifact.title,
                            "file_name": f"pdfs/{entry_name}",
                            "artifact_type": artifact.artifact_type,
                            "topic_id": str(artifact.topic_id) if artifact.topic_id else None,
                            "topic_code": topic_obj.code if topic_obj else None,
                            "document_count": len(source_doc_ids),
                            "generation_date": artifact.created_at.isoformat(),
                            "source_document_ids": source_doc_ids,
                            "byte_size": artifact.byte_size,
                            "content_hash": artifact.content_hash,
                        }
                    )

                if not included_records:
                    # Empty archive rejection
                    archive.status = "failed"
                    archive.included_artifact_ids = []
                    archive.excluded_artifacts = excluded_records
                    archive.included_count = 0
                    archive.failed_count = len(excluded_records)
                    archive.error_message = "No eligible approved PDFs available to package into ZIP archive."
                    if job is not None:
                        job.status = JobStatus.FAILED.value
                        job.current_stage = JobStage.FINALIZING.value
                        job.outcome = JobOutcome.FAILED_PERMANENT.value
                        job.error_code = "NO_ELIGIBLE_ARTIFACTS"
                        job.error_message = archive.error_message
                        job.completed_at = now
                        self.db.add(
                            ProcessingHistory(
                                job_id=job.id,
                                stage=JobStage.FINALIZING.value,
                                status=JobStatus.FAILED.value,
                                outcome=JobOutcome.FAILED_PERMANENT.value,
                                message=archive.error_message,
                                details_json={"excluded": excluded_records},
                            )
                        )
                    self.db.commit()
                    self.db.refresh(archive)
                    return archive

                manifest = {
                    "archive_id": str(archive.id),
                    "product_code": product.code,
                    "product_name": product.name,
                    "release_code": release.code,
                    "generated_at": now.isoformat(),
                    "included_count": len(included_records),
                    "failed_count": len(excluded_records),
                    "artifacts": included_records,
                    "excluded_artifacts": excluded_records,
                }
                zf.writestr("manifest.json", json.dumps(manifest, indent=2))

            zip_bytes = tmp_path.read_bytes()
            sha256 = hashlib.sha256(zip_bytes).hexdigest()
            safe_zip_name = sanitize_filename(
                archive.file_name or f"SAP_{product.code}_{release.code}_bundle.zip",
                default="sap_archive.zip",
            )
            if not safe_zip_name.lower().endswith(".zip"):
                safe_zip_name = f"{safe_zip_name}.zip"

            storage_key = (
                f"sap/generated-archives/{sanitize_filename(product.code)}/"
                f"{sanitize_filename(release.code)}/{archive.id}/{safe_zip_name}"
            )
            self.storage.save(storage_key, zip_bytes, content_type="application/zip")

            archive.file_name = safe_zip_name
            archive.storage_key = storage_key
            archive.included_artifact_ids = [r["artifact_id"] for r in included_records]
            archive.excluded_artifacts = excluded_records
            archive.included_count = len(included_records)
            archive.failed_count = len(excluded_records)
            archive.byte_size = len(zip_bytes)
            archive.content_hash = sha256
            archive.status = "partial_success" if excluded_records else "completed"
            archive.error_message = (
                f"Packaged {len(included_records)} PDF(s); {len(excluded_records)} excluded/missing."
                if excluded_records
                else None
            )

            if job is not None:
                job.status = JobStatus.COMPLETED.value
                job.current_stage = JobStage.FINALIZING.value
                job.outcome = (
                    JobOutcome.PARTIAL_SUCCESS.value if excluded_records else JobOutcome.SUCCEEDED.value
                )
                job.error_message = archive.error_message
                job.completed_at = now
                self.db.add(
                    ProcessingHistory(
                        job_id=job.id,
                        stage=JobStage.FINALIZING.value,
                        status=job.status,
                        outcome=job.outcome,
                        message=f"ZIP archive created: {storage_key} ({len(included_records)} PDFs)",
                        details_json={"archive_id": str(archive.id), "excluded": excluded_records},
                    )
                )

            self.db.commit()
            self.db.refresh(archive)
            return archive
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

