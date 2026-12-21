"""Sprint 3 classification pipeline: content analysis, version validation, review, and history."""

from datetime import UTC, datetime
import logging
import uuid

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import AppError
from app.models.classification import DocumentClassification
from app.models.enums import ClassificationSource, JobOutcome, JobStage, JobStatus, ReviewStatus
from app.models.extraction import ExtractedContent
from app.models.ingestion import Document, DocumentTopic, DocumentVersion
from app.models.processing import ProcessingHistory, ProcessingJob
from app.models.review import ReviewRecord
from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic
from app.services.sap_classifier import DocumentAnalysisResult, SapContentAnalyzer

logger = logging.getLogger(__name__)


class ClassificationError(AppError):
    """Raised when document analysis or review fails."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message, code="CLASSIFICATION_ERROR")
        self.status_code = status_code


class ClassificationPipelineService:
    """Runs rule-based analysis, version/duplicate validation, and human review workflows."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.analyzer = SapContentAnalyzer()

    def _validate_versions_and_duplicates(
        self,
        document: Document,
        doc_version: DocumentVersion,
        analysis: DocumentAnalysisResult,
    ) -> tuple[str, str | None]:
        """Check exact duplicates, release mismatches, and revision conflicts."""
        # 1. Exact duplicate content_hash in another document
        dup_ver = self.db.scalar(
            select(DocumentVersion).where(
                DocumentVersion.content_hash == doc_version.content_hash,
                DocumentVersion.document_id != document.id,
            )
        )
        if dup_ver is not None:
            return (
                "duplicate_content",
                f"Exact SHA-256 content match with document {dup_ver.document_id} (v{dup_ver.version_number}).",
            )

        # 2. Release mismatch against assigned Document.release_id
        if document.release_id is not None and analysis.detected_release != "unknown":
            assigned_rel = self.db.get(SapRelease, document.release_id)
            if assigned_rel is not None and assigned_rel.code != analysis.detected_release:
                return (
                    "release_mismatch",
                    f"Assigned release '{assigned_rel.code}' conflicts with detected content release '{analysis.detected_release}'.",
                )

        # 3. Revision conflict with another document having the same title in the same source/product
        other_same_title = self.db.scalar(
            select(Document).where(
                Document.id != document.id,
                Document.title == document.title,
                Document.source_id == document.source_id,
            )
        )
        if other_same_title is not None:
            return (
                "revision_conflict",
                f"Another document ({other_same_title.id}) shares title '{document.title}' with different content.",
            )

        return "none", None

    def analyze_and_classify(
        self,
        *,
        document_id: uuid.UUID,
        version_id: uuid.UUID | None = None,
        job: ProcessingJob | None = None,
    ) -> DocumentClassification:
        """Analyze extracted content, validate versions, and persist proposed classifications."""
        document = self.db.get(Document, document_id)
        if document is None:
            raise ClassificationError(f"Document {document_id} not found.", status_code=404)

        target_ver_id = version_id or document.current_version_id
        if target_ver_id is None:
            raise ClassificationError(f"Document {document_id} has no version.", status_code=400)

        doc_version = self.db.scalar(
            select(DocumentVersion).where(
                DocumentVersion.id == target_ver_id,
                DocumentVersion.document_id == document.id,
            )
        )
        if doc_version is None:
            raise ClassificationError(f"DocumentVersion {target_ver_id} not found.", status_code=404)

        extracted = self.db.scalar(
            select(ExtractedContent)
            .options(selectinload(ExtractedContent.sections))
            .where(ExtractedContent.document_version_id == doc_version.id)
        )
        if extracted is None:
            raise ClassificationError(
                f"No extracted content available for document version {doc_version.id}.",
                status_code=400,
            )

        headings = [sec.heading for sec in extracted.sections] if extracted.sections else []
        analysis = self.analyzer.analyze(
            title=extracted.title or document.title,
            full_text=extracted.full_text,
            headings=headings,
            language=extracted.language or document.language,
        )

        # Version & duplicate validation
        conflict_status, conflict_details = self._validate_versions_and_duplicates(
            document, doc_version, analysis
        )
        document.version_conflict_status = conflict_status
        document.version_conflict_details = conflict_details
        document.analysis_status = "completed"

        # Resolve product / release / primary topic IDs from catalogue if detected
        detected_prod = (
            self.db.scalar(select(SapProduct).where(SapProduct.code == analysis.detected_product))
            if analysis.detected_product != "unknown"
            else None
        )
        detected_rel = (
            self.db.scalar(
                select(SapRelease).where(
                    SapRelease.code == analysis.detected_release,
                    SapRelease.product_id == (detected_prod.id if detected_prod else document.product_id),
                )
            )
            if analysis.detected_release != "unknown"
            else None
        )
        primary_topic_code = analysis.candidates[0].topic_code if analysis.candidates else None
        primary_topic = (
            self.db.scalar(select(SapTopic).where(SapTopic.code == primary_topic_code))
            if primary_topic_code
            else None
        )

        # Preserve classification history: demote previous active classification
        self.db.execute(
            update(DocumentClassification)
            .where(
                DocumentClassification.document_version_id == doc_version.id,
                DocumentClassification.is_active.is_(True),
            )
            .values(is_active=False)
        )

        classification = DocumentClassification(
            id=uuid.uuid4(),
            document_version_id=doc_version.id,
            sap_product_id=detected_prod.id if detected_prod else document.product_id,
            sap_topic_id=primary_topic.id if primary_topic else None,
            release_id=detected_rel.id if detected_rel else document.release_id,
            document_category=analysis.document_category,
            classification_method=analysis.classification_method,
            classification_source=ClassificationSource.AUTO.value,
            confidence_score=analysis.overall_confidence,
            is_active=True,
            notes=analysis.review_reason,
            classified_by=analysis.classification_method,
            evidence_json={
                "candidates": [
                    {
                        "topic_code": c.topic_code,
                        "parent_code": c.parent_code,
                        "topic_name": c.topic_name,
                        "confidence_score": c.confidence_score,
                        "matched_terms": c.matched_terms,
                        "matching_headings": c.matching_headings,
                        "excerpts": c.excerpts,
                        "explanation": c.explanation,
                    }
                    for c in analysis.candidates
                ]
            },
            analysis_json={
                "title": analysis.title,
                "headings": analysis.headings[:30],
                "keywords": analysis.keywords,
                "detected_product": analysis.detected_product,
                "detected_release": analysis.detected_release,
                "detected_module": analysis.detected_module,
                "document_category": analysis.document_category,
                "language": analysis.language,
                "detected_revision": analysis.detected_revision,
                "needs_manual_review": analysis.needs_manual_review,
                "review_reason": analysis.review_reason,
            },
        )
        self.db.add(classification)
        self.db.flush()

        # Replace ONLY auto_detected DocumentTopic rows; never touch user_selected or human_approved
        self.db.execute(
            delete(DocumentTopic).where(
                DocumentTopic.document_id == document.id,
                DocumentTopic.mapping_source == "auto_detected",
            )
        )
        topic_lookup = {
            t.code: t
            for t in self.db.scalars(select(SapTopic)).all()
        }
        for cand in analysis.candidates:
            t_obj = topic_lookup.get(cand.topic_code)
            if t_obj is None:
                continue
            self.db.add(
                DocumentTopic(
                    id=uuid.uuid4(),
                    document_id=document.id,
                    topic_id=t_obj.id,
                    mapping_source="auto_detected",
                    confidence_score=cand.confidence_score,
                    evidence_json={
                        "matched_terms": cand.matched_terms,
                        "matching_headings": cand.matching_headings,
                        "excerpts": cand.excerpts,
                        "explanation": cand.explanation,
                    },
                    review_status=ReviewStatus.PENDING.value,
                    is_verified=False,
                )
            )

        # Create/update current pending ReviewRecord
        self.db.execute(
            update(ReviewRecord)
            .where(
                ReviewRecord.document_version_id == doc_version.id,
                ReviewRecord.is_current.is_(True),
            )
            .values(is_current=False)
        )
        self.db.add(
            ReviewRecord(
                id=uuid.uuid4(),
                document_version_id=doc_version.id,
                classification_id=classification.id,
                review_status=ReviewStatus.PENDING.value,
                reviewer_name="pending_human_review",
                comments=analysis.review_reason,
                is_current=True,
            )
        )

        if job is not None:
            job.document_id = document.id
            job.document_version_id = doc_version.id
            job.status = JobStatus.COMPLETED.value
            job.current_stage = JobStage.FINALIZING.value
            job.outcome = JobOutcome.SUCCEEDED.value
            job.completed_at = datetime.now(UTC)
            self.db.add(
                ProcessingHistory(
                    job_id=job.id,
                    document_version_id=doc_version.id,
                    stage=JobStage.FINALIZING.value,
                    status=JobStatus.COMPLETED.value,
                    outcome=JobOutcome.SUCCEEDED.value,
                    message=(
                        f"Analyzed '{document.title}': module={analysis.detected_module}, "
                        f"candidates={len(analysis.candidates)}, conflict={conflict_status}"
                    ),
                )
            )

        self.db.commit()
        self.db.refresh(classification)
        return classification

    def submit_review(
        self,
        *,
        document_id: uuid.UUID,
        decision: str,
        reviewer_name: str,
        approved_topic_ids: list[uuid.UUID] | None = None,
        comments: str | None = None,
    ) -> ReviewRecord:
        """Record human approval, rejection, or topic correction without altering user_selected provenance."""
        if decision not in (
            ReviewStatus.APPROVED.value,
            ReviewStatus.REJECTED.value,
            ReviewStatus.CHANGES_REQUESTED.value,
        ):
            raise ClassificationError(f"Unsupported review decision: '{decision}'.", status_code=400)

        document = self.db.get(Document, document_id)
        if document is None or document.current_version_id is None:
            raise ClassificationError("Document or current version not found.", status_code=404)

        active_cls = self.db.scalar(
            select(DocumentClassification).where(
                DocumentClassification.document_version_id == document.current_version_id,
                DocumentClassification.is_active.is_(True),
            )
        )

        # Demote prior current review
        self.db.execute(
            update(ReviewRecord)
            .where(
                ReviewRecord.document_version_id == document.current_version_id,
                ReviewRecord.is_current.is_(True),
            )
            .values(is_current=False)
        )

        review = ReviewRecord(
            id=uuid.uuid4(),
            document_version_id=document.current_version_id,
            classification_id=active_cls.id if active_cls else None,
            review_status=decision,
            reviewer_name=reviewer_name,
            comments=comments,
            is_current=True,
            reviewed_at=datetime.now(UTC),
        )
        self.db.add(review)

        if decision in (ReviewStatus.REJECTED.value, ReviewStatus.CHANGES_REQUESTED.value):
            target_status = decision
            self.db.execute(
                update(DocumentTopic)
                .where(
                    DocumentTopic.document_id == document.id,
                    DocumentTopic.mapping_source == "auto_detected",
                )
                .values(review_status=target_status, is_verified=False)
            )
            self.db.execute(
                delete(DocumentTopic).where(
                    DocumentTopic.document_id == document.id,
                    DocumentTopic.mapping_source == "human_approved",
                )
            )
        else:
            # Explicit human approval (decision == "approved")
            target_topic_ids = list(dict.fromkeys(approved_topic_ids or []))
            if not target_topic_ids:
                target_topic_ids = list(
                    self.db.scalars(
                        select(DocumentTopic.topic_id).where(
                            DocumentTopic.document_id == document.id,
                            DocumentTopic.mapping_source == "auto_detected",
                        )
                    ).all()
                )
            if not target_topic_ids:
                raise ClassificationError(
                    "No topics available to approve; provide approved_topic_ids.",
                    status_code=400,
                )

            # Replace human_approved mappings cleanly
            self.db.execute(
                delete(DocumentTopic).where(
                    DocumentTopic.document_id == document.id,
                    DocumentTopic.mapping_source == "human_approved",
                )
            )
            for tid in target_topic_ids:
                if self.db.get(SapTopic, tid) is None:
                    raise ClassificationError(f"Topic {tid} not found.", status_code=404)
                self.db.add(
                    DocumentTopic(
                        id=uuid.uuid4(),
                        document_id=document.id,
                        topic_id=tid,
                        mapping_source="human_approved",
                        confidence_score=1.0,
                        evidence_json={"approved_by": reviewer_name, "comments": comments},
                        review_status=ReviewStatus.APPROVED.value,
                        is_verified=True,
                    )
                )

            # Update auto_detected review_status
            auto_rows = self.db.scalars(
                select(DocumentTopic).where(
                    DocumentTopic.document_id == document.id,
                    DocumentTopic.mapping_source == "auto_detected",
                )
            ).all()
            target_set = set(target_topic_ids)
            for row in auto_rows:
                if row.topic_id in target_set:
                    row.review_status = ReviewStatus.APPROVED.value
                    row.is_verified = True
                else:
                    row.review_status = ReviewStatus.REJECTED.value
                    row.is_verified = False

        self.db.commit()
        self.db.expire(document, ["topic_links"])
        self.db.refresh(review)
        return review

