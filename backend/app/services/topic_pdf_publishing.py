"""Sprint 4 topic-based PDF eligibility evaluation and publishing service."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
from html import escape
import logging
import uuid

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import AppError
from app.models.artifact import ArtifactDocumentVersion, GeneratedArtifact, PdfTemplate
from app.models.enums import (
    AcquisitionMethod,
    ArtifactType,
    ExtractionStatus,
    JobOutcome,
    JobStage,
    JobStatus,
)
from app.models.extraction import ExtractedContent
from app.models.ingestion import Document, DocumentTopic, DocumentVersion
from app.models.processing import ProcessingHistory, ProcessingJob
from app.models.review import ReviewRecord
from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic
from app.services.pdf_blocks import (
    HeadingBlock,
    LinkReference,
    ParagraphBlock,
    ParsedDocumentBody,
    parse_extracted_content_to_blocks,
    parse_html_to_blocks,
)
from app.services.pdf_generator import (
    PdfDocumentMetadata,
    PdfGeneratorService,
    TemplateStyleConfig,
)
from app.services.pdf_templates import ensure_default_templates
from app.services.security import sanitize_filename
from app.storage.base import StorageBackend

logger = logging.getLogger(__name__)


class TopicPublishingError(AppError):
    """Raised when Sprint 4 topic PDF publishing validation or rendering fails."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message, code="TOPIC_PUBLISHING_ERROR")
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class EligibleDocumentItem:
    document: Document
    version: DocumentVersion
    extracted: ExtractedContent | None
    topic: SapTopic


@dataclass(frozen=True, slots=True)
class ExcludedDocumentItem:
    document_id: uuid.UUID
    title: str
    reason: str


@dataclass(slots=True)
class TopicEligibilityResult:
    topic: SapTopic
    eligible: list[EligibleDocumentItem] = field(default_factory=list)
    excluded: list[ExcludedDocumentItem] = field(default_factory=list)


def evaluate_topic_eligibility(
    db: Session,
    *,
    storage: StorageBackend,
    product_id: uuid.UUID,
    release_id: uuid.UUID,
    topic_id: uuid.UUID,
) -> TopicEligibilityResult:
    """Evaluate which documents are strictly eligible (human-approved, extracted, stored) for a topic."""
    topic = db.get(SapTopic, topic_id)
    if topic is None:
        raise TopicPublishingError(f"Topic {topic_id} not found.", status_code=404)

    links = db.scalars(
        select(DocumentTopic)
        .options(selectinload(DocumentTopic.document))
        .where(DocumentTopic.topic_id == topic_id)
    ).all()

    by_doc: dict[uuid.UUID, list[DocumentTopic]] = {}
    for lnk in links:
        by_doc.setdefault(lnk.document_id, []).append(lnk)

    result = TopicEligibilityResult(topic=topic)

    for doc_id, doc_links in by_doc.items():
        doc = doc_links[0].document
        if doc is None:
            continue

        # 1. Product & release check
        if doc.product_id is not None and doc.product_id != product_id:
            result.excluded.append(
                ExcludedDocumentItem(doc_id, doc.title, "Document belongs to a different SAP product.")
            )
            continue
        if doc.release_id is not None and doc.release_id != release_id:
            result.excluded.append(
                ExcludedDocumentItem(doc_id, doc.title, "Document belongs to a different SAP release.")
            )
            continue

        # 2. Explicit human approval check (never treat user_selected or auto_detected as approved)
        approved_link = next(
            (
                l
                for l in doc_links
                if l.mapping_source == "human_approved"
                and l.is_verified is True
                and l.review_status == "approved"
            ),
            None,
        )
        if approved_link is None:
            sources = sorted({l.mapping_source for l in doc_links})
            if "auto_detected" in sources:
                reason = "Pending manual review approval (only auto_detected mapping exists)."
            else:
                reason = "Pending manual review approval (user_selected mappings require approval)."
            result.excluded.append(ExcludedDocumentItem(doc_id, doc.title, reason))
            continue

        # 2b. Current ReviewRecord must be explicitly approved (exclude pending/rejected/changes_requested)
        if doc.current_version_id is not None:
            cur_review = db.scalar(
                select(ReviewRecord).where(
                    ReviewRecord.document_version_id == doc.current_version_id,
                    ReviewRecord.is_current.is_(True),
                )
            )
            if cur_review is not None and cur_review.review_status != "approved":
                result.excluded.append(
                    ExcludedDocumentItem(
                        doc_id,
                        doc.title,
                        f"Document review status is '{cur_review.review_status}'; explicit approval required.",
                    )
                )
                continue
        # 3. Extraction status check
        if doc.extraction_status not in (
            ExtractionStatus.COMPLETED.value,
            ExtractionStatus.PARTIAL.value,
        ):
            result.excluded.append(
                ExcludedDocumentItem(
                    doc_id,
                    doc.title,
                    f"Extraction status is '{doc.extraction_status}'; successful extraction required.",
                )
            )
            continue

        # 4. Version & stored content availability check
        if doc.current_version_id is None:
            result.excluded.append(
                ExcludedDocumentItem(doc_id, doc.title, "Document has no current version.")
            )
            continue

        ver = db.get(DocumentVersion, doc.current_version_id)
        if ver is None:
            result.excluded.append(
                ExcludedDocumentItem(doc_id, doc.title, "Document version record not found.")
            )
            continue

        if not ver.raw_storage_key or not storage.exists(ver.raw_storage_key):
            result.excluded.append(
                ExcludedDocumentItem(doc_id, doc.title, "Source file missing in storage.")
            )
            continue

        extracted = db.scalar(
            select(ExtractedContent)
            .options(selectinload(ExtractedContent.sections), selectinload(ExtractedContent.images))
            .where(ExtractedContent.document_version_id == ver.id)
        )
        if extracted is None and doc.document_type != "html":
            result.excluded.append(
                ExcludedDocumentItem(doc_id, doc.title, "Extracted content not available.")
            )
            continue

        result.eligible.append(
            EligibleDocumentItem(document=doc, version=ver, extracted=extracted, topic=topic)
        )

    return result


class TopicPdfPublishingService:
    """Builds and stores individual subtopic PDFs, module master PDFs, and bulk topic PDFs."""

    def __init__(self, db: Session, storage: StorageBackend) -> None:
        self.db = db
        self.storage = storage
        self.generator = PdfGeneratorService(storage=storage)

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

        if tpl is None or not tpl.is_active:
            raise TopicPublishingError("Requested PDF template not found or inactive.", status_code=404)
        return tpl

    def _append_document_blocks(
        self,
        body: ParsedDocumentBody,
        item: EligibleDocumentItem,
        *,
        heading_level: int = 2,
    ) -> None:
        doc = item.document
        ver = item.version
        is_upload = doc.acquisition_method == AcquisitionMethod.USER_UPLOAD.value
        provenance_label = (
            "User-Uploaded File (not verified as an official SAP source)"
            if is_upload
            else f"Source URL: {ver.source_url or doc.canonical_url or 'N/A'}"
        )

        body.blocks.append(HeadingBlock(level=heading_level, text=doc.title))
        body.blocks.append(
            ParagraphBlock(
                rich_text=(
                    f"<b>Document ID:</b> {escape(str(doc.id))} | "
                    f"<b>Version:</b> v{ver.version_number} | "
                    f"<b>Acquisition:</b> {escape(doc.acquisition_method or 'unknown')}<br/>"
                    f"<b>Provenance:</b> {escape(provenance_label)}"
                )
            )
        )

        doc_body: ParsedDocumentBody | None = None
        if doc.document_type == "html" and ver.raw_storage_key:
            try:
                raw_html = self.storage.read(ver.raw_storage_key)
                doc_body = parse_html_to_blocks(
                    raw_html,
                    base_url=ver.source_url or doc.canonical_url,
                )
            except Exception as exc:
                logger.warning("HTML parse fallback for %s: %s", doc.id, exc)

        if (doc_body is None or not doc_body.blocks) and item.extracted is not None:
            doc_body = parse_extracted_content_to_blocks(item.extracted)

        if doc_body is not None:
            for blk in doc_body.blocks:
                if isinstance(blk, HeadingBlock):
                    body.blocks.append(
                        HeadingBlock(
                            level=min(blk.level + heading_level, 6),
                            text=blk.text,
                            anchor=blk.anchor,
                        )
                    )
                else:
                    body.blocks.append(blk)
            body.references.extend(doc_body.references)

        ref_target = ver.source_url or doc.canonical_url or f"upload://{ver.raw_storage_key.split('/')[-1]}"
        ref_prefix = "[User Upload]" if is_upload else "[Source]"
        body.references.append(
            LinkReference(label=f"{ref_prefix} {doc.title} (v{ver.version_number})", url=ref_target)
        )

    def _render_and_persist_artifact(
        self,
        *,
        product: SapProduct,
        release: SapRelease,
        topic: SapTopic,
        module_label: str,
        title: str,
        file_name: str,
        artifact_type: str,
        items: list[EligibleDocumentItem],
        body: ParsedDocumentBody,
        tpl: PdfTemplate,
        job: ProcessingJob | None,
    ) -> GeneratedArtifact:
        now = datetime.now(UTC)
        artifact_id = uuid.uuid4()

        max_gen = self.db.scalar(
            select(func.coalesce(func.max(GeneratedArtifact.generation_number), 0)).where(
                GeneratedArtifact.topic_id == topic.id,
                GeneratedArtifact.release_id == release.id,
                GeneratedArtifact.artifact_type == artifact_type,
            )
        )
        next_gen = int(max_gen or 0) + 1

        meta = PdfDocumentMetadata(
            pdf_document_id=str(artifact_id),
            original_document_id=str(items[0].document.id),
            original_document_version=items[0].version.version_number,
            sap_product_category=product.code,
            title=title,
            template_name=tpl.name,
            template_version=tpl.version,
            pdf_version=next_gen,
            source_url=f"{product.name} {release.code} — {topic.code} ({len(items)} source doc(s))",
            generated_at=now,
            module_or_component=module_label,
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
            header_text=f"{product.name} {release.code} — {topic.code}",
            footer_text=tpl.footer_text or "Universal SAP Documentation Archive",
            show_cover=bool(cfg.get("show_cover", True)),
            show_toc=bool(cfg.get("show_toc", True)),
            section_numbering=bool(cfg.get("section_numbering", True)),
        )

        pdf_bytes = self.generator.generate(body=body, meta=meta, tpl=style_cfg)
        content_hash = hashlib.sha256(pdf_bytes).hexdigest()

        safe_file = sanitize_filename(file_name, default="topic.pdf")
        if not safe_file.lower().endswith(".pdf"):
            safe_file = f"{safe_file}.pdf"

        storage_key = (
            f"sap/generated-pdfs/{sanitize_filename(product.code)}/"
            f"{sanitize_filename(release.code)}/{sanitize_filename(topic.code)}/"
            f"v{next_gen}/{safe_file}"
        )
        self.storage.save(storage_key, pdf_bytes, content_type="application/pdf")

        # Demote prior latest for same (topic_id, release_id, artifact_type)
        self.db.execute(
            update(GeneratedArtifact)
            .where(
                GeneratedArtifact.topic_id == topic.id,
                GeneratedArtifact.release_id == release.id,
                GeneratedArtifact.artifact_type == artifact_type,
                GeneratedArtifact.is_latest.is_(True),
            )
            .values(is_latest=False)
        )

        artifact = GeneratedArtifact(
            id=artifact_id,
            artifact_type=artifact_type,
            document_version_id=None,  # Aggregate/topic artifact linked via ArtifactDocumentVersion
            job_id=job.id if job is not None else None,
            template_id=tpl.id,
            template_version=tpl.version,
            product_id=product.id,
            release_id=release.id,
            topic_id=topic.id,
            sap_product_category=product.code,
            title=title,
            storage_key=storage_key,
            file_name=safe_file,
            mime_type="application/pdf",
            byte_size=len(pdf_bytes),
            content_hash=content_hash,
            generation_number=next_gen,
            is_latest=True,
            include_unreviewed=False,
            metadata_json={
                "product_code": product.code,
                "release_code": release.code,
                "topic_code": topic.code,
                "source_document_count": len(items),
                "source_document_ids": [str(i.document.id) for i in items],
            },
            created_at=now,
        )
        self.db.add(artifact)
        self.db.flush()

        for order, item in enumerate(items, start=1):
            self.db.add(
                ArtifactDocumentVersion(
                    id=uuid.uuid4(),
                    artifact_id=artifact.id,
                    document_version_id=item.version.id,
                    inclusion_order=order,
                    was_approved_at_generation=True,
                )
            )
        return artifact

    def generate_subtopic_pdf(
        self,
        *,
        product: SapProduct,
        release: SapRelease,
        subtopic: SapTopic,
        tpl: PdfTemplate,
        job: ProcessingJob | None = None,
    ) -> dict[str, object]:
        """Generate an individual subtopic PDF if eligible approved documents exist."""
        elig = evaluate_topic_eligibility(
            self.db,
            storage=self.storage,
            product_id=product.id,
            release_id=release.id,
            topic_id=subtopic.id,
        )
        if not elig.eligible:
            return {
                "topic_id": str(subtopic.id),
                "topic_code": subtopic.code,
                "topic_name": subtopic.name,
                "status": "no_approved_documents",
                "message": f"No approved documents available for {subtopic.code} ({subtopic.name}).",
                "artifact_id": None,
                "excluded_count": len(elig.excluded),
            }

        body = ParsedDocumentBody()
        body.blocks.append(
            HeadingBlock(level=1, text=f"{subtopic.code} — {subtopic.name}")
        )
        body.blocks.append(
            ParagraphBlock(
                rich_text=(
                    f"<b>Collection:</b> {escape(product.name)} {escape(release.code)} | "
                    f"<b>Included Approved Documents:</b> {len(elig.eligible)}"
                )
            )
        )
        for item in elig.eligible:
            self._append_document_blocks(body, item, heading_level=2)

        file_name = f"SAP_{product.code.upper()}_{release.code}_{subtopic.code}_{sanitize_filename(subtopic.name)}.pdf"
        title = f"{product.name} {release.code} — {subtopic.code} {subtopic.name}"

        artifact = self._render_and_persist_artifact(
            product=product,
            release=release,
            topic=subtopic,
            module_label=f"{subtopic.code} — {subtopic.name}",
            title=title,
            file_name=file_name,
            artifact_type=ArtifactType.TOPIC_SUBTOPIC_PDF.value,
            items=elig.eligible,
            body=body,
            tpl=tpl,
            job=job,
        )
        return {
            "topic_id": str(subtopic.id),
            "topic_code": subtopic.code,
            "topic_name": subtopic.name,
            "status": "completed",
            "artifact_id": str(artifact.id),
            "file_name": artifact.file_name,
            "byte_size": artifact.byte_size,
            "document_count": len(elig.eligible),
        }

    def generate_module_master_pdf(
        self,
        *,
        product: SapProduct,
        release: SapRelease,
        module_topic: SapTopic,
        tpl: PdfTemplate,
        job: ProcessingJob | None = None,
    ) -> dict[str, object]:
        """Generate a module master PDF combining approved subtopic documents without duplication."""
        child_topics = list(
            self.db.scalars(
                select(SapTopic)
                .where(SapTopic.parent_topic_id == module_topic.id, SapTopic.is_active.is_(True))
                .order_by(SapTopic.sort_order, SapTopic.name)
            ).all()
        )

        seen_doc_ids: set[uuid.UUID] = set()
        grouped_sections: list[tuple[SapTopic, list[EligibleDocumentItem]]] = []
        all_items: list[EligibleDocumentItem] = []

        # Collect subtopics first, then direct parent module topic for any remaining docs
        for t_obj in child_topics + [module_topic]:
            elig = evaluate_topic_eligibility(
                self.db,
                storage=self.storage,
                product_id=product.id,
                release_id=release.id,
                topic_id=t_obj.id,
            )
            unique_for_section = [
                it for it in elig.eligible if it.document.id not in seen_doc_ids
            ]
            if unique_for_section:
                for it in unique_for_section:
                    seen_doc_ids.add(it.document.id)
                    all_items.append(it)
                grouped_sections.append((t_obj, unique_for_section))

        if not all_items:
            return {
                "topic_id": str(module_topic.id),
                "topic_code": module_topic.code,
                "topic_name": module_topic.name,
                "status": "no_approved_documents",
                "message": f"No approved documents available for module {module_topic.code}.",
                "artifact_id": None,
            }

        body = ParsedDocumentBody()
        for sec_topic, sec_items in grouped_sections:
            body.blocks.append(
                HeadingBlock(level=1, text=f"{sec_topic.code} — {sec_topic.name}")
            )
            for item in sec_items:
                self._append_document_blocks(body, item, heading_level=2)

        file_name = (
            f"SAP_{product.code.upper()}_{release.code}_{module_topic.code}_"
            f"{sanitize_filename(module_topic.name)}_Master.pdf"
        )
        title = f"{product.name} {release.code} — {module_topic.code} {module_topic.name} Master"

        artifact = self._render_and_persist_artifact(
            product=product,
            release=release,
            topic=module_topic,
            module_label=f"{module_topic.code} — {module_topic.name} (Master)",
            title=title,
            file_name=file_name,
            artifact_type=ArtifactType.TOPIC_MASTER_PDF.value,
            items=all_items,
            body=body,
            tpl=tpl,
            job=job,
        )
        return {
            "topic_id": str(module_topic.id),
            "topic_code": module_topic.code,
            "topic_name": module_topic.name,
            "status": "completed",
            "artifact_id": str(artifact.id),
            "file_name": artifact.file_name,
            "byte_size": artifact.byte_size,
            "document_count": len(all_items),
        }

    def execute_publishing_job(self, *, job: ProcessingJob) -> dict[str, object]:
        """Execute subtopic, master, or bulk topic PDF publishing job."""
        payload = dict(job.payload_json or {})
        product = self.db.get(SapProduct, uuid.UUID(str(payload["product_id"])))
        release = self.db.get(SapRelease, uuid.UUID(str(payload["release_id"])))
        module_topic = self.db.get(SapTopic, uuid.UUID(str(payload["topic_id"])))
        if product is None or release is None or module_topic is None:
            raise TopicPublishingError("Invalid product, release, or topic ID in job payload.", status_code=404)

        tpl = self._resolve_template(
            template_id=uuid.UUID(str(payload["template_id"])) if payload.get("template_id") else None,
            template_code=str(payload["template_code"]) if payload.get("template_code") else None,
        )

        output_mode = str(payload.get("output_mode", "subtopic"))
        subtopic_ids = [uuid.UUID(str(s)) for s in payload.get("subtopic_ids", [])]
        include_master = bool(payload.get("include_master", False))

        results: list[dict[str, object]] = []
        completed_count = 0
        empty_count = 0
        failed_count = 0

        if output_mode == "master":
            res = self.generate_module_master_pdf(
                product=product,
                release=release,
                module_topic=module_topic,
                tpl=tpl,
                job=job,
            )
            results.append(res)
        elif output_mode == "subtopic":
            target_id = subtopic_ids[0] if subtopic_ids else module_topic.id
            target_topic = self.db.get(SapTopic, target_id)
            if target_topic is None:
                raise TopicPublishingError(f"Subtopic {target_id} not found.", status_code=404)
            res = self.generate_subtopic_pdf(
                product=product,
                release=release,
                subtopic=target_topic,
                tpl=tpl,
                job=job,
            )
            results.append(res)
        else:
            # Bulk mode: each subtopic independently, plus optional master PDF
            for sid in subtopic_ids:
                sub = self.db.get(SapTopic, sid)
                if sub is None:
                    results.append(
                        {"topic_id": str(sid), "status": "failed", "message": "Subtopic not found.", "artifact_id": None}
                    )
                    continue
                try:
                    res = self.generate_subtopic_pdf(
                        product=product,
                        release=release,
                        subtopic=sub,
                        tpl=tpl,
                        job=job,
                    )
                    results.append(res)
                except Exception as exc:
                    logger.exception("Bulk PDF failed for subtopic %s: %s", sub.code, exc)
                    results.append(
                        {
                            "topic_id": str(sub.id),
                            "topic_code": sub.code,
                            "topic_name": sub.name,
                            "status": "failed",
                            "message": str(exc),
                            "artifact_id": None,
                        }
                    )
            if include_master:
                try:
                    results.append(
                        self.generate_module_master_pdf(
                            product=product,
                            release=release,
                            module_topic=module_topic,
                            tpl=tpl,
                            job=job,
                        )
                    )
                except Exception as exc:
                    results.append(
                        {
                            "topic_id": str(module_topic.id),
                            "topic_code": module_topic.code,
                            "status": "failed",
                            "message": str(exc),
                            "artifact_id": None,
                        }
                    )

        for r in results:
            if r["status"] == "completed":
                completed_count += 1
            elif r["status"] == "no_approved_documents":
                empty_count += 1
            else:
                failed_count += 1

        now = datetime.now(UTC)
        payload["results"] = results
        job.payload_json = payload
        job.completed_at = now
        job.current_stage = JobStage.FINALIZING.value

        if completed_count == 0:
            job.status = JobStatus.FAILED.value
            job.outcome = JobOutcome.FAILED_PERMANENT.value
            job.error_code = "NO_APPROVED_DOCUMENTS" if empty_count > 0 and failed_count == 0 else "PUBLISHING_FAILED"
            job.error_message = "; ".join(
                str(r.get("message", "")) for r in results if r.get("message")
            ) or "No PDFs were generated."
        elif empty_count > 0 or failed_count > 0:
            job.status = JobStatus.COMPLETED.value
            job.outcome = JobOutcome.PARTIAL_SUCCESS.value
            job.error_message = (
                f"Generated {completed_count} PDF(s); {empty_count} empty, {failed_count} failed."
            )
        else:
            job.status = JobStatus.COMPLETED.value
            job.outcome = JobOutcome.SUCCEEDED.value

        self.db.add(
            ProcessingHistory(
                job_id=job.id,
                stage=JobStage.FINALIZING.value,
                status=job.status,
                outcome=job.outcome,
                message=f"Publishing finished: completed={completed_count}, empty={empty_count}, failed={failed_count}",
                details_json={"results": results},
            )
        )
        self.db.commit()

        return {
            "status": job.status,
            "outcome": job.outcome,
            "completed": completed_count,
            "empty": empty_count,
            "failed": failed_count,
            "results": results,
        }

