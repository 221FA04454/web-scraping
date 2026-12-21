"""Sprint 2 automated tests: topic collection workflow, validation, upload, partial failure, and mapping."""

import io
import socket
from unittest.mock import MagicMock
import uuid

from fastapi.testclient import TestClient
import httpx
from pypdf import PdfWriter
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.enums import (
    AcquisitionMethod,
    JobOutcome,
    JobStage,
    JobStatus,
    JobType,
    SourceAccessStatus,
    SourceType,
)
from app.models.ingestion import Document, Source, SourceRelease, SourceTopic
from app.models.processing import ProcessingJob
from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic
from app.services.discovery import DiscoveryEngine
from app.services.downloader import DocumentDownloader
from app.services.ingestion_pipeline import IngestionPipelineService
from app.services.robots import RobotsPolicyChecker
from app.services.sap_catalogue import ensure_sap_catalogue_seeded
from app.services.topic_collection import execute_topic_collection_job
from app.storage.local import LocalStorageBackend


def _make_pdf(title: str = "FI General Ledger Guide") -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_metadata({"/Title": title})
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _get_s4_fi_mm(db: Session):
    ensure_sap_catalogue_seeded(db)
    s4 = db.scalar(select(SapProduct).where(SapProduct.code == "s4hana"))
    rel = db.scalar(select(SapRelease).where(SapRelease.product_id == s4.id, SapRelease.code == "2023"))
    fi = db.scalar(select(SapTopic).where(SapTopic.code == "FI"))
    fi_gl = db.scalar(select(SapTopic).where(SapTopic.code == "FI_GL"))
    mm = db.scalar(select(SapTopic).where(SapTopic.code == "MM"))
    mm_pur = db.scalar(select(SapTopic).where(SapTopic.code == "MM_PUR"))
    return s4, rel, fi, fi_gl, mm, mm_pur


def test_restricted_source_and_invalid_subtopic_rejected(db_session: Session) -> None:
    import app.api.routes.collections as col_routes
    from app.db.session import get_db
    from app.main import create_app

    s4, rel, fi, fi_gl, _mm, mm_pur = _get_s4_fi_mm(db_session)
    restricted_src = db_session.scalar(
        select(Source).where(Source.access_status == SourceAccessStatus.RESTRICTED_ROBOTS.value)
    )
    assert restricted_src is not None

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)

    # 1. Restricted source -> 403 Forbidden
    resp_restricted = client.post(
        "/api/v1/collections/start",
        json={
            "product_id": str(s4.id),
            "release_id": str(rel.id),
            "topic_id": str(fi.id),
            "subtopic_ids": [str(fi_gl.id)],
            "source_id": str(restricted_src.id),
        },
    )
    assert resp_restricted.status_code == 403

    # 2. Mismatched subtopic (MM_PUR under FI) -> 400 Bad Request
    accessible_src = Source(
        id=uuid.uuid4(),
        name="Approved SAP API",
        source_type=SourceType.URL.value,
        product_id=s4.id,
        sap_product_category="s4hana",
        base_url="https://docs.example.com/sap",
        acquisition_method=AcquisitionMethod.APPROVED_API.value,
        access_status=SourceAccessStatus.ACCESSIBLE.value,
        is_active=True,
    )
    db_session.add(accessible_src)
    db_session.commit()

    resp_bad_sub = client.post(
        "/api/v1/collections/start",
        json={
            "product_id": str(s4.id),
            "release_id": str(rel.id),
            "topic_id": str(fi.id),
            "subtopic_ids": [str(mm_pur.id)],
            "source_id": str(accessible_src.id),
        },
    )
    assert resp_bad_sub.status_code == 400


def test_user_upload_collection_and_document_topic_mapping(
    db_session: Session,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.api.routes.collections as col_routes
    from app.db.session import get_db
    from app.main import create_app

    s4, rel, fi, fi_gl, _mm, _mm_pur = _get_s4_fi_mm(db_session)
    storage = LocalStorageBackend(root_path=tmp_path / "upload_storage")
    monkeypatch.setattr(col_routes, "get_storage_backend", lambda: storage)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)

    pdf_bytes = _make_pdf("SAP S/4HANA 2023 General Ledger")
    resp = client.post(
        "/api/v1/collections/upload",
        data={
            "product_id": str(s4.id),
            "release_id": str(rel.id),
            "topic_id": str(fi.id),
            "subtopic_ids": str(fi_gl.id),
            "title": "S/4HANA 2023 FI-GL Guide",
        },
        files={"file": ("fi_gl_2023.pdf", pdf_bytes, "application/pdf")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["is_duplicate"] is False
    assert body["document"]["acquisition_method"] == "user_upload"
    assert set(body["document"]["topic_codes"]) == {"FI", "FI_GL"}

    # Query documents by topic & subtopic
    docs_resp = client.get(f"/api/v1/collections/documents?product_id={s4.id}&subtopic_id={fi_gl.id}")
    assert docs_resp.status_code == 200
    assert len(docs_resp.json()) == 1


def test_topic_collection_success_empty_and_partial_failure(
    db_session: Session,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    s4, rel, fi, fi_gl, _mm, _mm_pur = _get_s4_fi_mm(db_session)
    src = Source(
        id=uuid.uuid4(),
        name="Authorized SAP Mirror",
        source_type=SourceType.URL.value,
        product_id=s4.id,
        sap_product_category="s4hana",
        base_url="https://docs.example.com/s4hana/fi",
        allowed_domains=["docs.example.com"],
        acquisition_method=AcquisitionMethod.WEB_CRAWL.value,
        access_status=SourceAccessStatus.ACCESSIBLE.value,
        respect_robots_txt=True,
        is_active=True,
    )
    db_session.add(src)
    db_session.flush()
    db_session.add(SourceRelease(id=uuid.uuid4(), source_id=src.id, release_id=rel.id))
    db_session.add(SourceTopic(id=uuid.uuid4(), source_id=src.id, topic_id=fi.id))
    db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.url.path == "/s4hana/fi/ok":
            return httpx.Response(
                200,
                text="<html><head><title>FI-GL Overview</title></head><body><h1>FI-GL</h1><p>Ledger</p></body></html>",
                headers={"Content-Type": "text/html"},
            )
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    storage = LocalStorageBackend(root_path=tmp_path / "col_storage")
    robots = RobotsPolicyChecker(client=mock_client)
    pipeline = IngestionPipelineService(
        db=db_session,
        storage=storage,
        downloader=DocumentDownloader(client=mock_client, sleep_fn=lambda _: None),
        robots_checker=robots,
    )

    # 1. Partial failure (1 ok + 1 404 -> COMPLETED with PARTIAL_SUCCESS)
    job_partial = ProcessingJob(
        id=uuid.uuid4(),
        job_type=JobType.COLLECT_TOPIC.value,
        status=JobStatus.RUNNING.value,
        current_stage=JobStage.FETCHING.value,
        payload_json={
            "product_id": str(s4.id),
            "release_id": str(rel.id),
            "topic_id": str(fi.id),
            "subtopic_ids": [str(fi_gl.id)],
            "source_id": str(src.id),
            "urls": [
                "https://docs.example.com/s4hana/fi/ok",
                "https://docs.example.com/s4hana/fi/missing",
            ],
        },
    )
    db_session.add(job_partial)
    db_session.commit()

    res_partial = execute_topic_collection_job(
        db_session,
        job=job_partial,
        storage=storage,
        pipeline_service=pipeline,
        robots_checker=robots,
    )
    assert res_partial["status"] == JobStatus.COMPLETED.value
    assert res_partial["outcome"] == JobOutcome.PARTIAL_SUCCESS.value
    assert res_partial["succeeded"] == 1
    assert res_partial["failed"] == 1

    # 2. Empty / all-failing result -> FAILED (never SUCCEEDED)
    job_empty = ProcessingJob(
        id=uuid.uuid4(),
        job_type=JobType.COLLECT_TOPIC.value,
        status=JobStatus.RUNNING.value,
        current_stage=JobStage.FETCHING.value,
        payload_json={
            "product_id": str(s4.id),
            "release_id": str(rel.id),
            "topic_id": str(fi.id),
            "subtopic_ids": [],
            "source_id": str(src.id),
            "urls": ["https://docs.example.com/s4hana/fi/missing"],
        },
    )
    db_session.add(job_empty)
    db_session.commit()

    res_empty = execute_topic_collection_job(
        db_session,
        job=job_empty,
        storage=storage,
        pipeline_service=pipeline,
        robots_checker=robots,
    )
    assert res_empty["status"] == JobStatus.FAILED.value
    assert res_empty["outcome"] == JobOutcome.FAILED_PERMANENT.value

