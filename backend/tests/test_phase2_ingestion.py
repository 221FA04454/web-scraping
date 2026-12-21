"""Phase 2 automated test suite: security, discovery, downloader, extraction, pipeline, and API."""

import io
import socket
import uuid
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.enums import ExtractionStatus, JobOutcome, SapProductCategory
from app.models.ingestion import Source
from app.models.processing import ProcessingJob
from app.services.discovery import DiscoveryEngine
from app.services.downloader import DocumentDownloader, DownloadError
from app.services.extractor import ContentExtractor
from app.services.ingestion_pipeline import IngestionPipelineService
from app.services.security import SSRFError, normalize_url, validate_url_ssrf
from app.storage.local import LocalStorageBackend


def _make_minimal_pdf_bytes(text: str = "SAP S/4HANA Configuration Guide") -> bytes:
    """Create a valid minimal PDF in memory using pypdf."""
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_metadata({"/Title": text, "/Author": "SAP Docs"})
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Security & URL Normalization
# ---------------------------------------------------------------------------


def test_ssrf_blocks_private_loopback_and_bad_schemes() -> None:
    with pytest.raises(SSRFError):
        validate_url_ssrf("file:///etc/passwd", resolve_dns=False)
    with pytest.raises(SSRFError):
        validate_url_ssrf("http://user:pass@help.sap.com/", resolve_dns=False)
    with pytest.raises(SSRFError):
        validate_url_ssrf("http://localhost:8000/health", resolve_dns=False)
    with pytest.raises(SSRFError):
        validate_url_ssrf("http://127.0.0.1/admin", resolve_dns=False)
    with pytest.raises(SSRFError):
        validate_url_ssrf("http://169.254.169.254/latest/meta-data/", resolve_dns=False)
    with pytest.raises(SSRFError):
        validate_url_ssrf("https://evil.example.com/", allowed_domains=["help.sap.com"], resolve_dns=False)


def test_ssrf_blocks_dns_resolving_to_private_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_getaddrinfo(*_args, **_kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(SSRFError):
        validate_url_ssrf("https://internal.sap.example/", resolve_dns=True)


def test_url_normalization_deduplicates_variants() -> None:
    u1 = normalize_url("HTTPS://Help.SAP.com:443/docs/guide/?b=2&utm_source=x&a=1#section")
    u2 = normalize_url("https://help.sap.com/docs/guide?a=1&b=2")
    assert u1 == u2
    assert u1 == "https://help.sap.com/docs/guide?a=1&b=2"


# ---------------------------------------------------------------------------
# 2. Discovery Engine (Sitemap + BFS)
# ---------------------------------------------------------------------------


def test_discovery_engine_parses_sitemap_and_links(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if url.endswith("/sitemap.xml"):
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                "<url><loc>https://help.sap.com/docs/abap-intro</loc></url>"
                "</urlset>"
            )
            return httpx.Response(200, content=xml.encode(), headers={"Content-Type": "application/xml"})
        if url == "https://help.sap.com/docs/":
            html = (
                '<html><body>'
                '<a href="/docs/s4hana-guide">S/4HANA</a>'
                '<a href="https://external.example.com/ad">External</a>'
                '<a href="/assets/logo.png">Logo</a>'
                "</body></html>"
            )
            return httpx.Response(200, text=html, headers={"Content-Type": "text/html"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    engine = DiscoveryEngine(settings=Settings(CRAWL_DELAY_SECONDS=0.0), client=client, sleep_fn=lambda _: None)
    links = engine.discover(
        "https://help.sap.com/docs/",
        allowed_domains=["help.sap.com"],
        max_depth=1,
        max_pages=10,
    )
    norms = {link.normalized_url for link in links}
    assert "https://help.sap.com/docs" in norms
    assert "https://help.sap.com/docs/abap-intro" in norms
    assert "https://help.sap.com/docs/s4hana-guide" in norms
    assert "https://external.example.com/ad" not in norms
    assert "https://help.sap.com/assets/logo.png" not in norms


# ---------------------------------------------------------------------------
# 3. Downloader (Retries, Size Limits, Magic-Byte Validation)
# ---------------------------------------------------------------------------


def test_downloader_retries_transient_503_and_validates_html(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    attempts = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(503, text="Busy")
        return httpx.Response(
            200,
            text="<html><head><title>ABAP Guide</title></head><body><h1>Intro</h1><p>Hello</p></body></html>",
            headers={"Content-Type": "text/html; charset=utf-8"},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    downloader = DocumentDownloader(client=client, sleep_fn=lambda _: None)
    doc = downloader.download("https://help.sap.com/docs/abap", allowed_domains=["help.sap.com"])
    assert attempts["count"] == 2
    assert doc.document_type == "html"
    assert doc.byte_size > 0
    assert len(doc.content_hash) == 64


def test_downloader_rejects_oversized_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, content=b"<html>" + b"a" * 200 + b"</html>", headers={"Content-Type": "text/html"})
        )
    )
    downloader = DocumentDownloader(
        settings=Settings(MAX_DOWNLOAD_BYTES=50),
        client=client,
        sleep_fn=lambda _: None,
    )
    with pytest.raises(DownloadError, match="exceeded max size"):
        downloader.download("https://help.sap.com/docs/big", allowed_domains=["help.sap.com"])


# ---------------------------------------------------------------------------
# 4. Content Extraction (HTML & PDF)
# ---------------------------------------------------------------------------


def test_html_and_pdf_extraction() -> None:
    extractor = ContentExtractor()
    html_bytes = (
        b'<html lang="en"><head><title>SAP Fiori</title>'
        b'<link rel="canonical" href="https://help.sap.com/docs/fiori" />'
        b'<meta name="description" content="Fiori launchpad guide" /></head>'
        b"<body><h1>Overview</h1><p>Fiori apps.</p><pre>sap.ui.define()</pre></body></html>"
    )
    res = extractor.extract(html_bytes, "html")
    assert res.status == ExtractionStatus.COMPLETED.value
    assert res.title == "SAP Fiori"
    assert res.language == "en"
    assert res.canonical_url == "https://help.sap.com/docs/fiori"
    assert res.word_count >= 3
    assert len(res.sections) == 1
    assert res.metadata_json["code_block_count"] == 1

    pdf_bytes = _make_minimal_pdf_bytes("SAP HANA Guide")
    pdf_res = extractor.extract(pdf_bytes, "pdf")
    assert pdf_res.title == "SAP HANA Guide"
    assert pdf_res.metadata_json["page_count"] == 1
    assert pdf_res.status in (ExtractionStatus.COMPLETED.value, ExtractionStatus.PARTIAL.value)


# ---------------------------------------------------------------------------
# 5. End-to-End Pipeline: Deduplication & Version Preservation
# ---------------------------------------------------------------------------


def test_ingestion_pipeline_dedup_and_versioning(
    db_session: Session,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    source = Source(
        id=uuid.uuid4(),
        name="SAP S/4HANA Docs",
        sap_product_category=SapProductCategory.S4HANA.value,
        base_url="https://help.sap.com/docs/s4",
        respect_robots_txt=False,
        allowed_domains=["help.sap.com"],
    )
    db_session.add(source)
    db_session.commit()

    payload_html = {"body": "<html><head><title>S/4HANA</title></head><body><h1>V1</h1><p>First</p></body></html>"}

    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, text=payload_html["body"], headers={"Content-Type": "text/html"})
        )
    )
    storage = LocalStorageBackend(root_path=tmp_path / "storage")
    pipeline = IngestionPipelineService(
        db=db_session,
        storage=storage,
        downloader=DocumentDownloader(client=client, sleep_fn=lambda _: None),
    )

    # First ingest -> v1
    out1 = pipeline.ingest_url(source=source, url="https://help.sap.com/docs/s4")
    assert out1.outcome == JobOutcome.SUCCEEDED.value
    assert out1.version_number == 1
    assert out1.is_duplicate is False

    # Identical content -> skipped duplicate
    out2 = pipeline.ingest_url(source=source, url="https://help.sap.com/docs/s4?utm_source=test")
    assert out2.outcome == JobOutcome.SKIPPED_DUPLICATE.value
    assert out2.is_duplicate is True
    assert out2.version_number == 1

    # Updated content -> v2 preserved alongside v1
    payload_html["body"] = "<html><head><title>S/4HANA</title></head><body><h1>V2</h1><p>Updated</p></body></html>"
    out3 = pipeline.ingest_url(source=source, url="https://help.sap.com/docs/s4")
    assert out3.outcome == JobOutcome.SUCCEEDED.value
    assert out3.version_number == 2
    assert out3.document_id == out1.document_id


# ---------------------------------------------------------------------------
# 6. REST API Endpoints (Sources, Discovery, Ingestion, Documents)
# ---------------------------------------------------------------------------


def test_phase2_api_crud_and_ingestion_endpoints(
    db_session: Session,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Patch database session & celery delay before importing app routes
    import app.api.routes.discovery as disc_routes
    import app.api.routes.documents as doc_routes
    import app.api.routes.ingestion as ing_routes
    from app.db.session import get_db
    from app.main import create_app

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session

    fake_task = MagicMock()
    fake_task.id = "celery-task-123"
    monkeypatch.setattr(disc_routes.discover_source_task, "delay", lambda *_a: fake_task)
    monkeypatch.setattr(ing_routes.ingest_url_task, "delay", lambda *_a: fake_task)
    storage = LocalStorageBackend(root_path=tmp_path / "api_storage")
    monkeypatch.setattr(doc_routes, "get_storage_backend", lambda: storage)

    client = TestClient(app)

    # SSRF rejection on source creation
    bad_resp = client.post(
        "/api/v1/sources",
        json={"name": "Bad", "base_url": "http://127.0.0.1/secret", "sap_product_category": "abap"},
    )
    assert bad_resp.status_code == 400

    # Valid source creation
    create_resp = client.post(
        "/api/v1/sources",
        json={"name": "SAP BTP Docs", "base_url": "https://help.sap.com/docs/btp", "sap_product_category": "btp"},
    )
    assert create_resp.status_code == 201
    source_id = create_resp.json()["id"]

    # List & start discovery
    assert len(client.get("/api/v1/sources").json()) == 1
    disc_resp = client.post("/api/v1/discovery/start", json={"source_id": source_id})
    assert disc_resp.status_code == 202
    assert disc_resp.json()["celery_task_id"] == "celery-task-123"

    # Start ingestion & check statistics
    ing_resp = client.post(
        "/api/v1/ingestion/start",
        json={"source_id": source_id, "url": "https://help.sap.com/docs/btp/intro"},
    )
    assert ing_resp.status_code == 202
    job_id = ing_resp.json()[0]["id"]

    stats_resp = client.get("/api/v1/ingestion/statistics")
    assert stats_resp.status_code == 200
    assert stats_resp.json()["total_sources"] == 1
    assert stats_resp.json()["queued_jobs"] >= 2

    # Cancel job
    cancel_resp = client.post(f"/api/v1/ingestion/jobs/{job_id}/cancel")
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"

    # Retry job
    retry_resp = client.post(f"/api/v1/ingestion/jobs/{job_id}/retry")
    assert retry_resp.status_code == 200
    assert retry_resp.json()["status"] == "queued"

    # Verify job exists in DB
    assert db_session.get(ProcessingJob, uuid.UUID(job_id)) is not None


# ---------------------------------------------------------------------------
# 7. Extended Security & End-to-End Mock Site Verification
# ---------------------------------------------------------------------------


def test_ssrf_blocks_ipv6_reserved_multicast_and_malicious_filenames() -> None:
    from app.services.security import sanitize_filename

    with pytest.raises(SSRFError):
        validate_url_ssrf("http://[::1]/admin", resolve_dns=False)
    with pytest.raises(SSRFError):
        validate_url_ssrf("http://[fe80::1]/meta", resolve_dns=False)
    with pytest.raises(SSRFError):
        validate_url_ssrf("http://224.0.0.1/", resolve_dns=False)
    with pytest.raises(SSRFError):
        validate_url_ssrf("http://240.0.0.1/", resolve_dns=False)

    assert sanitize_filename("../../etc/passwd") == "etc_passwd"


def test_downloader_blocks_ssrf_redirect_and_unsupported_mime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://help.sap.com/redirect":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:8080/internal"})
        return httpx.Response(200, content=b"MZ\x90\x00", headers={"Content-Type": "application/octet-stream"})

    client = httpx.Client(transport=httpx.MockTransport(redirect_handler))
    downloader = DocumentDownloader(client=client, sleep_fn=lambda _: None)

    with pytest.raises(SSRFError):
        downloader.download("https://help.sap.com/redirect")

    with pytest.raises(DownloadError, match="Unsupported"):
        downloader.download("https://help.sap.com/malware.exe")


def test_api_key_auth_enforced_when_configured(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core import config as cfg_mod
    from app.db.session import get_db
    from app.main import create_app

    cfg_mod.get_settings.cache_clear()
    monkeypatch.setenv("API_KEY", "test-secret-key")
    try:
        app = create_app()
        app.dependency_overrides[get_db] = lambda: db_session
        client = TestClient(app)

        unauth = client.post(
            "/api/v1/sources",
            json={"name": "Auth Test", "base_url": "https://help.sap.com/docs", "sap_product_category": "btp"},
        )
        assert unauth.status_code == 401

        authed = client.post(
            "/api/v1/sources",
            headers={"X-API-Key": "test-secret-key"},
            json={"name": "Auth Test", "base_url": "https://help.sap.com/docs", "sap_product_category": "btp"},
        )
        assert authed.status_code == 201
    finally:
        monkeypatch.delenv("API_KEY", raising=False)
        cfg_mod.get_settings.cache_clear()


def test_end_to_end_mock_documentation_site_workflow(
    db_session: Session,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E2E: index + sitemap + HTML + PDF + duplicate + updated version with real DB & storage."""
    from sqlalchemy import select
    from app.models.ingestion import DiscoveredUrl, Document, DocumentVersion

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    pdf_bytes = _make_minimal_pdf_bytes("SAP Basis Admin PDF")
    guide_state = {"html": "<html><head><title>S/4HANA Guide</title></head><body><h1>Step 1</h1><p>Initial</p></body></html>"}

    def site_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if u.endswith("/sitemap.xml"):
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                "<url><loc>https://help.sap.com/docs/basis.pdf</loc></url>"
                "</urlset>"
            )
            return httpx.Response(200, content=xml.encode(), headers={"Content-Type": "application/xml"})
        if u == "https://help.sap.com/docs/":
            html = (
                '<html><head><title>Index</title></head><body>'
                '<a href="/docs/s4-guide">Guide</a>'
                '<a href="/docs/s4-guide?utm_source=nav">Duplicate Guide</a>'
                "</body></html>"
            )
            return httpx.Response(200, text=html, headers={"Content-Type": "text/html"})
        if request.url.path == "/docs/s4-guide":
            return httpx.Response(200, text=guide_state["html"], headers={"Content-Type": "text/html"})
        if request.url.path == "/docs/basis.pdf":
            return httpx.Response(200, content=pdf_bytes, headers={"Content-Type": "application/pdf"})
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(site_handler))
    source = Source(
        id=uuid.uuid4(),
        name="Mock SAP Site",
        sap_product_category=SapProductCategory.S4HANA.value,
        base_url="https://help.sap.com/docs/",
        allowed_domains=["help.sap.com"],
        max_depth=1,
        max_pages=20,
    )
    db_session.add(source)
    db_session.commit()

    # 1. Discover URLs
    discovery = DiscoveryEngine(settings=Settings(CRAWL_DELAY_SECONDS=0.0), client=mock_client, sleep_fn=lambda _: None)
    links = discovery.discover(source.base_url, allowed_domains=source.allowed_domains, max_depth=1, max_pages=20)
    for link in links:
        db_session.add(
            DiscoveredUrl(
                source_id=source.id,
                url=link.url,
                normalized_url=link.normalized_url,
                depth=link.depth,
                discovery_method=link.discovery_method,
            )
        )
    db_session.commit()
    discovered_rows = db_session.scalars(select(DiscoveredUrl).where(DiscoveredUrl.source_id == source.id)).all()
    assert {r.normalized_url for r in discovered_rows} == {
        "https://help.sap.com/docs",
        "https://help.sap.com/docs/s4-guide",
        "https://help.sap.com/docs/basis.pdf",
    }

    # 2. Ingest HTML + PDF
    storage = LocalStorageBackend(root_path=tmp_path / "e2e_storage")
    pipeline = IngestionPipelineService(
        db=db_session,
        storage=storage,
        downloader=DocumentDownloader(client=mock_client, sleep_fn=lambda _: None),
    )
    for row in discovered_rows:
        out = pipeline.ingest_url(source=source, url=row.url, discovered_url=row)
        assert out.outcome == JobOutcome.SUCCEEDED.value

    # 3. Duplicate URL -> skipped
    dup_out = pipeline.ingest_url(source=source, url="https://help.sap.com/docs/s4-guide?utm_source=nav")
    assert dup_out.is_duplicate is True
    assert dup_out.version_number == 1

    # 4. Updated HTML -> v2 preserved alongside v1
    guide_state["html"] = "<html><head><title>S/4HANA Guide</title></head><body><h1>Step 1</h1><p>Updated v2</p></body></html>"
    upd_out = pipeline.ingest_url(source=source, url="https://help.sap.com/docs/s4-guide")
    assert upd_out.version_number == 2

    versions = db_session.scalars(
        select(DocumentVersion).where(DocumentVersion.document_id == upd_out.document_id).order_by(DocumentVersion.version_number)
    ).all()
    assert len(versions) == 2
    assert storage.exists(versions[0].raw_storage_key)
    assert storage.exists(versions[1].raw_storage_key)
    doc = db_session.get(Document, upd_out.document_id)
    assert doc is not None and doc.current_version_id == versions[1].id


def test_discovery_follows_safe_sitemap_redirect_and_blocks_ssrf_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\nSitemap: https://help.sap.com/evil-sm.xml\n")
        if request.url.path == "/sitemap.xml":
            return httpx.Response(302, headers={"Location": "https://help.sap.com/sitemaps/main.xml"})
        if request.url.path == "/sitemaps/main.xml":
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                "<url><loc>https://help.sap.com/docs/from-redirect</loc></url>"
                "</urlset>"
            )
            return httpx.Response(200, content=xml.encode(), headers={"Content-Type": "application/xml"})
        if request.url.path == "/evil-sm.xml":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1/secret.xml"})
        if request.url.path == "/docs/":
            return httpx.Response(200, text="<html><body><p>No links</p></body></html>", headers={"Content-Type": "text/html"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    engine = DiscoveryEngine(settings=Settings(CRAWL_DELAY_SECONDS=0.0), client=client, sleep_fn=lambda _: None)
    report = engine.discover_with_report("https://help.sap.com/docs/", allowed_domains=["help.sap.com"])
    norms = {link.normalized_url for link in report.links}
    assert "https://help.sap.com/docs/from-redirect" in norms
    assert any("SSRF policy" in w for w in report.warnings)


def test_discovery_reports_robots_disallow_and_spa_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    def robots_disallow_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        return httpx.Response(200, text="<html><body><a href='/docs/a'>A</a></body></html>")

    client1 = httpx.Client(transport=httpx.MockTransport(robots_disallow_handler))
    engine1 = DiscoveryEngine(settings=Settings(CRAWL_DELAY_SECONDS=0.0), client=client1, sleep_fn=lambda _: None)
    rep1 = engine1.discover_with_report("https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE", allowed_domains=["help.sap.com"])
    assert rep1.links == []
    assert rep1.rejection_reasons.get("blocked_robots", 0) >= 1
    assert any("robots.txt" in w for w in rep1.warnings)

    def spa_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.url.path == "/docs/spa":
            return httpx.Response(
                200,
                text='<html><head><script type="module" src="/assets/index.js"></script></head><body></body></html>',
                headers={"Content-Type": "text/html"},
            )
        return httpx.Response(404)

    client2 = httpx.Client(transport=httpx.MockTransport(spa_handler))
    engine2 = DiscoveryEngine(settings=Settings(CRAWL_DELAY_SECONDS=0.0), client=client2, sleep_fn=lambda _: None)
    rep2 = engine2.discover_with_report("https://help.sap.com/docs/spa", allowed_domains=["help.sap.com"])
    assert rep2.spa_detected is True
    assert any("SPA" in w for w in rep2.warnings)


def test_discover_source_task_records_diagnostics_and_persists_urls(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.enums import JobStage, JobStatus, JobType
    from app.models.ingestion import DiscoveredUrl
    from app.services.discovery import DiscoveredLink, DiscoveryReport
    from app.worker import tasks as worker_tasks

    source = Source(
        id=uuid.uuid4(),
        name="SAP S/4HANA Docs",
        sap_product_category=SapProductCategory.S4HANA.value,
        base_url="https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE",
        allowed_domains=["help.sap.com"],
    )
    job_blocked = ProcessingJob(
        id=uuid.uuid4(),
        job_type=JobType.DISCOVER_SOURCE.value,
        status=JobStatus.QUEUED.value,
        current_stage=JobStage.PENDING.value,
        payload_json={"source_id": str(source.id)},
    )
    db_session.add_all([source, job_blocked])
    db_session.commit()

    class _NoCloseSession:
        def __init__(self, inner: Session) -> None:
            self._inner = inner

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

        def close(self) -> None:
            pass

    monkeypatch.setattr(worker_tasks, "SessionLocal", lambda: _NoCloseSession(db_session))
    monkeypatch.setattr(
        worker_tasks.DiscoveryEngine,
        "discover_with_report",
        lambda *_a, **_kw: DiscoveryReport(
            links=[],
            candidate_count=1,
            accepted_count=0,
            rejected_count=1,
            rejection_reasons={"blocked_robots": 1},
            warnings=["Seed URL disallowed by robots.txt."],
        ),
    )

    res_blocked = worker_tasks.discover_source_task.run(str(job_blocked.id))
    assert res_blocked["status"] == "failed"
    assert res_blocked["error_code"] == "BLOCKED_BY_ROBOTS_TXT"
    db_session.refresh(job_blocked)
    assert job_blocked.status == JobStatus.FAILED.value
    assert job_blocked.outcome == JobOutcome.BLOCKED_ROBOTS.value

    # Now simulate successful discovery and verify DiscoveredUrl persistence
    job_ok = ProcessingJob(
        id=uuid.uuid4(),
        job_type=JobType.DISCOVER_SOURCE.value,
        status=JobStatus.QUEUED.value,
        current_stage=JobStage.PENDING.value,
        payload_json={"source_id": str(source.id)},
    )
    db_session.add(job_ok)
    db_session.commit()

    monkeypatch.setattr(
        worker_tasks.DiscoveryEngine,
        "discover_with_report",
        lambda *_a, **_kw: DiscoveryReport(
            links=[
                DiscoveredLink(
                    url="https://help.sap.com/docs/s4/page1",
                    normalized_url="https://help.sap.com/docs/s4/page1",
                    depth=1,
                    discovered_from_url="https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE",
                    discovery_method="link",
                )
            ],
            candidate_count=1,
            accepted_count=1,
            rejected_count=0,
        ),
    )
    res_ok = worker_tasks.discover_source_task.run(str(job_ok.id))
    assert res_ok["status"] == "completed"
    assert res_ok["new_urls"] == 1
    persisted = db_session.query(DiscoveredUrl).filter_by(source_id=source.id).all()
    assert len(persisted) == 1
    assert persisted[0].normalized_url == "https://help.sap.com/docs/s4/page1"


def test_robots_disallowed_sitemap_and_nested_sitemap_never_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    # Case A: Disallow: / -> neither /sitemap.xml nor seed page is ever requested
    requested_a: list[str] = []

    def handler_a(request: httpx.Request) -> httpx.Response:
        requested_a.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        return httpx.Response(200, text="should not be fetched")

    client_a = httpx.Client(transport=httpx.MockTransport(handler_a))
    engine_a = DiscoveryEngine(settings=Settings(CRAWL_DELAY_SECONDS=0.0), client=client_a, sleep_fn=lambda _: None)
    rep_a = engine_a.discover_with_report("https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE", allowed_domains=["help.sap.com"])
    assert rep_a.links == []
    assert requested_a == ["/robots.txt"]
    assert "/sitemap.xml" not in requested_a

    # Case B: Nested sitemap disallowed in robots.txt -> never requested
    requested_b: list[str] = []

    def handler_b(request: httpx.Request) -> httpx.Response:
        requested_b.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\nDisallow: /sitemaps/private.xml\n")
        if request.url.path == "/sitemap.xml":
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                "<sitemap><loc>https://help.sap.com/sitemaps/private.xml</loc></sitemap>"
                "</sitemapindex>"
            )
            return httpx.Response(200, content=xml.encode(), headers={"Content-Type": "application/xml"})
        if request.url.path == "/docs/":
            return httpx.Response(200, text="<html><body><a href='/docs/ok'>OK</a></body></html>", headers={"Content-Type": "text/html"})
        return httpx.Response(404)

    client_b = httpx.Client(transport=httpx.MockTransport(handler_b))
    engine_b = DiscoveryEngine(settings=Settings(CRAWL_DELAY_SECONDS=0.0), client=client_b, sleep_fn=lambda _: None)
    rep_b = engine_b.discover_with_report("https://help.sap.com/docs/", allowed_domains=["help.sap.com"])
    assert "/sitemaps/private.xml" not in requested_b
    assert rep_b.rejection_reasons.get("blocked_robots", 0) >= 1


def test_redirect_to_disallowed_robots_or_private_ip_never_fetched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\nDisallow: /restricted/\n")
        if request.url.path == "/sitemap.xml":
            return httpx.Response(302, headers={"Location": "https://help.sap.com/restricted/sitemap.xml"})
        if request.url.path == "/docs/":
            return httpx.Response(200, text="<html><body><p>Empty</p></body></html>", headers={"Content-Type": "text/html"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    engine = DiscoveryEngine(settings=Settings(CRAWL_DELAY_SECONDS=0.0), client=client, sleep_fn=lambda _: None)
    rep = engine.discover_with_report("https://help.sap.com/docs/", allowed_domains=["help.sap.com"])
    assert "https://help.sap.com/restricted/sitemap.xml" not in requested
    assert rep.rejection_reasons.get("blocked_robots", 0) >= 1


def test_pinned_dns_backend_preserves_hostname_and_blocks_disallowed_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpcore
    from app.services.security import PinnedDNSBackend

    called_hosts: list[str] = []

    def fake_super_connect(self, host, port, **_kwargs):
        called_hosts.append(host)
        return MagicMock()

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", fake_super_connect)

    backend = PinnedDNSBackend({"help.sap.com": "93.184.216.34", "evil.test": "127.0.0.1"})
    backend.connect_tcp("help.sap.com", 443)
    assert called_hosts == ["93.184.216.34"]

    with pytest.raises(SSRFError):
        backend.connect_tcp("evil.test", 443)


def test_rfc9309_robots_ruleset_longest_match_forward_and_reverse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.robots import RobotsPolicyChecker, _RFC9309RobotsRuleset

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    forward_txt = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /sitemaps/private.xml\n"
        "Disallow: /restricted/\n"
    )
    reverse_txt = (
        "User-agent: *\n"
        "Disallow: /sitemaps/private.xml\n"
        "Disallow: /restricted/\n"
        "Allow: /\n"
    )

    for rules_input in (forward_txt, forward_txt.splitlines(), reverse_txt, reverse_txt.splitlines()):
        ruleset = _RFC9309RobotsRuleset(rules_input)
        assert ruleset.can_fetch("UniversalSAPDocScraper/2.0", "https://help.sap.com/sitemaps/private.xml") is False
        assert ruleset.can_fetch("UniversalSAPDocScraper/2.0", "https://help.sap.com/restricted/sitemap.xml") is False
        assert ruleset.can_fetch("UniversalSAPDocScraper/2.0", "https://help.sap.com/docs/ok") is True

    # Production RobotsPolicyChecker path via HTTP robots.txt
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, text=forward_txt)
        )
    )
    checker = RobotsPolicyChecker(client=client)
    assert checker.is_allowed("https://help.sap.com/sitemaps/private.xml") is False
    assert checker.is_allowed("https://help.sap.com/restricted/sitemap.xml") is False
    assert checker.is_allowed("https://help.sap.com/docs/ok") is True

