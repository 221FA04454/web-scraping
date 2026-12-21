"""Sprint 3 automated tests: rule-based SAP classification, evidence, review, history, and conflicts."""

import io
from unittest.mock import MagicMock
import uuid

from fastapi.testclient import TestClient
from pypdf import PdfWriter
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.classification import DocumentClassification
from app.models.enums import AcquisitionMethod, DocumentStatus, ExtractionStatus, JobStatus, ReviewStatus, SourceType
from app.models.extraction import ExtractedContent, ExtractedSection
from app.models.ingestion import Document, DocumentTopic, DocumentVersion, Source
from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic
from app.services.classification_pipeline import ClassificationPipelineService
from app.services.sap_catalogue import ensure_sap_catalogue_seeded
from app.services.sap_classifier import HIGH_CONFIDENCE_THRESHOLD, SapContentAnalyzer
from app.services.topic_collection import (
    ingest_uploaded_document,
    validate_collection_selection,
)
from app.storage.local import LocalStorageBackend


def _make_pdf_bytes(title: str) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_metadata({"/Title": title})
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_sample_sap_fi_txt_classifies_fi_gl_only_and_separates_user_selected(
    db_session: Session,
    tmp_path,
) -> None:
    """User selects FI_GL + FI_AP + FI_AR during upload; content only supports FI_GL."""
    ensure_sap_catalogue_seeded(db_session)
    s4 = db_session.scalar(select(SapProduct).where(SapProduct.code == "s4hana"))
    rel = db_session.scalar(select(SapRelease).where(SapRelease.product_id == s4.id, SapRelease.code == "2023"))
    fi = db_session.scalar(select(SapTopic).where(SapTopic.code == "FI"))
    fi_gl = db_session.scalar(select(SapTopic).where(SapTopic.code == "FI_GL"))
    fi_ap = db_session.scalar(select(SapTopic).where(SapTopic.code == "FI_AP"))
    fi_ar = db_session.scalar(select(SapTopic).where(SapTopic.code == "FI_AR"))

    selection = validate_collection_selection(
        db_session,
        product_id=s4.id,
        release_id=rel.id,
        topic_id=fi.id,
        subtopic_ids=[fi_gl.id, fi_ap.id, fi_ar.id],
        source_id=None,
    )
    storage = LocalStorageBackend(root_path=tmp_path / "s3_fi")
    txt_bytes = (
        b"SAP S/4HANA 2023 General Ledger Configuration Guide\n"
        b"Document Version: 1.0\n"
        b"This guide covers G/L account master data, chart of accounts, ACDOCA journal entry posting, and FB50.\n"
    )
    doc, _ver, _job, _dup = ingest_uploaded_document(
        db_session,
        storage=storage,
        selection=selection,
        filename="sample-sap-fi.txt",
        content_type="text/plain",
        raw_bytes=txt_bytes,
    )

    pipeline = ClassificationPipelineService(db=db_session)
    cls_rec = pipeline.analyze_and_classify(document_id=doc.id)
    assert cls_rec.classification_method == "rule_based_v1"
    assert cls_rec.analysis_json["detected_release"] == "2023"
    assert cls_rec.analysis_json["detected_revision"] == "1.0"

    # Separate user_selected vs auto_detected vs human_approved
    user_codes = {
        tl.topic.code
        for tl in db_session.scalars(
            select(DocumentTopic).where(DocumentTopic.document_id == doc.id, DocumentTopic.mapping_source == "user_selected")
        ).all()
    }
    auto_codes = {
        tl.topic.code
        for tl in db_session.scalars(
            select(DocumentTopic).where(DocumentTopic.document_id == doc.id, DocumentTopic.mapping_source == "auto_detected")
        ).all()
    }
    approved_codes = {
        tl.topic.code
        for tl in db_session.scalars(
            select(DocumentTopic).where(DocumentTopic.document_id == doc.id, DocumentTopic.mapping_source == "human_approved")
        ).all()
    }

    assert user_codes == {"FI", "FI_GL", "FI_AP", "FI_AR"}
    assert "FI_GL" in auto_codes
    assert "FI_AP" not in auto_codes
    assert "FI_AR" not in auto_codes
    assert approved_codes == set()  # Never auto-approved!


def test_multi_topic_classification_and_low_confidence_manual_review() -> None:
    analyzer = SapContentAnalyzer()

    # Multi-topic requires independent evidence for each topic
    multi = analyzer.analyze(
        title="Cross-Module Integration",
        full_text=(
            "SAP S/4HANA 2023: Goods receipt in MIGO creates a material document and "
            "updates general ledger journal entry in ACDOCA and chart of accounts."
        ),
        headings=["Goods Receipt (MIGO)", "General Ledger Posting"],
    )
    multi_codes = {c.topic_code for c in multi.candidates}
    assert {"MM_GR", "FI_GL", "MM", "FI"}.issubset(multi_codes)

    # Low-confidence / non-matching document flagged for manual review
    low = analyzer.analyze(
        title="Generic Meeting Notes",
        full_text="We discussed project timelines and team schedules.",
        headings=[],
    )
    assert low.overall_confidence < HIGH_CONFIDENCE_THRESHOLD
    assert low.needs_manual_review is True
    assert low.candidates == []


def test_review_reclassification_history_and_version_conflicts(
    db_session: Session,
    tmp_path,
) -> None:
    ensure_sap_catalogue_seeded(db_session)
    s4 = db_session.scalar(select(SapProduct).where(SapProduct.code == "s4hana"))
    rel_2023 = db_session.scalar(select(SapRelease).where(SapRelease.product_id == s4.id, SapRelease.code == "2023"))
    fi = db_session.scalar(select(SapTopic).where(SapTopic.code == "FI"))
    fi_gl = db_session.scalar(select(SapTopic).where(SapTopic.code == "FI_GL"))

    src = Source(
        id=uuid.uuid4(),
        name="Test Upload Source",
        source_type=SourceType.UPLOAD.value,
        product_id=s4.id,
        sap_product_category="s4hana",
    )
    db_session.add(src)
    db_session.flush()

    def _create_doc(title: str, text: str, content_hash: str) -> Document:
        doc_id = uuid.uuid4()
        ver_id = uuid.uuid4()
        d = Document(
            id=doc_id,
            source_id=src.id,
            product_id=s4.id,
            release_id=rel_2023.id,
            topic_id=fi.id,
            title=title,
            document_type="text",
            sap_product_category="s4hana",
            current_version_id=ver_id,
            status=DocumentStatus.ACTIVE.value,
            extraction_status=ExtractionStatus.COMPLETED.value,
            processing_status=JobStatus.COMPLETED.value,
        )
        v = DocumentVersion(
            id=ver_id,
            document_id=doc_id,
            version_number=1,
            content_hash=content_hash,
            raw_storage_key=f"sap/s4hana/text/{doc_id}/v1/doc.txt",
            mime_type="text/plain",
            byte_size=len(text),
        )
        ext = ExtractedContent(
            id=uuid.uuid4(),
            document_version_id=ver_id,
            extractor_name="test",
            extractor_version="2.0",
            title=title,
            full_text=text,
            word_count=len(text.split()),
            char_count=len(text),
        )
        db_session.add_all([d, v, ext])
        db_session.flush()
        db_session.add(
            ExtractedSection(
                extracted_content_id=ext.id,
                section_order=1,
                heading_level=1,
                heading=title,
                content_text=text,
            )
        )
        db_session.commit()
        return d

    # 1. Release mismatch detection (assigned 2023, content says S/4HANA 2021)
    doc1 = _create_doc(
        "GL Guide",
        "SAP S/4HANA 2021 General Ledger chart of accounts ACDOCA FB50.",
        "1" * 64,
    )
    pipeline = ClassificationPipelineService(db=db_session)
    pipeline.analyze_and_classify(document_id=doc1.id)
    db_session.refresh(doc1)
    assert doc1.version_conflict_status == "release_mismatch"

    # 2. Reclassification preserves history
    pipeline.analyze_and_classify(document_id=doc1.id)
    history = db_session.scalars(
        select(DocumentClassification).where(DocumentClassification.document_version_id == doc1.current_version_id)
    ).all()
    assert len(history) == 2
    assert sum(1 for h in history if h.is_active) == 1

    # 3. Approve & Reject review workflows
    rev_app = pipeline.submit_review(
        document_id=doc1.id,
        decision=ReviewStatus.APPROVED.value,
        reviewer_name="alice",
        approved_topic_ids=[fi_gl.id],
    )
    assert rev_app.review_status == "approved"

    rev_rej = pipeline.submit_review(
        document_id=doc1.id,
        decision=ReviewStatus.REJECTED.value,
        reviewer_name="bob",
    )
    assert rev_rej.review_status == "rejected"

    # 4. Exact duplicate content across different document IDs -> duplicate_content
    doc_dup = _create_doc("GL Copy", "SAP S/4HANA 2023 General Ledger.", "1" * 64)
    pipeline.analyze_and_classify(document_id=doc_dup.id)
    db_session.refresh(doc_dup)
    assert doc_dup.version_conflict_status == "duplicate_content"

    # 5. Same title with different content hash -> revision_conflict
    doc_rev = _create_doc("GL Guide", "SAP S/4HANA 2023 General Ledger updated.", "2" * 64)
    pipeline.analyze_and_classify(document_id=doc_rev.id)
    db_session.refresh(doc_rev)
    assert doc_rev.version_conflict_status == "revision_conflict"


def test_classification_api_endpoints(
    db_session: Session,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.api.routes.classification as cls_routes
    from app.db.session import get_db
    from app.main import create_app

    ensure_sap_catalogue_seeded(db_session)
    s4 = db_session.scalar(select(SapProduct).where(SapProduct.code == "s4hana"))
    rel = db_session.scalar(select(SapRelease).where(SapRelease.product_id == s4.id, SapRelease.code == "2023"))
    fi = db_session.scalar(select(SapTopic).where(SapTopic.code == "FI"))
    fi_gl = db_session.scalar(select(SapTopic).where(SapTopic.code == "FI_GL"))

    selection = validate_collection_selection(
        db_session,
        product_id=s4.id,
        release_id=rel.id,
        topic_id=fi.id,
        subtopic_ids=[fi_gl.id],
        source_id=None,
    )
    storage = LocalStorageBackend(root_path=tmp_path / "api_cls_storage")
    doc, _v, _j, _d = ingest_uploaded_document(
        db_session,
        storage=storage,
        selection=selection,
        filename="fi_guide.pdf",
        content_type="application/pdf",
        raw_bytes=_make_pdf_bytes("General Ledger ACDOCA"),
    )

    fake_task = MagicMock()
    fake_task.id = "cls-task-1"
    monkeypatch.setattr(cls_routes.analyze_document_task, "delay", lambda *_a: fake_task)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)

    # Queue batch analysis (must match /analyze/batch, not /analyze/{document_id})
    batch_resp = client.post("/api/v1/classification/analyze/batch")
    assert batch_resp.status_code == 202
    assert len(batch_resp.json()) == 1

    # Queue single-document analysis (conflicts with active batch job -> 409)
    q_resp = client.post(f"/api/v1/classification/analyze/{doc.id}")
    assert q_resp.status_code == 409

    # Run synchronous pipeline for API inspection
    ClassificationPipelineService(db=db_session).analyze_and_classify(document_id=doc.id)

    stats = client.get("/api/v1/classification/statistics")
    assert stats.status_code == 200
    assert stats.json()["analysis_completed"] == 1

    detail = client.get(f"/api/v1/classification/documents/{doc.id}")
    assert detail.status_code == 200
    assert detail.json()["classification_method"] == "rule_based_v1"

    rev = client.post(
        f"/api/v1/classification/documents/{doc.id}/review",
        json={"decision": "approved", "reviewer_name": "reviewer1", "approved_topic_ids": [str(fi_gl.id)]},
    )
    assert rev.status_code == 200
    assert rev.json()["review_status"] == "approved"

    # changes_requested must NOT mark topics as human_approved
    corr = client.post(
        f"/api/v1/classification/documents/{doc.id}/review",
        json={
            "decision": "changes_requested",
            "reviewer_name": "reviewer1",
            "approved_topic_ids": [str(fi.id), str(fi_gl.id)],
        },
    )
    assert corr.status_code == 200
    after_cr = client.get(f"/api/v1/classification/documents/{doc.id}").json()
    assert after_cr["review_status"] == "changes_requested"
    assert after_cr["human_approved_topics"] == []

    # Explicit approval with [FI, FI_GL] approves ONLY FI and FI_GL (never FI_AP..FI_FC)
    app_corr = client.post(
        f"/api/v1/classification/documents/{doc.id}/review",
        json={
            "decision": "approved",
            "reviewer_name": "reviewer1",
            "approved_topic_ids": [str(fi.id), str(fi_gl.id)],
        },
    )
    assert app_corr.status_code == 200
    after = client.get(f"/api/v1/classification/documents/{doc.id}").json()
    approved_codes = {t["topic_code"] for t in after["human_approved_topics"]}
    assert approved_codes == {"FI", "FI_GL"}
    assert approved_codes.isdisjoint({"FI_AP", "FI_AR", "FI_AA", "FI_BL", "FI_FC"})


def test_txt_extracted_preview_is_exact_and_preserves_sha256(
    db_session: Session,
    tmp_path,
) -> None:
    from app.db.session import get_db
    from app.main import create_app

    ensure_sap_catalogue_seeded(db_session)
    s4 = db_session.scalar(select(SapProduct).where(SapProduct.code == "s4hana"))
    rel = db_session.scalar(select(SapRelease).where(SapRelease.product_id == s4.id, SapRelease.code == "2023"))
    fi = db_session.scalar(select(SapTopic).where(SapTopic.code == "FI"))
    fi_gl = db_session.scalar(select(SapTopic).where(SapTopic.code == "FI_GL"))

    selection = validate_collection_selection(
        db_session,
        product_id=s4.id,
        release_id=rel.id,
        topic_id=fi.id,
        subtopic_ids=[fi_gl.id],
        source_id=None,
    )
    storage = LocalStorageBackend(root_path=tmp_path / "txt_preview_storage")
    raw_txt = b"SAP S/4HANA 2023 General Ledger\nChart of Accounts and ACDOCA overview."
    doc, ver, _j, _d = ingest_uploaded_document(
        db_session,
        storage=storage,
        selection=selection,
        filename="clean-sap-fi.txt",
        content_type="text/plain",
        raw_bytes=raw_txt,
    )
    ClassificationPipelineService(db=db_session).analyze_and_classify(document_id=doc.id)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)

    detail = client.get(f"/api/v1/classification/documents/{doc.id}").json()
    assert detail["extracted_text_preview"] == raw_txt.decode("utf-8")
    assert storage.read(ver.raw_storage_key) == raw_txt

