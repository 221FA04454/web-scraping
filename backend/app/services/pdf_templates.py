"""Built-in SAP documentation PDF templates and seeding helpers."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.artifact import PdfTemplate

DEFAULT_TEMPLATES: list[dict[str, object]] = [
    {
        "code": "sap_technical",
        "name": "SAP Technical Documentation",
        "description": "Structured technical architecture, API, and implementation reference.",
        "version": "1.0.0",
        "page_size": "A4",
        "margin_top_mm": 20.0,
        "margin_bottom_mm": 20.0,
        "margin_left_mm": 18.0,
        "margin_right_mm": 18.0,
        "accent_color": "#0F172A",
        "header_text": "Technical Documentation",
        "footer_text": "Universal SAP Documentation Archive",
        "is_system": True,
        "is_active": True,
        "config_json": {"show_cover": True, "show_toc": True, "section_numbering": True},
    },
    {
        "code": "sap_functional",
        "name": "SAP Functional Documentation",
        "description": "Business process, functional specification, and end-user workflow guide.",
        "version": "1.0.0",
        "page_size": "A4",
        "margin_top_mm": 20.0,
        "margin_bottom_mm": 20.0,
        "margin_left_mm": 18.0,
        "margin_right_mm": 18.0,
        "accent_color": "#1D4ED8",
        "header_text": "Functional Documentation",
        "footer_text": "Universal SAP Documentation Archive",
        "is_system": True,
        "is_active": True,
        "config_json": {"show_cover": True, "show_toc": True, "section_numbering": True},
    },
    {
        "code": "sap_configuration",
        "name": "SAP Configuration Guide",
        "description": "Step-by-step IMG/SPRO configuration, parameters, and customizing guide.",
        "version": "1.0.0",
        "page_size": "A4",
        "margin_top_mm": 20.0,
        "margin_bottom_mm": 20.0,
        "margin_left_mm": 18.0,
        "margin_right_mm": 18.0,
        "accent_color": "#0F766E",
        "header_text": "Configuration Guide",
        "footer_text": "Universal SAP Documentation Archive",
        "is_system": True,
        "is_active": True,
        "config_json": {"show_cover": True, "show_toc": True, "section_numbering": True},
    },
    {
        "code": "sap_developer",
        "name": "SAP Developer Guide",
        "description": "ABAP, RAP, CAP, Fiori/UI5, SQL, and API development reference.",
        "version": "1.0.0",
        "page_size": "A4",
        "margin_top_mm": 18.0,
        "margin_bottom_mm": 18.0,
        "margin_left_mm": 16.0,
        "margin_right_mm": 16.0,
        "accent_color": "#4338CA",
        "header_text": "Developer Guide",
        "footer_text": "Universal SAP Documentation Archive",
        "is_system": True,
        "is_active": True,
        "config_json": {"show_cover": True, "show_toc": True, "section_numbering": True},
    },
    {
        "code": "sap_administration",
        "name": "SAP Administration Guide",
        "description": "Basis, HANA, security, transport, and operations administration manual.",
        "version": "1.0.0",
        "page_size": "A4",
        "margin_top_mm": 20.0,
        "margin_bottom_mm": 20.0,
        "margin_left_mm": 18.0,
        "margin_right_mm": 18.0,
        "accent_color": "#334155",
        "header_text": "Administration Guide",
        "footer_text": "Universal SAP Documentation Archive",
        "is_system": True,
        "is_active": True,
        "config_json": {"show_cover": True, "show_toc": True, "section_numbering": True},
    },
    {
        "code": "sap_reference",
        "name": "General SAP Reference Manual",
        "description": "Clean general-purpose reference layout for mixed SAP documentation.",
        "version": "1.0.0",
        "page_size": "A4",
        "margin_top_mm": 20.0,
        "margin_bottom_mm": 20.0,
        "margin_left_mm": 18.0,
        "margin_right_mm": 18.0,
        "accent_color": "#1E293B",
        "header_text": "Reference Manual",
        "footer_text": "Universal SAP Documentation Archive",
        "is_system": True,
        "is_active": True,
        "config_json": {"show_cover": True, "show_toc": True, "section_numbering": True},
    },
]


def ensure_default_templates(db: Session) -> list[PdfTemplate]:
    """Idempotently seed all 6 built-in SAP documentation templates."""
    existing_codes = set(db.scalars(select(PdfTemplate.code)).all())
    created = False
    for tpl_data in DEFAULT_TEMPLATES:
        if tpl_data["code"] not in existing_codes:
            db.add(PdfTemplate(id=uuid.uuid4(), **tpl_data))
            created = True
    if created:
        db.commit()
    return list(db.scalars(select(PdfTemplate).order_by(PdfTemplate.is_system.desc(), PdfTemplate.name)).all())

