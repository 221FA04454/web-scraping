"""Phase 3 automated tests: PDF templates, ReportLab generation, TOC, metadata, versioning, and APIs."""

from datetime import UTC, datetime
import io
from unittest.mock import MagicMock
import uuid

from fastapi.testclient import TestClient
from PIL import Image as PilImage
from pypdf import PdfReader
import pytest
from sqlalchemy.orm import Session

from app.models.artifact import GeneratedArtifact
from app.models.enums import DocumentStatus, ExtractionStatus, JobStatus, SapProductCategory
from app.models.extraction import ExtractedContent, ExtractedImage, ExtractedSection
from app.models.ingestion import Document, DocumentVersion, Source
from app.services.pdf_blocks import parse_html_to_blocks
from app.services.pdf_generator import (
    PdfDocumentMetadata,
    PdfGeneratorService,
    TemplateStyleConfig,
)
from app.services.pdf_pipeline import PdfPublishingService
from app.services.pdf_templates import ensure_default_templates
from app.storage.local import LocalStorageBackend


def _make_png_bytes() -> bytes:
    buf = io.BytesIO()
    img = PilImage.new("RGB", (120, 60), color=(29, 78, 216))
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_default_sap_templates_seeded(db_session: Session) -> None:
    templates = ensure_default_templates(db_session)
    codes = {t.code for t in templates}
    assert {
        "sap_technical",
        "sap_functional",
        "sap_configuration",
        "sap_developer",
        "sap_administration",
        "sap_reference",
    }.issubset(codes)


def test_reportlab_pdf_generation_toc_tables_code_images_and_metadata(tmp_path) -> None:
    storage = LocalStorageBackend(root_path=tmp_path / "pdf_assets")
    png_key = "sap/abap/img/diagram.png"
    storage.save(png_key, _make_png_bytes(), content_type="image/png")

    large_rows = "".join(
        f"<tr><td>PARAM_{i}</td><td>Value {i}</td><td>Configuration parameter description {i}</td></tr>"
        for i in range(1, 36)
    )
    html_bytes = (
        f"<html><body>"
        f"<h1>Architecture Overview</h1>"
        f"<p>This guide explains <b>SAP S/4HANA</b> integration with <code>BAPI_USER_GET_DETAIL</code>.</p>"
        f'<div class="note">Always transport customizing requests via STMS.</div>'
        f"<h2>ABAP Example</h2>"
        f'<pre class="language-abap">REPORT z_sap_demo.\nDATA: lv_msg TYPE string.\nWRITE: / lv_msg.</pre>'
        f"<h2>Architecture Diagram</h2>"
        f'<img src="https://help.sap.com/img/diagram.png" alt="SAP Diagram" />'
        f"<h2>Parameters Table</h2>"
        f"<table><thead><tr><th>Parameter</th><th>Default</th><th>Description</th></tr></thead>"
        f"<tbody>{large_rows}</tbody></table>"
        f'<p>See <a href="https://help.sap.com/docs/s4hana">Official Reference</a>.</p>'
        f"</body></html>"
    ).encode("utf-8")

    body = parse_html_to_blocks(
        html_bytes,
        base_url="https://help.sap.com/docs/",
        image_map={"https://help.sap.com/img/diagram.png": png_key},
    )
    meta = PdfDocumentMetadata(
        pdf_document_id=str(uuid.uuid4()),
        original_document_id=str(uuid.uuid4()),
        original_document_version=1,
        sap_product_category="s4hana",
        title="SAP S/4HANA Integration Guide",
        template_name="SAP Technical Documentation",
        template_version="1.0.0",
        pdf_version=1,
        source_url="https://help.sap.com/docs/s4hana",
        generated_at=datetime.now(UTC),
    )
    tpl = TemplateStyleConfig(
        name="SAP Technical Documentation",
        version="1.0.0",
        accent_color="#0F172A",
    )

    generator = PdfGeneratorService(storage=storage)
    pdf_bytes = generator.generate(body=body, meta=meta, tpl=tpl)

    assert pdf_bytes.startswith(b"%PDF-")
    reader = PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) >= 3  # Cover + TOC + multi-page body

    full_pdf_text = "\n".join(page.extract_text() or "" for page in reader.pages)
    assert "Table of Contents" in full_pdf_text
    assert "Architecture Overview" in full_pdf_text
    assert "REPORT z_sap_demo" in full_pdf_text
    assert "PARAM_35" in full_pdf_text

    assert reader.metadata is not None
    assert reader.metadata.get("/Title") == "SAP S/4HANA Integration Guide"
    assert reader.metadata.get("/SAPProductCategory") == "s4hana"
    assert reader.metadata.get("/PDFVersion") == "1"
    assert reader.metadata.get("/TemplateName") == "SAP Technical Documentation"


def test_pdf_publishing_versioning_and_storage_preservation(
    db_session: Session,
    tmp_path,
) -> None:
    storage = LocalStorageBackend(root_path=tmp_path / "pub_storage")
    source = Source(
        id=uuid.uuid4(),
        name="SAP ABAP Docs",
        sap_product_category=SapProductCategory.ABAP.value,
        base_url="https://help.sap.com/docs/abap",
    )
    db_session.add(source)
    db_session.flush()

    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    raw_key = f"sap/abap/html/{doc_id}/v1/abap.html"
    storage.save(
        raw_key,
        b"<html><body><h1>ABAP Objects</h1><p>Classes and interfaces.</p></body></html>",
        content_type="text/html",
    )

    doc = Document(
        id=doc_id,
        source_id=source.id,
        canonical_url="https://help.sap.com/docs/abap",
        title="ABAP Objects Reference",
        document_type="html",
        sap_product_category=SapProductCategory.ABAP.value,
        current_version_id=ver_id,
        status=DocumentStatus.ACTIVE.value,
        extraction_status=ExtractionStatus.COMPLETED.value,
        processing_status=JobStatus.COMPLETED.value,
    )
    ver = DocumentVersion(
        id=ver_id,
        document_id=doc_id,
        version_number=1,
        content_hash="a" * 64,
        raw_storage_key=raw_key,
        mime_type="text/html",
        byte_size=75,
        source_url="https://help.sap.com/docs/abap",
    )
    ext = ExtractedContent(
        id=uuid.uuid4(),
        document_version_id=ver_id,
        extractor_name="test",
        extractor_version="2.0.0",
        title="ABAP Objects Reference",
        full_text="ABAP Objects Classes and interfaces.",
        word_count=5,
        char_count=36,
    )
    db_session.add_all([doc, ver, ext])
    db_session.flush()
    db_session.add(
        ExtractedSection(
            extracted_content_id=ext.id,
            section_order=1,
            heading_level=1,
            heading="ABAP Objects",
            content_text="Classes and interfaces.",
        )
    )
    db_session.commit()

    service = PdfPublishingService(db=db_session, storage=storage)

    # Generate v1
    art1 = service.generate_pdf(document_id=doc_id, template_code="sap_developer")
    assert art1.generation_number == 1
    assert art1.is_latest is True
    assert storage.exists(art1.storage_key)

    # Regenerate v2 -> v1 preserved, v2 becomes latest
    art2 = service.generate_pdf(document_id=doc_id, template_code="sap_technical")
    assert art2.generation_number == 2
    assert art2.is_latest is True
    assert storage.exists(art1.storage_key)
    assert storage.exists(art2.storage_key)

    db_session.refresh(art1)
    assert art1.is_latest is False


def test_pdf_api_endpoints_and_duplicate_job_guard(
    db_session: Session,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.api.routes.pdf as pdf_routes
    from app.db.session import get_db
    from app.main import create_app

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    fake_task = MagicMock()
    fake_task.id = "pdf-celery-123"
    monkeypatch.setattr(pdf_routes.generate_pdf_task, "delay", lambda *_a: fake_task)
    storage = LocalStorageBackend(root_path=tmp_path / "api_pdf_storage")
    monkeypatch.setattr(pdf_routes, "get_storage_backend", lambda: storage)

    source = Source(
        id=uuid.uuid4(),
        name="SAP BTP",
        sap_product_category=SapProductCategory.BTP.value,
        base_url="https://help.sap.com/docs/btp",
    )
    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    doc = Document(
        id=doc_id,
        source_id=source.id,
        canonical_url="https://help.sap.com/docs/btp",
        title="SAP BTP Guide",
        document_type="html",
        sap_product_category=SapProductCategory.BTP.value,
        current_version_id=ver_id,
    )
    ver = DocumentVersion(
        id=ver_id,
        document_id=doc_id,
        version_number=1,
        content_hash="b" * 64,
        raw_storage_key="sap/btp/html/x/v1/btp.html",
        mime_type="text/html",
        byte_size=10,
    )
    db_session.add_all([source, doc, ver])
    db_session.commit()

    client = TestClient(app)

    # Templates seeded automatically
    tpls = client.get("/api/v1/pdf/templates")
    assert tpls.status_code == 200
    assert len(tpls.json()) >= 6

    # Create & delete custom template
    custom = client.post(
        "/api/v1/pdf/templates",
        json={"code": "custom_sap", "name": "Custom SAP Template"},
    )
    assert custom.status_code == 201
    custom_id = custom.json()["id"]
    assert client.delete(f"/api/v1/pdf/templates/{custom_id}").status_code == 204

    # Queue PDF job
    gen = client.post("/api/v1/pdf/generate", json={"document_id": str(doc_id)})
    assert gen.status_code == 202
    job_id = gen.json()["id"]

    # Duplicate active job blocked with 409
    dup = client.post("/api/v1/pdf/generate", json={"document_id": str(doc_id)})
    assert dup.status_code == 409

    # Cancel & Retry
    assert client.post(f"/api/v1/pdf/jobs/{job_id}/cancel").status_code == 200
    assert client.post(f"/api/v1/pdf/jobs/{job_id}/retry").status_code == 200

    # Statistics endpoint
    stats = client.get("/api/v1/pdf/statistics")
    assert stats.status_code == 200
    assert stats.json()["active_jobs"] == 1

