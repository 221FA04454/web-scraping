"""Sprint 1 & 1.1 automated tests: SAP catalogue seeding, CLI, idempotency, and APIs."""

import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.enums import AcquisitionMethod, SourceAccessStatus, SourceType
from app.models.ingestion import Source
from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic
from app.services.sap_catalogue import OFFICIAL_S4_HELP_URL, ensure_sap_catalogue_seeded


def test_catalogue_seeding_products_releases_topics_and_sources(db_session: Session) -> None:
    summary = ensure_sap_catalogue_seeded(db_session)
    assert summary.products_total == 11
    assert summary.releases_total == 2
    assert summary.main_topics_total == 8
    assert summary.subtopics_total == 38
    assert summary.sap_sources_total == 2

    products = db_session.scalars(select(SapProduct)).all()
    assert {p.code for p in products} == {
        "s4hana",
        "brim",
        "ecc",
        "btp",
        "abap",
        "fiori",
        "hana",
        "bw4hana",
        "successfactors",
        "ariba",
        "datasphere",
    }

    s4 = db_session.scalar(select(SapProduct).where(SapProduct.code == "s4hana"))
    assert s4 is not None
    assert len(s4.releases) == 1
    assert s4.releases[0].code == "2023"

    # Products without registered releases have empty release list
    ecc = db_session.scalar(select(SapProduct).where(SapProduct.code == "ecc"))
    assert ecc is not None and ecc.releases == []

    # Topics FI, MM, PP each have 6 subtopics
    for code in ("FI", "MM", "PP"):
        topic = db_session.scalar(select(SapTopic).where(SapTopic.code == code))
        assert topic is not None
        assert len(topic.child_topics) == 6

    # Official SAP Help Portal source is marked restricted_robots with respect_robots_txt=True
    help_src = db_session.scalar(select(Source).where(Source.base_url == OFFICIAL_S4_HELP_URL))
    assert help_src is not None
    assert help_src.product_id == s4.id
    assert help_src.respect_robots_txt is True
    assert help_src.access_status == SourceAccessStatus.RESTRICTED_ROBOTS.value
    assert help_src.acquisition_method == AcquisitionMethod.WEB_CRAWL.value
    assert len(help_src.release_links) == 1
    assert len(help_src.topic_links) == 3

    # Repeated seeding is idempotent (no duplicates)
    summary2 = ensure_sap_catalogue_seeded(db_session)
    assert summary2 == summary


def test_seeding_reuses_existing_phase2_sap_help_portal_source(db_session: Session) -> None:
    """If Phase 2 already registered help.sap.com, seeding associates it without duplicating."""
    existing = Source(
        id=uuid.uuid4(),
        name="SAP S/4HANA Documentation",
        source_type=SourceType.URL.value,
        sap_product_category="s4hana",
        base_url=OFFICIAL_S4_HELP_URL,
        is_active=True,
        respect_robots_txt=True,
    )
    db_session.add(existing)
    db_session.commit()

    summary = ensure_sap_catalogue_seeded(db_session)
    assert summary.sap_sources_total == 2
    total_sources = db_session.scalar(select(func.count(Source.id)))
    assert total_sources == 2

    db_session.refresh(existing)
    assert existing.product_id is not None
    assert existing.access_status == SourceAccessStatus.RESTRICTED_ROBOTS.value
    assert len(existing.release_links) == 1
    assert len(existing.topic_links) == 3


def test_seeding_deduplicates_and_removes_placeholder_preserving_phase2_history(
    db_session: Session,
) -> None:
    """Reproduce exact Sprint 1.2 live state (3 sources) and verify safe cleanup & preservation."""
    from datetime import UTC, datetime

    phase2_id = uuid.UUID("fa3835df-dbe5-4e3e-807a-f13c2122d47e")
    phase2_src = Source(
        id=phase2_id,
        name="SAP S/4HANA Documentation",
        source_type=SourceType.URL.value,
        sap_product_category="s4hana",
        base_url=OFFICIAL_S4_HELP_URL,
        is_active=True,
        respect_robots_txt=True,
        last_crawled_at=datetime.now(UTC),
        last_error="Seed URL disallowed by robots.txt.",
    )
    dup_src = Source(
        id=uuid.uuid4(),
        name="SAP Help Portal — SAP S/4HANA 2023",
        source_type=SourceType.URL.value,
        sap_product_category="s4hana",
        base_url=f"{OFFICIAL_S4_HELP_URL}/",
        is_active=True,
        respect_robots_txt=True,
    )
    placeholder_src = Source(
        id=uuid.uuid4(),
        name="SAP S/4HANA 2023 — Official Package / User Upload",
        source_type=SourceType.UPLOAD.value,
        sap_product_category="s4hana",
        base_url=None,
        acquisition_method=AcquisitionMethod.USER_UPLOAD.value,
        access_status=SourceAccessStatus.ACCESSIBLE.value,
        is_active=True,
    )
    db_session.add_all([phase2_src, dup_src, placeholder_src])
    db_session.commit()

    summary = ensure_sap_catalogue_seeded(db_session)
    assert summary.sap_sources_total == 2

    remaining = db_session.scalars(select(Source)).all()
    assert len(remaining) == 2
    s4_src = next(s for s in remaining if s.id == phase2_id)
    assert s4_src.last_error == "Seed URL disallowed by robots.txt."
    assert s4_src.access_status == SourceAccessStatus.RESTRICTED_ROBOTS.value
    assert s4_src.respect_robots_txt is True
    assert len(s4_src.release_links) == 1
    assert len(s4_src.topic_links) == 3

    # Running again is idempotent
    summary2 = ensure_sap_catalogue_seeded(db_session)
    assert summary2.sap_sources_total == 2


def test_cli_seed_rolls_back_on_failure(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.cli import seed_sap_catalogue as cli_seed

    rolled_back = {"called": False}
    closed = {"called": False}

    class _MockSession:
        def rollback(self) -> None:
            rolled_back["called"] = True

        def close(self) -> None:
            closed["called"] = True

    monkeypatch.setattr(cli_seed, "SessionLocal", lambda: _MockSession())

    def _boom(_db):
        raise RuntimeError("simulated DB failure")

    monkeypatch.setattr(cli_seed, "ensure_sap_catalogue_seeded", _boom)

    with pytest.raises(RuntimeError, match="simulated DB failure"):
        cli_seed.run_seed()

    assert rolled_back["called"] is True
    assert closed["called"] is True


def test_duplicate_product_release_and_topic_prevented(db_session: Session) -> None:
    ensure_sap_catalogue_seeded(db_session)

    db_session.add(SapProduct(id=uuid.uuid4(), code="s4hana", name="Duplicate S4"))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    s4 = db_session.scalar(select(SapProduct).where(SapProduct.code == "s4hana"))
    assert s4 is not None
    db_session.add(SapRelease(id=uuid.uuid4(), product_id=s4.id, code="2023", name="Dup 2023"))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    db_session.add(SapTopic(id=uuid.uuid4(), code="FI", name="Dup FI"))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_sprint1_catalogue_api_endpoints(db_session: Session) -> None:
    from app.db.session import get_db
    from app.main import create_app

    ensure_sap_catalogue_seeded(db_session)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)

    prods_resp = client.get("/api/v1/sap/products")
    assert prods_resp.status_code == 200
    prods = prods_resp.json()
    assert len(prods) == 11
    s4 = next(p for p in prods if p["code"] == "s4hana")

    dup_prod = client.post("/api/v1/sap/products", json={"code": "s4hana", "name": "Dup"})
    assert dup_prod.status_code == 409

    rels_resp = client.get(f"/api/v1/sap/products/{s4['id']}/releases")
    assert rels_resp.status_code == 200
    rels = rels_resp.json()
    assert len(rels) == 1
    assert rels[0]["code"] == "2023"
    rel_id = rels[0]["id"]

    topics_resp = client.get(
        f"/api/v1/sap/topics?product_id={s4['id']}&release_id={rel_id}&topic_type=topic"
    )
    assert topics_resp.status_code == 200
    topics = topics_resp.json()
    assert {t["code"] for t in topics} == {"FI", "MM", "PP"}

    fi_topic = next(t for t in topics if t["code"] == "FI")
    sub_resp = client.get(f"/api/v1/sap/topics/{fi_topic['id']}/subtopics")
    assert sub_resp.status_code == 200
    assert len(sub_resp.json()) == 6

    srcs_resp = client.get(f"/api/v1/sap/sources?product_id={s4['id']}&release_id={rel_id}")
    assert srcs_resp.status_code == 200
    srcs = srcs_resp.json()
    assert len(srcs) == 1
    restricted = srcs[0]
    assert restricted["access_status"] == "restricted_robots"
    assert "2023" in restricted["releases"]
    assert {"FI", "MM", "PP"}.issubset(set(restricted["topics"]))

    status_resp = client.get(f"/api/v1/sap/sources/{restricted['id']}/access-status")
    assert status_resp.status_code == 200
    assert status_resp.json()["respect_robots_txt"] is True
    assert "robots.txt" in status_resp.json()["restriction_note"]
