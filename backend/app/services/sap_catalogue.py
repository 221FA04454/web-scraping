"""Idempotent seeding and deduplication for Sprint 1 SAP catalogue and source registry."""

from dataclasses import dataclass
import uuid

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.enums import AcquisitionMethod, SapProductCategory, SourceAccessStatus, SourceType
from app.models.ingestion import DiscoveredUrl, Document, Source, SourceRelease, SourceTopic
from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic
from app.services.security import normalize_url

OFFICIAL_S4_HELP_URL = "https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE"
OFFICIAL_BRIM_HELP_URL = "https://help.sap.com/docs/SAP_BRIM"
LEGACY_PLACEHOLDER_UPLOAD_NAME = "SAP S/4HANA 2023 — Official Package / User Upload"
LEGACY_DUPLICATE_HELP_NAME = "SAP Help Portal — SAP S/4HANA 2023"

INITIAL_SAP_PRODUCTS: list[dict[str, object]] = [
    {"code": "s4hana", "name": "SAP S/4HANA", "description": "Intelligent ERP suite on SAP HANA."},
    {"code": "brim", "name": "SAP BRIM", "description": "SAP Billing and Revenue Innovation Management."},
    {"code": "ecc", "name": "SAP ECC", "description": "SAP ERP Central Component."},
    {"code": "btp", "name": "SAP BTP", "description": "SAP Business Technology Platform."},
    {"code": "abap", "name": "SAP ABAP", "description": "ABAP Platform and language documentation."},
    {"code": "fiori", "name": "SAP Fiori", "description": "SAP Fiori UX, Launchpad, and UI5 apps."},
    {"code": "hana", "name": "SAP HANA", "description": "SAP HANA in-memory database platform."},
    {"code": "bw4hana", "name": "SAP BW/4HANA", "description": "Data warehousing on SAP HANA."},
    {"code": "successfactors", "name": "SAP SuccessFactors", "description": "Cloud HCM suite."},
    {"code": "ariba", "name": "SAP Ariba", "description": "Procurement and supply chain network."},
    {"code": "datasphere", "name": "SAP Datasphere", "description": "Business data fabric and analytics."},
]

INITIAL_S4HANA_TOPICS: list[dict[str, object]] = [
    {
        "code": "FI",
        "name": "Finance",
        "description": "Financial Accounting (FI) core processes.",
        "sort_order": 1,
        "subtopics": [
            ("FI_GL", "General Ledger"),
            ("FI_AP", "Accounts Payable"),
            ("FI_AR", "Accounts Receivable"),
            ("FI_AA", "Asset Accounting"),
            ("FI_BL", "Bank Accounting"),
            ("FI_FC", "Financial Closing"),
        ],
    },
    {
        "code": "MM",
        "name": "Materials Management",
        "description": "Procurement, inventory, and invoice verification (MM).",
        "sort_order": 2,
        "subtopics": [
            ("MM_PUR", "Purchasing"),
            ("MM_PO", "Purchase Orders"),
            ("MM_GR", "Goods Receipt"),
            ("MM_IM", "Inventory Management"),
            ("MM_IV", "Invoice Verification"),
            ("MM_MV", "Material Valuation"),
        ],
    },
    {
        "code": "PP",
        "name": "Production Planning",
        "description": "Manufacturing, MRP, and capacity planning (PP).",
        "sort_order": 3,
        "subtopics": [
            ("PP_DM", "Demand Management"),
            ("PP_MRP", "Material Requirements Planning"),
            ("PP_PO", "Production Orders"),
            ("PP_CP", "Capacity Planning"),
            ("PP_PE", "Production Execution"),
            ("PP_PS", "Production Scheduling"),
        ],
    },
]

INITIAL_BRIM_TOPICS: list[dict[str, object]] = [
    {
        "code": "BRIM_FICA",
        "name": "FI-CA — Contract Accounts Receivable and Payable",
        "description": "High-volume subledger accounting for subscription and billing industries.",
        "sort_order": 1,
        "subtopics": [
            ("BRIM_FICA_CA", "Contract Account & Business Partner"),
            ("BRIM_FICA_POST", "Contract Accounting Document Posting"),
            ("BRIM_FICA_PAY", "Payment Run & Incoming Payments"),
            ("BRIM_FICA_DUN", "Dunning & Collections"),
            ("BRIM_FICA_GL", "General Ledger Transfer (FPG1)"),
        ],
    },
    {
        "code": "BRIM_SOM",
        "name": "SOM — Subscription Order Management",
        "description": "Subscription order capture, contracts, and order distribution.",
        "sort_order": 2,
        "subtopics": [
            ("BRIM_SOM_SO", "Subscription Orders & Contracts"),
            ("BRIM_SOM_PC", "Subscription Product & Rate Plan"),
            ("BRIM_SOM_CHG", "Contract Change Processes"),
            ("BRIM_SOM_OD", "Order Distribution Infrastructure (ODI)"),
        ],
    },
    {
        "code": "BRIM_CC",
        "name": "Convergent Charging",
        "description": "Real-time rating, charging, and consumption item processing.",
        "sort_order": 3,
        "subtopics": [
            ("BRIM_CC_CP", "Charge Plans & Logic"),
            ("BRIM_CC_RT", "Rating & Charging Execution"),
            ("BRIM_CC_BIT", "Billable Items (BIT) Generation"),
            ("BRIM_CC_CIT", "Consumption Items (CIT)"),
        ],
    },
    {
        "code": "BRIM_CI",
        "name": "Convergent Invoicing",
        "description": "Aggregation of billable items, billing, and customer invoicing.",
        "sort_order": 4,
        "subtopics": [
            ("BRIM_CI_BIT", "Billable Item Management"),
            ("BRIM_CI_BILL", "Billing Processes"),
            ("BRIM_CI_INV", "Invoicing & Invoice Printing"),
            ("BRIM_CI_REV", "Revenue Recognition & Rerating"),
        ],
    },
    {
        "code": "BRIM_TCODE",
        "name": "BRIM T-Code Reference",
        "description": "Transaction code reference across FI-CA, CI, and SOM.",
        "sort_order": 5,
        "subtopics": [
            ("BRIM_TCODE_FICA", "FI-CA T-Codes (FPE1, FPL9, FPY1, FPVA, FPG1)"),
            ("BRIM_TCODE_CI", "Convergent Invoicing T-Codes (FKKBIXBIT_MON, FKKINV_M)"),
            ("BRIM_TCODE_SOM", "SOM & ODI T-Codes (CRMD_ORDER, FKK_ORD_MON)"),
        ],
    },
]


@dataclass(frozen=True, slots=True)
class SeedSummary:
    """Counts of SAP catalogue records after idempotent seeding."""

    products_total: int
    releases_total: int
    main_topics_total: int
    subtopics_total: int
    sap_sources_total: int


def _cleanup_placeholder_upload_source(db: Session) -> None:
    """Safely remove or deactivate the legacy placeholder user-upload Source record."""
    placeholders = db.scalars(
        select(Source).where(
            Source.name == LEGACY_PLACEHOLDER_UPLOAD_NAME,
            Source.acquisition_method == AcquisitionMethod.USER_UPLOAD.value,
            Source.base_url.is_(None),
        )
    ).all()
    for ph in placeholders:
        doc_count = db.scalar(select(func.count(Document.id)).where(Document.source_id == ph.id)) or 0
        url_count = (
            db.scalar(select(func.count(DiscoveredUrl.id)).where(DiscoveredUrl.source_id == ph.id))
            or 0
        )
        if doc_count == 0 and url_count == 0:
            db.delete(ph)
        else:
            ph.is_active = False
            ph.product_id = None
    db.flush()


def _resolve_and_dedupe_official_source(db: Session) -> Source | None:
    """Find all matching S/4HANA Help Portal sources, keep canonical (with history), merge & remove dups."""
    norm_target = normalize_url(OFFICIAL_S4_HELP_URL)
    all_sources = list(db.scalars(select(Source).order_by(Source.created_at.asc())).all())
    matching: list[Source] = []
    for src in all_sources:
        if src.base_url and normalize_url(src.base_url) == norm_target:
            matching.append(src)
        elif src.name == LEGACY_DUPLICATE_HELP_NAME:
            matching.append(src)

    if not matching:
        return None

    # Prefer the existing source that has crawl/diagnostic history or earliest creation
    def _rank(s: Source) -> tuple[int, int, str]:
        has_history = 1 if (s.last_crawled_at is not None or s.last_error is not None) else 0
        is_original_name = 1 if s.name != LEGACY_DUPLICATE_HELP_NAME else 0
        return (-has_history, -is_original_name, s.created_at.isoformat() if s.created_at else "")

    matching.sort(key=_rank)
    canonical = matching[0]

    for dup in matching[1:]:
        # Migrate Documents if any
        dup_docs = db.scalars(select(Document).where(Document.source_id == dup.id)).all()
        for doc in dup_docs:
            conflict = db.scalar(
                select(Document.id).where(
                    Document.source_id == canonical.id,
                    Document.canonical_url == doc.canonical_url,
                )
            )
            if conflict is None:
                doc.source_id = canonical.id

        # Migrate DiscoveredUrls if any
        dup_urls = db.scalars(select(DiscoveredUrl).where(DiscoveredUrl.source_id == dup.id)).all()
        for d_url in dup_urls:
            conflict = db.scalar(
                select(DiscoveredUrl.id).where(
                    DiscoveredUrl.source_id == canonical.id,
                    DiscoveredUrl.normalized_url == d_url.normalized_url,
                )
            )
            if conflict is None:
                d_url.source_id = canonical.id
            else:
                db.delete(d_url)

        # Merge SourceRelease & SourceTopic links
        for rl in list(dup.release_links):
            exists_rl = db.scalar(
                select(SourceRelease.id).where(
                    SourceRelease.source_id == canonical.id,
                    SourceRelease.release_id == rl.release_id,
                )
            )
            if exists_rl is None:
                db.execute(
                    update(SourceRelease)
                    .where(SourceRelease.id == rl.id)
                    .values(source_id=canonical.id)
                )
        for tl in list(dup.topic_links):
            exists_tl = db.scalar(
                select(SourceTopic.id).where(
                    SourceTopic.source_id == canonical.id,
                    SourceTopic.topic_id == tl.topic_id,
                )
            )
            if exists_tl is None:
                db.execute(
                    update(SourceTopic)
                    .where(SourceTopic.id == tl.id)
                    .values(source_id=canonical.id)
                )

        db.flush()
        remaining_docs = db.scalar(select(func.count(Document.id)).where(Document.source_id == dup.id)) or 0
        if remaining_docs == 0:
            db.delete(dup)
        else:
            dup.is_active = False
            dup.product_id = None

    db.flush()
    return canonical


def ensure_sap_catalogue_seeded(db: Session) -> SeedSummary:
    """Idempotently seed SAP products, S/4HANA 2023 release, FI/MM/PP topics, and canonical source."""
    # 1. Products
    existing_products = {p.code: p for p in db.scalars(select(SapProduct)).all()}
    for item in INITIAL_SAP_PRODUCTS:
        code = str(item["code"])
        if code not in existing_products:
            prod = SapProduct(
                id=uuid.uuid4(),
                code=code,
                name=str(item["name"]),
                description=str(item["description"]),
                is_active=True,
            )
            db.add(prod)
            existing_products[code] = prod
    db.flush()

    # 2. Release: SAP S/4HANA 2023
    s4_product = existing_products["s4hana"]
    rel_2023 = db.scalar(
        select(SapRelease).where(
            SapRelease.product_id == s4_product.id,
            SapRelease.code == "2023",
        )
    )
    if rel_2023 is None:
        rel_2023 = SapRelease(
            id=uuid.uuid4(),
            product_id=s4_product.id,
            code="2023",
            name="SAP S/4HANA 2023",
            release_year=2023,
            is_default=True,
            is_active=True,
        )
        db.add(rel_2023)
        db.flush()

    # 3. Topics & Subtopics for SAP S/4HANA 2023
    existing_topics = {t.code: t for t in db.scalars(select(SapTopic)).all()}
    parent_topics: list[SapTopic] = []
    for t_item in INITIAL_S4HANA_TOPICS:
        t_code = str(t_item["code"])
        parent = existing_topics.get(t_code)
        if parent is None:
            parent = SapTopic(
                id=uuid.uuid4(),
                product_id=s4_product.id,
                release_id=rel_2023.id,
                code=t_code,
                name=str(t_item["name"]),
                topic_type="topic",
                sort_order=int(t_item["sort_order"]),
                description=str(t_item["description"]),
                is_active=True,
            )
            db.add(parent)
            db.flush()
            existing_topics[t_code] = parent
        parent_topics.append(parent)

        for idx, (sub_code, sub_name) in enumerate(t_item["subtopics"], start=1):  # type: ignore[arg-type]
            if sub_code not in existing_topics:
                sub = SapTopic(
                    id=uuid.uuid4(),
                    parent_topic_id=parent.id,
                    product_id=s4_product.id,
                    release_id=rel_2023.id,
                    code=sub_code,
                    name=sub_name,
                    topic_type="subtopic",
                    sort_order=idx,
                    is_active=True,
                )
                db.add(sub)
                existing_topics[sub_code] = sub
    db.flush()

    # 4. Cleanup placeholder user-upload source and deduplicate official SAP Help Portal source
    _cleanup_placeholder_upload_source(db)
    src = _resolve_and_dedupe_official_source(db)

    if src is None:
        src = Source(
            id=uuid.uuid4(),
            name=LEGACY_DUPLICATE_HELP_NAME,
            source_type=SourceType.URL.value,
            sap_product_category=SapProductCategory.S4HANA.value,
            product_id=s4_product.id,
            base_url=OFFICIAL_S4_HELP_URL,
            description="Official SAP Help Portal (robots.txt currently disallows automated web crawling).",
            is_active=True,
            respect_robots_txt=True,
            acquisition_method=AcquisitionMethod.WEB_CRAWL.value,
            access_status=SourceAccessStatus.RESTRICTED_ROBOTS.value,
            allowed_domains=["help.sap.com"],
        )
        db.add(src)
        db.flush()
    else:
        src.product_id = s4_product.id
        src.sap_product_category = SapProductCategory.S4HANA.value
        src.acquisition_method = AcquisitionMethod.WEB_CRAWL.value
        src.respect_robots_txt = True
        src.access_status = SourceAccessStatus.RESTRICTED_ROBOTS.value
        src.is_active = True
        if not src.allowed_domains:
            src.allowed_domains = ["help.sap.com"]
        db.flush()

    # Idempotently associate release & topics
    if (
        db.scalar(
            select(SourceRelease.id).where(
                SourceRelease.source_id == src.id,
                SourceRelease.release_id == rel_2023.id,
            )
        )
        is None
    ):
        db.add(SourceRelease(id=uuid.uuid4(), source_id=src.id, release_id=rel_2023.id))

    for p_topic in parent_topics:
        if (
            db.scalar(
                select(SourceTopic.id).where(
                    SourceTopic.source_id == src.id,
                    SourceTopic.topic_id == p_topic.id,
                )
            )
            is None
        ):
            db.add(SourceTopic(id=uuid.uuid4(), source_id=src.id, topic_id=p_topic.id))

    # 5. Seed SAP BRIM (S/4HANA 2023) release, topics, and official source registry entry
    brim_product = existing_products["brim"]
    brim_rel = db.scalar(
        select(SapRelease).where(
            SapRelease.product_id == brim_product.id,
            SapRelease.code == "2023",
        )
    )
    if brim_rel is None:
        brim_rel = SapRelease(
            id=uuid.uuid4(),
            product_id=brim_product.id,
            code="2023",
            name="SAP S/4HANA 2023 (BRIM)",
            release_year=2023,
            is_default=True,
            is_active=True,
        )
        db.add(brim_rel)
        db.flush()

    brim_parents: list[SapTopic] = []
    for t_item in INITIAL_BRIM_TOPICS:
        t_code = str(t_item["code"])
        parent = existing_topics.get(t_code)
        if parent is None:
            parent = SapTopic(
                id=uuid.uuid4(),
                product_id=brim_product.id,
                release_id=brim_rel.id,
                code=t_code,
                name=str(t_item["name"]),
                topic_type="topic",
                sort_order=int(t_item["sort_order"]),
                description=str(t_item["description"]),
                is_active=True,
            )
            db.add(parent)
            db.flush()
            existing_topics[t_code] = parent
        brim_parents.append(parent)

        for idx, (sub_code, sub_name) in enumerate(t_item["subtopics"], start=1):  # type: ignore[arg-type]
            if sub_code not in existing_topics:
                sub = SapTopic(
                    id=uuid.uuid4(),
                    parent_topic_id=parent.id,
                    product_id=brim_product.id,
                    release_id=brim_rel.id,
                    code=sub_code,
                    name=sub_name,
                    topic_type="subtopic",
                    sort_order=idx,
                    is_active=True,
                )
                db.add(sub)
                existing_topics[sub_code] = sub
    db.flush()

    brim_src = db.scalar(select(Source).where(Source.base_url == OFFICIAL_BRIM_HELP_URL))
    if brim_src is None:
        brim_src = Source(
            id=uuid.uuid4(),
            name="SAP Help Portal — SAP BRIM (2023)",
            source_type=SourceType.URL.value,
            sap_product_category=SapProductCategory.BRIM.value,
            product_id=brim_product.id,
            base_url=OFFICIAL_BRIM_HELP_URL,
            description="Official SAP BRIM documentation portal (robots.txt restricts automated crawling).",
            is_active=True,
            respect_robots_txt=True,
            acquisition_method=AcquisitionMethod.WEB_CRAWL.value,
            access_status=SourceAccessStatus.RESTRICTED_ROBOTS.value,
            allowed_domains=["help.sap.com"],
        )
        db.add(brim_src)
        db.flush()

    if (
        db.scalar(
            select(SourceRelease.id).where(
                SourceRelease.source_id == brim_src.id,
                SourceRelease.release_id == brim_rel.id,
            )
        )
        is None
    ):
        db.add(SourceRelease(id=uuid.uuid4(), source_id=brim_src.id, release_id=brim_rel.id))

    for bp in brim_parents:
        if (
            db.scalar(
                select(SourceTopic.id).where(
                    SourceTopic.source_id == brim_src.id,
                    SourceTopic.topic_id == bp.id,
                )
            )
            is None
        ):
            db.add(SourceTopic(id=uuid.uuid4(), source_id=brim_src.id, topic_id=bp.id))

    db.commit()

    return SeedSummary(
        products_total=int(db.scalar(select(func.count(SapProduct.id))) or 0),
        releases_total=int(db.scalar(select(func.count(SapRelease.id))) or 0),
        main_topics_total=int(
            db.scalar(select(func.count(SapTopic.id)).where(SapTopic.topic_type == "topic")) or 0
        ),
        subtopics_total=int(
            db.scalar(select(func.count(SapTopic.id)).where(SapTopic.topic_type == "subtopic")) or 0
        ),
        sap_sources_total=int(
            db.scalar(
                select(func.count(Source.id)).where(
                    Source.product_id.is_not(None),
                    Source.is_active.is_(True),
                )
            )
            or 0
        ),
    )
