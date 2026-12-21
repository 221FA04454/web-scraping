"""Sprint 6 automated tests: SAP BRIM catalogue, classification, publishing, and release ZIPs."""

from unittest.mock import MagicMock
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.artifact import PublishedArchive
from app.models.enums import (
    JobStage,
    JobStatus,
    JobType,
    ReviewStatus,
    SourceAccessStatus,
)
from app.models.ingestion import DocumentTopic, Source
from app.models.processing import ProcessingJob
from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic
from app.services.archive_publishing import ArchivePublishingService
from app.services.classification_pipeline import ClassificationPipelineService
from app.services.sap_catalogue import OFFICIAL_BRIM_HELP_URL, ensure_sap_catalogue_seeded
from app.services.sap_classifier import SapContentAnalyzer
from app.services.topic_collection import ingest_uploaded_document, validate_collection_selection
from app.services.topic_pdf_publishing import TopicPdfPublishingService
from app.storage.local import LocalStorageBackend


def test_brim_catalogue_seeding_and_source_restrictions(db_session: Session) -> None:
    summary = ensure_sap_catalogue_seeded(db_session)
    assert summary.products_total == 11

    brim = db_session.scalar(select(SapProduct).where(SapProduct.code == "brim"))
    assert brim is not None
    assert len(brim.releases) == 1
    assert brim.releases[0].code == "2023"

    brim_modules = db_session.scalars(
        select(SapTopic).where(SapTopic.product_id == brim.id, SapTopic.topic_type == "topic")
    ).all()
    assert {m.code for m in brim_modules} == {
        "BRIM_FICA",
        "BRIM_SOM",
        "BRIM_CC",
        "BRIM_CI",
        "BRIM_TCODE",
    }

    brim_src = db_session.scalar(select(Source).where(Source.base_url == OFFICIAL_BRIM_HELP_URL))
    assert brim_src is not None
    assert brim_src.respect_robots_txt is True
    assert brim_src.access_status == SourceAccessStatus.RESTRICTED_ROBOTS.value
    assert len(brim_src.topic_links) == 5


def test_brim_rule_based_classification_and_approval_isolation(
    db_session: Session,
    tmp_path,
) -> None:
    ensure_sap_catalogue_seeded(db_session)
    brim = db_session.scalar(select(SapProduct).where(SapProduct.code == "brim"))
    rel = db_session.scalar(select(SapRelease).where(SapRelease.product_id == brim.id, SapRelease.code == "2023"))
    fica = db_session.scalar(select(SapTopic).where(SapTopic.code == "BRIM_FICA"))
    fica_post = db_session.scalar(select(SapTopic).where(SapTopic.code == "BRIM_FICA_POST"))
    ci = db_session.scalar(select(SapTopic).where(SapTopic.code == "BRIM_CI"))

    # Direct analyzer check for BRIM terminology & T-codes
    analyzer = SapContentAnalyzer()
    res = analyzer.analyze(
        title="SAP BRIM FI-CA Posting Guide",
        full_text=(
            "SAP S/4HANA 2023 FI-CA Contract Accounting Document Posting uses FPE1 and FPL9 "
            "to post to tables DFKKKO and DFKKOP."
        ),
        headings=["FI-CA Document Posting (FPE1)"],
    )
    assert res.detected_product == "brim"
    detected_codes = {c.topic_code for c in res.candidates}
    assert "BRIM_FICA_POST" in detected_codes
    assert "BRIM_FICA" in detected_codes
    assert "BRIM_CI_BILL" not in detected_codes

    # Upload + analyze -> auto_detected remains pending, never human_approved
    sel = validate_collection_selection(
        db_session,
        product_id=brim.id,
        release_id=rel.id,
        topic_id=fica.id,
        subtopic_ids=[fica_post.id],
        source_id=None,
    )
    storage = LocalStorageBackend(root_path=tmp_path / "brim_cls_storage")
    doc, _v, _j, _d = ingest_uploaded_document(
        db_session,
        storage=storage,
        selection=sel,
        filename="brim-fica-fpe1.txt",
        content_type="text/plain",
        raw_bytes=b"SAP BRIM FI-CA Contract Accounting Document Posting FPE1 FPL9 DFKKKO DFKKOP.",
    )
    cls_svc = ClassificationPipelineService(db=db_session)
    cls_svc.analyze_and_classify(document_id=doc.id)

    approved = db_session.scalars(
        select(DocumentTopic).where(
            DocumentTopic.document_id == doc.id,
            DocumentTopic.mapping_source == "human_approved",
        )
    ).all()
    assert approved == []
    assert ci is not None


def test_brim_pdf_publishing_and_release_zip_archive(
    db_session: Session,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.api.routes.publishing as pub_routes
    from app.db.session import get_db
    from app.main import create_app

    ensure_sap_catalogue_seeded(db_session)
    brim = db_session.scalar(select(SapProduct).where(SapProduct.code == "brim"))
    rel = db_session.scalar(select(SapRelease).where(SapRelease.product_id == brim.id, SapRelease.code == "2023"))
    fica = db_session.scalar(select(SapTopic).where(SapTopic.code == "BRIM_FICA"))
    fica_post = db_session.scalar(select(SapTopic).where(SapTopic.code == "BRIM_FICA_POST"))

    sel = validate_collection_selection(
        db_session,
        product_id=brim.id,
        release_id=rel.id,
        topic_id=fica.id,
        subtopic_ids=[fica_post.id],
        source_id=None,
    )
    storage = LocalStorageBackend(root_path=tmp_path / "brim_pub_storage")
    doc, _v, _j, _d = ingest_uploaded_document(
        db_session,
        storage=storage,
        selection=sel,
        filename="brim-fica.txt",
        content_type="text/plain",
        raw_bytes=b"SAP BRIM FI-CA Contract Accounting Document Posting FPE1 FPL9 DFKKKO DFKKOP.",
    )
    cls_svc = ClassificationPipelineService(db=db_session)
    cls_svc.analyze_and_classify(document_id=doc.id)
    cls_svc.submit_review(
        document_id=doc.id,
        decision=ReviewStatus.APPROVED.value,
        reviewer_name="reviewer",
        approved_topic_ids=[fica.id, fica_post.id],
    )

    pub_svc = TopicPdfPublishingService(db=db_session, storage=storage)
    pub_job = ProcessingJob(
        id=uuid.uuid4(),
        job_type=JobType.PUBLISH_TOPIC_PDF.value,
        status=JobStatus.RUNNING.value,
        current_stage=JobStage.GENERATING_PDF.value,
        payload_json={
            "product_id": str(brim.id),
            "release_id": str(rel.id),
            "topic_id": str(fica.id),
            "subtopic_ids": [str(fica_post.id)],
            "output_mode": "bulk",
            "include_master": True,
        },
    )
    db_session.add(pub_job)
    db_session.commit()
    res = pub_svc.execute_publishing_job(job=pub_job)
    assert res["completed"] == 2

    # Create ZIP archive via API using entire_release=True
    monkeypatch.setattr(pub_routes, "get_storage_backend", lambda: storage)
    fake_task = MagicMock()
    fake_task.id = "brim-zip-1"
    monkeypatch.setattr(pub_routes.create_zip_archive_task, "delay", lambda *_a: fake_task)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)

    arch_resp = client.post(
        "/api/v1/publishing/archives",
        json={
            "product_id": str(brim.id),
            "release_id": str(rel.id),
            "entire_release": True,
        },
    )
    assert arch_resp.status_code == 202
    arch = db_session.get(PublishedArchive, uuid.UUID(arch_resp.json()["id"]))
    assert arch is not None

    done = ArchivePublishingService(db=db_session, storage=storage).execute_archive_job(archive=arch)
    assert done.status == "completed"
    assert done.included_count == 2

