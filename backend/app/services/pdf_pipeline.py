"""PDF publishing pipeline: content loading, generation, versioning, and storage persistence."""

from datetime import UTC, datetime
import hashlib
import logging
import uuid

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import AppError
from app.models.artifact import ArtifactDocumentVersion, GeneratedArtifact, PdfTemplate
from app.models.enums import ArtifactType, JobOutcome, JobStage, JobStatus
from app.models.extraction import ExtractedContent
from app.models.ingestion import Document, DocumentVersion
from app.models.processing import ProcessingHistory, ProcessingJob
from app.services.pdf_blocks import (
    ParsedDocumentBody,
    parse_extracted_content_to_blocks,
    parse_html_to_blocks,
)
from app.services.pdf_generator import (
    GENERATOR_VERSION,
    PdfDocumentMetadata,
    PdfGeneratorService,
    TemplateStyleConfig,
)
from app.services.pdf_templates import ensure_default_templates
from app.services.security import sanitize_filename
from app.storage.base import StorageBackend

logger = logging.getLogger(__name__)


class PdfGenerationError(AppError):
    """Raised when PDF generation prerequisites or rendering fail."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="PDF_GENERATION_ERROR")


def build_pdf_storage_key(
    *,
    product_category: str,
    document_id: str,
    generation_number: int,
    title: str,
) -> str:
    """Build storage key: sap/generated-pdfs/<product>/<doc_id>/v<N>/<safe_title>_v<N>.pdf."""
    cat = sanitize_filename(product_category.lower(), default="other")
    safe_title = sanitize_filename(title, default="sap_document")[:80]
    filename = f"{safe_title}_v{generation_number}.pdf"
    return f"sap/generated-pdfs/{cat}/{document_id}/v{generation_number}/{filename}"


class PdfPublishingService:
    """Coordinates PDF rendering, versioning, storage persistence, and provenance tracking."""

    def __init__(self, db: Session, storage: StorageBackend) -> None:
        self.db = db
        self.storage = storage
        self.generator = PdfGeneratorService(storage=storage)

    def _record_history(
        self,
        job: ProcessingJob | None,
        *,
        stage: str,
        status: str,
        message: str,
        outcome: str | None = None,
        document_version_id: uuid.UUID | None = None,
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
                details_json={},
            )
        )

    def _resolve_template(
        self,
        *,
        template_id: uuid.UUID | None,
        template_code: str | None,
    ) -> PdfTemplate:
        ensure_default_templates(self.db)
        tpl: PdfTemplate | None = None
        if template_id is not None:
            tpl = self.db.get(PdfTemplate, template_id)
        elif template_code:
            tpl = self.db.scalar(select(PdfTemplate).where(PdfTemplate.code == template_code))
        else:
            tpl = self.db.scalar(select(PdfTemplate).where(PdfTemplate.code == "sap_reference"))

        if tpl is None:
            raise PdfGenerationError("Requested PDF template was not found.")
        if not tpl.is_active:
            raise PdfGenerationError(f"PDF template '{tpl.code}' is disabled.")
        return tpl

    def _load_document_body(
        self,
        document: Document,
        doc_version: DocumentVersion,
        extracted: ExtractedContent | None,
    ) -> ParsedDocumentBody:
        image_map: dict[str, str] = {}
        if extracted is not None:
            for img in extracted.images:
                if img.original_url:
                    image_map[img.original_url] = img.storage_key

        if document.document_type == "html" and doc_version.raw_storage_key:
            try:
                raw_html = self.storage.read(doc_version.raw_storage_key)
                parsed = parse_html_to_blocks(
                    raw_html,
                    base_url=doc_version.source_url or document.canonical_url,
                    image_map=image_map,
                )
                if parsed.blocks:
                    return parsed
            except Exception as exc:
                logger.warning("Raw HTML parse fallback for %s: %s", doc_version.id, exc)

        if extracted is not None:
            return parse_extracted_content_to_blocks(extracted)

        raise PdfGenerationError(
            f"No extracted content or raw HTML available for document version {doc_version.id}."
        )

    def generate_pdf(
        self,
        *,
        document_id: uuid.UUID,
        version_id: uuid.UUID | None = None,
        template_id: uuid.UUID | None = None,
        template_code: str | None = None,
        module_or_component: str | None = None,
        job: ProcessingJob | None = None,
    ) -> GeneratedArtifact:
        """Render, version, store, and persist a generated PDF for a document version."""
        document = self.db.get(Document, document_id)
        if document is None:
            raise PdfGenerationError(f"Document {document_id} not found.")

        target_ver_id = version_id or document.current_version_id
        if target_ver_id is None:
            raise PdfGenerationError(f"Document {document_id} has no preserved version.")

        doc_version = self.db.scalar(
            select(DocumentVersion).where(
                DocumentVersion.id == target_ver_id,
                DocumentVersion.document_id == document.id,
            )
        )
        if doc_version is None:
            raise PdfGenerationError(f"DocumentVersion {target_ver_id} not found.")

        tpl = self._resolve_template(template_id=template_id, template_code=template_code)

        extracted = self.db.scalar(
            select(ExtractedContent)
            .options(
                selectinload(ExtractedContent.sections),
                selectinload(ExtractedContent.images),
            )
            .where(ExtractedContent.document_version_id == doc_version.id)
        )

        self._record_history(
            job,
            stage=JobStage.GENERATING_PDF.value,
            status=JobStatus.RUNNING.value,
            document_version_id=doc_version.id,
            message=f"Rendering PDF using template '{tpl.name}' (v{tpl.version})",
        )
        self.db.flush()

        body = self._load_document_body(document, doc_version, extracted)

        max_gen = self.db.scalar(
            select(func.coalesce(func.max(GeneratedArtifact.generation_number), 0)).where(
                GeneratedArtifact.document_version_id == doc_version.id,
                GeneratedArtifact.artifact_type == ArtifactType.SINGLE_PDF.value,
            )
        )
        next_gen = int(max_gen or 0) + 1

        artifact_id = uuid.uuid4()
        product_cat = document.sap_product_category or "other"
        now = datetime.now(UTC)

        meta = PdfDocumentMetadata(
            pdf_document_id=str(artifact_id),
            original_document_id=str(document.id),
            original_document_version=doc_version.version_number,
            sap_product_category=product_cat,
            title=document.title,
            template_name=tpl.name,
            template_version=tpl.version,
            pdf_version=next_gen,
            source_url=doc_version.source_url or document.canonical_url,
            generated_at=now,
            module_or_component=module_or_component,
        )
        cfg = tpl.config_json or {}
        style_cfg = TemplateStyleConfig(
            name=tpl.name,
            version=tpl.version,
            accent_color=tpl.accent_color,
            margin_top_mm=tpl.margin_top_mm,
            margin_bottom_mm=tpl.margin_bottom_mm,
            margin_left_mm=tpl.margin_left_mm,
            margin_right_mm=tpl.margin_right_mm,
            header_text=tpl.header_text or tpl.name,
            footer_text=tpl.footer_text or "Universal SAP Documentation Archive",
            show_cover=bool(cfg.get("show_cover", True)),
            show_toc=bool(cfg.get("show_toc", True)),
            section_numbering=bool(cfg.get("section_numbering", True)),
        )

        pdf_bytes = self.generator.generate(body=body, meta=meta, tpl=style_cfg)
        content_hash = hashlib.sha256(pdf_bytes).hexdigest()

        storage_key = build_pdf_storage_key(
            product_category=product_cat,
            document_id=str(document.id),
            generation_number=next_gen,
            title=document.title,
        )
        file_name = storage_key.split("/")[-1]
        self.storage.save(storage_key, pdf_bytes, content_type="application/pdf")

        # Transactional latest selection: demote prior latest PDF for this version
        self.db.execute(
            update(GeneratedArtifact)
            .where(
                GeneratedArtifact.document_version_id == doc_version.id,
                GeneratedArtifact.artifact_type == ArtifactType.SINGLE_PDF.value,
                GeneratedArtifact.is_latest.is_(True),
            )
            .values(is_latest=False)
        )

        artifact = GeneratedArtifact(
            id=artifact_id,
            artifact_type=ArtifactType.SINGLE_PDF.value,
            document_version_id=doc_version.id,
            job_id=job.id if job is not None else None,
            template_id=tpl.id,
            template_version=tpl.version,
            sap_product_category=product_cat,
            title=document.title,
            storage_key=storage_key,
            file_name=file_name,
            mime_type="application/pdf",
            byte_size=len(pdf_bytes),
            content_hash=content_hash,
            generation_number=next_gen,
            is_latest=True,
            include_unreviewed=True,
            metadata_json={
                "generator_version": GENERATOR_VERSION,
                "template_code": tpl.code,
                "template_name": tpl.name,
                "template_version": tpl.version,
                "original_document_id": str(document.id),
                "original_document_version": doc_version.version_number,
                "source_url": meta.source_url,
            },
            created_at=now,
        )
        self.db.add(artifact)
        self.db.flush()

        self.db.add(
            ArtifactDocumentVersion(
                id=uuid.uuid4(),
                artifact_id=artifact.id,
                document_version_id=doc_version.id,
                inclusion_order=1,
                was_approved_at_generation=False,
            )
        )

        if job is not None:
            job.document_id = document.id
            job.document_version_id = doc_version.id
            job.completed_at = now

        self._record_history(
            job,
            stage=JobStage.FINALIZING.value,
            status=JobStatus.COMPLETED.value,
            outcome=JobOutcome.SUCCEEDED.value,
            document_version_id=doc_version.id,
            message=f"Generated PDF v{next_gen} ({len(pdf_bytes)} bytes) at {storage_key}",
        )
        self.db.commit()
        self.db.refresh(artifact)
        return artifact

