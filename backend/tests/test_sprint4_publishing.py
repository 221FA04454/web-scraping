"""Sprint 4 automated tests: eligibility rules, subtopic/master/bulk PDF publishing, and APIs."""

import io
from unittest.mock import MagicMock
import uuid

from fastapi.testclient import TestClient
from pypdf import PdfReader
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.enums import (
    ExtractionStatus,
    JobOutcome,
    JobStage,
    JobStatus,
    JobType,
    ReviewStatus,
)
from app.models.ingestion import Document, DocumentTopic
from app.models.processing import ProcessingJob
from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic
from app.services.classification_pipeline import ClassificationPipelineService
from app.services.sap_catalogue import ensure_sap_catalogue_seeded
from app.services.topic_collection import (
    ingest_uploaded_document,
    validate_collection_selection,
)
from app.services.topic_pdf_publishing import (
    TopicPdfPublishingService,
    evaluate_topic_eligibility,
)
from app.storage.local import LocalStorageBackend


def _setup_s4_fi_sample(db: Session, storage: LocalStorageBackend):
    ensure_sap_catalogue_seeded(db)
    s4 = db.scalar(select(SapProduct).where(SapProduct.code == "s4hana"))
    rel_2023 = db.scalar(
        select(SapRelease).where(SapRelease.product_id == s4.id, SapRelease.code == "2023")
    )
    fi = db.scalar(select(SapTopic).where(SapTopic.code == "FI"))
    fi_gl = db.scalar(select(SapTopic).where(SapTopic.code == "FI_GL"))
    fi_ap = db.scalar(select(SapTopic).where(SapTopic.code == "FI_AP"))

    sel = validate_collection_selection(
        db,
        product_id=s4.id,
        release_id=rel_2023.id,
        topic_id=fi.id,
        subtopic_ids=[fi_gl.id, fi_ap.id],
        source_id=None,
    )
    txt = (
        b"SAP S/4HANA 2023 General Ledger Guide\n"
        b"ACDOCA Universal Journal and Chart of Accounts setup via FB50.\n"
    )
    doc, ver, _j, _d = ingest_uploaded_document(
        db,
        storage=storage,
        selection=sel,
        filename="sample-sap-fi.txt",
        content_type="text/plain",
        raw_bytes=txt,
    )
    cls_svc = ClassificationPipelineService(db=db)
    cls_svc.analyze_and_classify(document_id=doc.id)
    return s4, rel_2023, fi, fi_gl, fi_ap, doc, ver, cls_svc


def test_eligibility_excludes_unapproved_failed_missing_and_mismatched(
    db_session: Session,
    tmp_path,
) -> None:
    storage = LocalStorageBackend(root_path=tmp_path / "elig_storage")
    s4, rel_2023, fi, fi_gl, fi_ap, doc, ver, cls_svc = _setup_s4_fi_sample(db_session, storage)

    # 1. Before human approval: user_selected (FI_AP) and auto_detected (FI_GL) are BOTH excluded
    pv_gl_before = evaluate_topic_eligibility(
        db_session, storage=storage, product_id=s4.id, release_id=rel_2023.id, topic_id=fi_gl.id
    )
    assert len(pv_gl_before.eligible) == 0
    assert len(pv_gl_before.excluded) == 1

    pv_ap = evaluate_topic_eligibility(
        db_session, storage=storage, product_id=s4.id, release_id=rel_2023.id, topic_id=fi_ap.id
    )
    assert len(pv_ap.eligible) == 0
    assert "user_selected" in pv_ap.excluded[0].reason

    # 2. Human approves FI and FI_GL -> FI_GL becomes eligible, FI_AP stays excluded!
    cls_svc.submit_review(
        document_id=doc.id,
        decision=ReviewStatus.APPROVED.value,
        reviewer_name="reviewer",
        approved_topic_ids=[fi.id, fi_gl.id],
    )
    pv_gl_after = evaluate_topic_eligibility(
        db_session, storage=storage, product_id=s4.id, release_id=rel_2023.id, topic_id=fi_gl.id
    )
    assert len(pv_gl_after.eligible) == 1
    assert pv_gl_after.eligible[0].document.id == doc.id

    pv_ap_after = evaluate_topic_eligibility(
        db_session, storage=storage, product_id=s4.id, release_id=rel_2023.id, topic_id=fi_ap.id
    )
    assert len(pv_ap_after.eligible) == 0

    # 3. Failed extraction -> excluded
    doc.extraction_status = ExtractionStatus.FAILED.value
    db_session.commit()
    pv_failed = evaluate_topic_eligibility(
        db_session, storage=storage, product_id=s4.id, release_id=rel_2023.id, topic_id=fi_gl.id
    )
    assert len(pv_failed.eligible) == 0
    assert "Extraction status" in pv_failed.excluded[0].reason
    doc.extraction_status = ExtractionStatus.COMPLETED.value
    db_session.commit()

    # 4. Missing source file in storage -> excluded
    storage.delete(ver.raw_storage_key)
    pv_missing = evaluate_topic_eligibility(
        db_session, storage=storage, product_id=s4.id, release_id=rel_2023.id, topic_id=fi_gl.id
    )
    assert len(pv_missing.eligible) == 0
    assert "missing in storage" in pv_missing.excluded[0].reason


def test_subtopic_master_and_bulk_pdf_generation_with_content_verification(
    db_session: Session,
    tmp_path,
) -> None:
    storage = LocalStorageBackend(root_path=tmp_path / "pub_storage")
    s4, rel_2023, fi, fi_gl, fi_ap, doc, _ver, cls_svc = _setup_s4_fi_sample(db_session, storage)
    cls_svc.submit_review(
        document_id=doc.id,
        decision=ReviewStatus.APPROVED.value,
        reviewer_name="reviewer",
        approved_topic_ids=[fi.id, fi_gl.id],
    )

    pub_svc = TopicPdfPublishingService(db=db_session, storage=storage)

    # A. Bulk job across FI_GL (eligible) and FI_AP (empty) -> PARTIAL_SUCCESS
    bulk_job = ProcessingJob(
        id=uuid.uuid4(),
        job_type=JobType.PUBLISH_TOPIC_PDF.value,
        status=JobStatus.RUNNING.value,
        current_stage=JobStage.GENERATING_PDF.value,
        payload_json={
            "product_id": str(s4.id),
            "release_id": str(rel_2023.id),
            "topic_id": str(fi.id),
            "subtopic_ids": [str(fi_gl.id), str(fi_ap.id)],
            "output_mode": "bulk",
            "include_master": True,
            "template_code": "sap_technical",
        },
    )
    db_session.add(bulk_job)
    db_session.commit()

    res = pub_svc.execute_publishing_job(job=bulk_job)
    assert res["status"] == JobStatus.COMPLETED.value
    assert res["outcome"] == JobOutcome.PARTIAL_SUCCESS.value
    assert res["completed"] == 2  # FI_GL + FI Master
    assert res["empty"] == 1  # FI_AP

    gl_result = next(r for r in res["results"] if r.get("topic_code") == "FI_GL")
    assert gl_result["status"] == "completed"
    assert gl_result["file_name"].startswith("SAP_S4HANA_2023_FI_GL_")

    # Verify generated PDF bytes are real and contain actual document content + provenance
    from app.models.artifact import GeneratedArtifact

    gl_art = db_session.get(GeneratedArtifact, uuid.UUID(str(gl_result["artifact_id"])))
    assert gl_art is not None
    pdf_bytes = storage.read(gl_art.storage_key)
    assert pdf_bytes.startswith(b"%PDF-")

    reader = PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) >= 3
    pdf_text = "\n".join(p.extract_text() or "" for p in reader.pages)
    assert "ACDOCA Universal Journal" in pdf_text
    assert "User-Uploaded File" in pdf_text

    # Master PDF deduplicates doc (appears once under FI_GL even though approved for FI + FI_GL)
    master_result = next(r for r in res["results"] if r.get("topic_code") == "FI")
    assert master_result["document_count"] == 1


def test_publishing_api_endpoints(
    db_session: Session,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.api.routes.publishing as pub_routes
    from app.db.session import get_db
    from app.main import create_app

    storage = LocalStorageBackend(root_path=tmp_path / "api_pub_storage")
    s4, rel_2023, fi, fi_gl, fi_ap, doc, _ver, cls_svc = _setup_s4_fi_sample(db_session, storage)
    cls_svc.submit_review(
        document_id=doc.id,
        decision=ReviewStatus.APPROVED.value,
        reviewer_name="reviewer",
        approved_topic_ids=[fi.id, fi_gl.id],
    )

    monkeypatch.setattr(pub_routes, "get_storage_backend", lambda: storage)
    fake_task = MagicMock()
    fake_task.id = "pub-task-1"
    monkeypatch.setattr(pub_routes.publish_topic_pdf_task, "delay", lambda *_a: fake_task)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)

    # 1. Preview eligible & excluded
    pv = client.get(
        f"/api/v1/publishing/preview?product_id={s4.id}&release_id={rel_2023.id}&topic_id={fi.id}&subtopic_ids={fi_gl.id},{fi_ap.id}"
    )
    assert pv.status_code == 200
    pv_list = pv.json()
    assert pv_list[0]["status"] == "ready"
    assert pv_list[0]["eligible_count"] == 1
    assert pv_list[1]["status"] == "no_approved_documents"

    # 2. Queue subtopic PDF generation + 409 duplicate guard
    gen = client.post(
        "/api/v1/publishing/generate",
        json={
            "product_id": str(s4.id),
            "release_id": str(rel_2023.id),
            "topic_id": str(fi.id),
            "subtopic_ids": [str(fi_gl.id)],
            "output_mode": "subtopic",
        },
    )
    assert gen.status_code == 202
    job_id = gen.json()["id"]

    dup = client.post(
        "/api/v1/publishing/generate",
        json={
            "product_id": str(s4.id),
            "release_id": str(rel_2023.id),
            "topic_id": str(fi.id),
            "subtopic_ids": [str(fi_gl.id)],
            "output_mode": "subtopic",
        },
    )
    assert dup.status_code == 409

    # 3. Execute job & download artifact
    job_obj = db_session.get(ProcessingJob, uuid.UUID(job_id))
    TopicPdfPublishingService(db=db_session, storage=storage).execute_publishing_job(job=job_obj)

    arts = client.get(f"/api/v1/publishing/artifacts?product_id={s4.id}")
    assert arts.status_code == 200
    assert len(arts.json()) == 1
    art_id = arts.json()[0]["id"]

    dl = client.get(f"/api/v1/publishing/artifacts/{art_id}/download")
    assert dl.status_code == 200
    assert dl.content.startswith(b"%PDF-")


def test_stabilization_changes_requested_and_pp_excluded_and_sources_separated(
    db_session: Session,
    tmp_path,
) -> None:
    from app.db.session import get_db
    from app.main import create_app

    storage = LocalStorageBackend(root_path=tmp_path / "stab_storage")
    s4, rel_2023, fi, fi_gl, fi_ap, doc, _ver, cls_svc = _setup_s4_fi_sample(db_session, storage)
    pp = db_session.scalar(select(SapTopic).where(SapTopic.code == "PP"))
    assert pp is not None

    # 1. changes_requested must exclude document from publishing
    cls_svc.submit_review(
        document_id=doc.id,
        decision=ReviewStatus.CHANGES_REQUESTED.value,
        reviewer_name="reviewer",
        comments="Needs revision",
    )
    pv_cr = evaluate_topic_eligibility(
        db_session, storage=storage, product_id=s4.id, release_id=rel_2023.id, topic_id=fi_gl.id
    )
    assert len(pv_cr.eligible) == 0

    # 2. Explicit approval for FI + FI_GL -> FI_GL eligible, PP and FI_AP excluded
    cls_svc.submit_review(
        document_id=doc.id,
        decision=ReviewStatus.APPROVED.value,
        reviewer_name="reviewer",
        approved_topic_ids=[fi.id, fi_gl.id],
    )
    assert len(
        evaluate_topic_eligibility(
            db_session, storage=storage, product_id=s4.id, release_id=rel_2023.id, topic_id=fi_gl.id
        ).eligible
    ) == 1
    assert len(
        evaluate_topic_eligibility(
            db_session, storage=storage, product_id=s4.id, release_id=rel_2023.id, topic_id=pp.id
        ).eligible
    ) == 0
    assert len(
        evaluate_topic_eligibility(
            db_session, storage=storage, product_id=s4.id, release_id=rel_2023.id, topic_id=fi_ap.id
        ).eligible
    ) == 0

    # 3. Collections API returns separated mapping sources without repeating codes
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)
    col_docs = client.get(f"/api/v1/collections/documents?product_id={s4.id}").json()
    assert len(col_docs) == 1
    item = col_docs[0]
    assert set(item["user_selected_topics"]) == {"FI", "FI_GL", "FI_AP"}
    assert "FI_GL" in item["auto_detected_topics"]
    assert set(item["human_approved_topics"]) == {"FI", "FI_GL"}
    assert len(item["topic_codes"]) == len(set(item["topic_codes"]))

