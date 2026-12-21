"""Tests for all 19 SQLAlchemy models, constraints, indexes, and relationships."""

from sqlalchemy.orm import Session

from app.db.base import Base
from app.models import (
    ArtifactDocumentVersion,
    ArtifactType,
    ClassificationSapTable,
    ClassificationTransactionCode,
    Document,
    DocumentClassification,
    DocumentVersion,
    ExtractedContent,
    ExtractedImage,
    ExtractedSection,
    GeneratedArtifact,
    JobOutcome,
    JobStage,
    JobStatus,
    JobType,
    ProcessingHistory,
    ProcessingJob,
    ReviewRecord,
    ReviewStatus,
    SapModule,
    SapProduct,
    SapTable,
    SapTopic,
    SapTransactionCode,
    Source,
    SourceType,
)

EXPECTED_19_TABLES = {
    "sources",
    "documents",
    "document_versions",
    "processing_jobs",
    "processing_history",
    "extracted_contents",
    "extracted_sections",
    "extracted_images",
    "sap_products",
    "sap_modules",
    "sap_topics",
    "sap_transaction_codes",
    "sap_tables",
    "document_classifications",
    "classification_transaction_codes",
    "classification_sap_tables",
    "review_records",
    "generated_artifacts",
    "artifact_document_versions",
}


def test_all_19_tables_registered_in_metadata() -> None:
    """Verify Base.metadata contains all Phase 1-3 + Sprint 1 tables."""
    assert set(Base.metadata.tables.keys()) == (
        EXPECTED_19_TABLES
        | {
            "discovered_urls",
            "pdf_templates",
            "sap_releases",
            "source_releases",
            "source_topics",
            "document_topics",
            "published_archives",
        }
    )


def test_documents_composite_deferred_fk_present() -> None:
    """Verify documents.current_version_id uses deferred composite FK to document_versions."""
    documents_table = Base.metadata.tables["documents"]
    composite_fks = [
        fk
        for fk in documents_table.foreign_key_constraints
        if fk.name == "fk_documents_current_version_composite"
    ]
    assert len(composite_fks) == 1
    fk = composite_fks[0]
    assert [col.name for col in fk.columns] == ["id", "current_version_id"]
    assert [elem.target_fullname for elem in fk.elements] == [
        "document_versions.document_id",
        "document_versions.id",
    ]
    assert fk.deferrable is True
    assert fk.initially == "DEFERRED"


def test_end_to_end_19_table_relationships(db_session: Session) -> None:
    """Exercise ORM creation and relationships across all 19 core tables."""
    source = Source(
        name="SAP Help Portal",
        source_type=SourceType.URL.value,
        base_url="https://help.sap.com",
    )
    db_session.add(source)
    db_session.flush()

    doc = Document(
        source_id=source.id,
        canonical_url="https://help.sap.com/docs/s4hana/fi-gl",
        title="General Ledger Accounting",
        document_type="html",
    )
    db_session.add(doc)
    db_session.flush()

    version = DocumentVersion(
        document_id=doc.id,
        version_number=1,
        content_hash="a" * 64,
        raw_storage_key="raw/doc-1/v1.html",
        mime_type="text/html",
        byte_size=1024,
        source_url=doc.canonical_url,
    )
    db_session.add(version)
    db_session.flush()

    doc.current_version_id = version.id
    db_session.flush()

    job = ProcessingJob(
        document_id=doc.id,
        document_version_id=version.id,
        job_type=JobType.INGEST_URL.value,
        idempotency_key="ingest:doc-1:v1",
        status=JobStatus.COMPLETED.value,
        current_stage=JobStage.FINALIZING.value,
        outcome=JobOutcome.SUCCEEDED.value,
    )
    db_session.add(job)
    db_session.flush()

    history = ProcessingHistory(
        job_id=job.id,
        document_version_id=version.id,
        stage=JobStage.FINALIZING.value,
        status=JobStatus.COMPLETED.value,
        outcome=JobOutcome.SUCCEEDED.value,
        message="Ingestion completed",
    )
    db_session.add(history)

    extracted = ExtractedContent(
        document_version_id=version.id,
        extractor_name="bs4_sap_extractor",
        extractor_version="2.0.0",
        language="en",
        title="General Ledger Accounting",
        full_text="Postings in FI-GL using FB50 and BKPF.",
        word_count=7,
        char_count=38,
    )
    db_session.add(extracted)
    db_session.flush()

    section = ExtractedSection(
        extracted_content_id=extracted.id,
        section_order=1,
        heading_level=1,
        heading="Overview",
        content_text="Postings in FI-GL.",
    )
    image = ExtractedImage(
        extracted_content_id=extracted.id,
        image_order=1,
        storage_key="images/doc-1/v1/1.png",
        mime_type="image/png",
        byte_size=512,
        content_hash="b" * 64,
    )
    db_session.add_all([section, image])

    product = SapProduct(code="S4HANA", name="SAP S/4HANA")
    db_session.add(product)
    db_session.flush()

    module = SapModule(product_id=product.id, code="FI", name="Financial Accounting")
    topic = SapTopic(code="FI-GL", name="General Ledger")
    db_session.add_all([module, topic])
    db_session.flush()

    tcode = SapTransactionCode(tcode="FB50", description="Enter G/L Account Document", module_id=module.id)
    sap_table = SapTable(table_name="BKPF", description="Accounting Document Header", module_id=module.id)
    db_session.add_all([tcode, sap_table])
    db_session.flush()

    classification = DocumentClassification(
        document_version_id=version.id,
        sap_product_id=product.id,
        sap_module_id=module.id,
        sap_topic_id=topic.id,
        confidence_score=0.95,
    )
    db_session.add(classification)
    db_session.flush()

    db_session.add_all(
        [
            ClassificationTransactionCode(
                classification_id=classification.id,
                transaction_code_id=tcode.id,
                confidence_score=0.99,
            ),
            ClassificationSapTable(
                classification_id=classification.id,
                sap_table_id=sap_table.id,
                confidence_score=0.98,
            ),
        ]
    )

    review = ReviewRecord(
        document_version_id=version.id,
        classification_id=classification.id,
        review_status=ReviewStatus.APPROVED.value,
        reviewer_name="lead.architect",
        comments="Verified taxonomy and T-codes.",
    )
    db_session.add(review)
    db_session.flush()

    artifact = GeneratedArtifact(
        artifact_type=ArtifactType.AGGREGATE_PDF.value,
        document_version_id=None,
        job_id=job.id,
        title="FI-GL Bundle",
        storage_key="artifacts/bundle-1.pdf",
        file_name="fi-gl-bundle.pdf",
        byte_size=4096,
        content_hash="c" * 64,
    )
    db_session.add(artifact)
    db_session.flush()

    provenance = ArtifactDocumentVersion(
        artifact_id=artifact.id,
        document_version_id=version.id,
        inclusion_order=1,
        was_approved_at_generation=True,
        review_record_id=review.id,
    )
    db_session.add(provenance)
    db_session.commit()

    db_session.refresh(doc)
    assert doc.current_version_id == version.id
    assert len(doc.versions) == 1
    assert version.extracted_content is not None
    assert len(version.extracted_content.sections) == 1
    assert len(version.extracted_content.images) == 1
    assert len(classification.transaction_code_links) == 1
    assert len(classification.sap_table_links) == 1
    assert len(artifact.document_version_links) == 1

