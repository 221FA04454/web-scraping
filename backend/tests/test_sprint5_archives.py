"""Sprint 5 automated tests: ZIP archive creation, manifest, security, partial success, and APIs."""

import io
import json
from unittest.mock import MagicMock
import uuid
import zipfile

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.artifact import GeneratedArtifact, PublishedArchive
from app.models.enums import JobStage, JobStatus, JobType, ReviewStatus
from app.models.processing import ProcessingJob
from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic
from app.services.archive_publishing import ArchivePublishingService
from app.services.classification_pipeline import ClassificationPipelineService
from app.services.sap_catalogue import ensure_sap_catalogue_seeded
from app.services.topic_collection import ingest_uploaded_document, validate_collection_selection
from app.services.topic_pdf_publishing import TopicPdfPublishingService
from app.storage.local import LocalStorageBackend


def _create_approved_published_pdf(db: Session, storage: LocalStorageBackend):
    ensure_sap_catalogue_seeded(db)
    s4 = db.scalar(select(SapProduct).where(SapProduct.code == "s4hana"))
    rel = db.scalar(select(SapRelease).where(SapRelease.product_id == s4.id, SapRelease.code == "2023"))
    fi = db.scalar(select(SapTopic).where(SapTopic.code == "FI"))
    fi_gl = db.scalar(select(SapTopic).where(SapTopic.code == "FI_GL"))

    sel = validate_collection_selection(
        db,
        product_id=s4.id,
        release_id=rel.id,
        topic_id=fi.id,
        subtopic_ids=[fi_gl.id],
        source_id=None,
    )
    doc, ver, _j, _d = ingest_uploaded_document(
        db,
        storage=storage,
        selection=sel,
        filename="sample-sap-fi.txt",
        content_type="text/plain",
        raw_bytes=b"SAP S/4HANA 2023 General Ledger ACDOCA chart of accounts FB50.",
    )
    cls_svc = ClassificationPipelineService(db=db)
    cls_svc.analyze_and_classify(document_id=doc.id)
    cls_svc.submit_review(
        document_id=doc.id,
        decision=ReviewStatus.APPROVED.value,
        reviewer_name="reviewer",
        approved_topic_ids=[fi.id, fi_gl.id],
    )

    pub_svc = TopicPdfPublishingService(db=db, storage=storage)
    job = ProcessingJob(
        id=uuid.uuid4(),
        job_type=JobType.PUBLISH_TOPIC_PDF.value,
        status=JobStatus.RUNNING.value,
        current_stage=JobStage.GENERATING_PDF.value,
        payload_json={
            "product_id": str(s4.id),
            "release_id": str(rel.id),
            "topic_id": str(fi.id),
            "subtopic_ids": [str(fi_gl.id)],
            "output_mode": "bulk",
            "include_master": True,
        },
    )
    db.add(job)
    db.commit()
    res = pub_svc.execute_publishing_job(job=job)
    art_ids = [r["artifact_id"] for r in res["results"] if r.get("status") == "completed"]
    return s4, rel, fi, fi_gl, doc, job, art_ids, cls_svc


def test_zip_creation_manifest_dedup_and_path_traversal_safety(
    db_session: Session,
    tmp_path,
) -> None:
    storage = LocalStorageBackend(root_path=tmp_path / "zip_storage")
    s4, rel, _fi, _fi_gl, doc, pub_job, art_ids, _cls = _create_approved_published_pdf(
        db_session, storage
    )
    assert len(art_ids) == 2  # Subtopic FI_GL + Master FI

    # Inject unsafe path-traversal file_name on one artifact to verify sanitization
    art0 = db_session.get(GeneratedArtifact, uuid.UUID(art_ids[0]))
    assert art0 is not None
    art0.file_name = "../../evil_path/FI_GL.pdf"
    db_session.commit()

    # Pass duplicate artifact IDs to verify deduplication
    dup_ids = [art_ids[0], art_ids[0], art_ids[1]]
    archive = PublishedArchive(
        id=uuid.uuid4(),
        product_id=s4.id,
        release_id=rel.id,
        publishing_job_id=pub_job.id,
        title="S4 2023 FI Bundle",
        file_name="../../unsafe_bundle.zip",
        status="queued",
        included_artifact_ids=dup_ids,
    )
    db_session.add(archive)
    db_session.commit()

    svc = ArchivePublishingService(db=db_session, storage=storage)
    done = svc.execute_archive_job(archive=archive)
    assert done.status == "completed"
    assert done.included_count == 2
    assert done.failed_count == 0
    assert ".." not in done.file_name
    assert done.byte_size > 0
    assert len(done.content_hash) == 64

    zip_bytes = storage.read(done.storage_key)
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = zf.namelist()
        assert "manifest.json" in names
        assert all(".." not in n for n in names)
        pdf_entries = [n for n in names if n.startswith("pdfs/")]
        assert len(pdf_entries) == 2

        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["archive_id"] == str(done.id)
        assert manifest["product_code"] == "s4hana"
        assert manifest["release_code"] == "2023"
        assert manifest["included_count"] == 2
        assert str(doc.id) in manifest["artifacts"][0]["source_document_ids"]


def test_zip_partial_success_empty_rejection_and_security_isolation(
    db_session: Session,
    tmp_path,
) -> None:
    storage = LocalStorageBackend(root_path=tmp_path / "zip_sec_storage")
    s4, rel, _fi, _fi_gl, doc, pub_job, art_ids, cls_svc = _create_approved_published_pdf(
        db_session, storage
    )

    # Delete second artifact's file from storage to trigger partial_success
    art1 = db_session.get(GeneratedArtifact, uuid.UUID(art_ids[1]))
    assert art1 is not None
    storage.delete(art1.storage_key)

    # Create an artifact from a different product (ecc) to test product isolation
    ecc = db_session.scalar(select(SapProduct).where(SapProduct.code == "ecc"))
    other_art = GeneratedArtifact(
        id=uuid.uuid4(),
        artifact_type="topic_subtopic_pdf",
        product_id=ecc.id,
        release_id=rel.id,
        title="ECC Doc",
        storage_key="sap/ecc/doc.pdf",
        file_name="ecc.pdf",
        byte_size=10,
        content_hash="c" * 64,
        generation_number=1,
        is_latest=True,
        include_unreviewed=False,
    )
    db_session.add(other_art)
    db_session.commit()

    archive = PublishedArchive(
        id=uuid.uuid4(),
        product_id=s4.id,
        release_id=rel.id,
        publishing_job_id=pub_job.id,
        title="Partial Bundle",
        file_name="partial.zip",
        status="queued",
        included_artifact_ids=[art_ids[0], art_ids[1], str(other_art.id)],
    )
    db_session.add(archive)
    db_session.commit()

    svc = ArchivePublishingService(db=db_session, storage=storage)
    done = svc.execute_archive_job(archive=archive)
    assert done.status == "partial_success"
    assert done.included_count == 1
    assert done.failed_count == 2

    # Unapprove source document -> empty archive must be rejected (status == "failed")
    cls_svc.submit_review(
        document_id=doc.id,
        decision=ReviewStatus.REJECTED.value,
        reviewer_name="reviewer",
    )
    empty_arch = PublishedArchive(
        id=uuid.uuid4(),
        product_id=s4.id,
        release_id=rel.id,
        title="Rejected Bundle",
        file_name="rejected.zip",
        status="queued",
        included_artifact_ids=[art_ids[0]],
    )
    db_session.add(empty_arch)
    db_session.commit()

    failed_arch = svc.execute_archive_job(archive=empty_arch)
    assert failed_arch.status == "failed"
    assert failed_arch.included_count == 0
    assert failed_arch.storage_key == ""


def test_archive_api_endpoints_and_celery_task(
    db_session: Session,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.api.routes.publishing as pub_routes
    from app.db.session import get_db
    from app.main import create_app
    from app.worker import tasks as worker_tasks

    storage = LocalStorageBackend(root_path=tmp_path / "api_zip_storage")
    s4, rel, _fi, _fi_gl, _doc, pub_job, _art_ids, _cls = _create_approved_published_pdf(
        db_session, storage
    )

    monkeypatch.setattr(pub_routes, "get_storage_backend", lambda: storage)
    fake_task = MagicMock()
    fake_task.id = "zip-task-1"
    monkeypatch.setattr(pub_routes.create_zip_archive_task, "delay", lambda *_a: fake_task)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)

    # Empty request rejected with 400
    bad = client.post(
        "/api/v1/publishing/archives",
        json={"product_id": str(s4.id), "release_id": str(rel.id), "artifact_ids": []},
    )
    assert bad.status_code == 400

    # Queue archive from publishing_job_id
    resp = client.post(
        "/api/v1/publishing/archives",
        json={
            "product_id": str(s4.id),
            "release_id": str(rel.id),
            "publishing_job_id": str(pub_job.id),
        },
    )
    assert resp.status_code == 202
    arch_id = resp.json()["id"]
    job_id = resp.json()["archive_job_id"]

    # Download before completion -> 409
    not_ready = client.get(f"/api/v1/publishing/archives/{arch_id}/download")
    assert not_ready.status_code == 409

    # Run Celery task directly against db_session
    class _NoCloseSession:
        def __init__(self, inner: Session) -> None:
            self._inner = inner

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

        def close(self) -> None:
            pass

    monkeypatch.setattr(worker_tasks, "SessionLocal", lambda: _NoCloseSession(db_session))
    monkeypatch.setattr(worker_tasks, "get_storage_backend", lambda: storage)
    task_res = worker_tasks.create_zip_archive_task.run(str(job_id))
    assert task_res["status"] == "completed"
    assert task_res["included_count"] == 2

    # List, inspect, and download ZIP
    assert len(client.get(f"/api/v1/publishing/archives?product_id={s4.id}").json()) == 1
    detail = client.get(f"/api/v1/publishing/archives/{arch_id}").json()
    assert detail["status"] == "completed"

    dl = client.get(f"/api/v1/publishing/archives/{arch_id}/download")
    assert dl.status_code == 200
    assert dl.headers["content-type"] == "application/zip"
    assert dl.content.startswith(b"PK")

