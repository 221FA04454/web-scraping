"""ReportLab PDF generation engine with cover page, accurate TOC, code/table/image rendering, and metadata."""

from dataclasses import dataclass
from datetime import datetime
from html import escape
import io
import logging
import textwrap
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    Image,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Preformatted,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus.tableofcontents import TableOfContents

from app.services.pdf_blocks import (
    CalloutBlock,
    CodeBlock,
    HeadingBlock,
    ImageBlock,
    ListBlock,
    ParagraphBlock,
    ParsedDocumentBody,
    TableBlock,
)
from app.storage.base import StorageBackend

logger = logging.getLogger(__name__)

GENERATOR_VERSION = "2.0.0"


@dataclass(frozen=True, slots=True)
class PdfDocumentMetadata:
    """Metadata embedded into and associated with a generated PDF."""

    pdf_document_id: str
    original_document_id: str
    original_document_version: int
    sap_product_category: str
    title: str
    template_name: str
    template_version: str
    pdf_version: int
    source_url: str | None
    generated_at: datetime
    module_or_component: str | None = None


@dataclass(frozen=True, slots=True)
class TemplateStyleConfig:
    """Visual layout configuration derived from PdfTemplate."""

    name: str
    version: str
    accent_color: str = "#0F172A"
    margin_top_mm: float = 20.0
    margin_bottom_mm: float = 20.0
    margin_left_mm: float = 18.0
    margin_right_mm: float = 18.0
    header_text: str = "SAP Documentation"
    footer_text: str = "Universal SAP Documentation Archive"
    show_cover: bool = True
    show_toc: bool = True
    section_numbering: bool = True


class _NumberedCanvas(rl_canvas.Canvas):
    """Two-pass canvas that stamps accurate 'Page X of Y' footers on body pages."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict[str, Any]] = []

    def showPage(self) -> None:
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total_pages = len(self._saved_page_states)
        for idx, state in enumerate(self._saved_page_states, start=1):
            self.__dict__.update(state)
            if idx > 1:  # Skip page number stamp on cover page
                self._draw_page_total(idx, total_pages)
            super().showPage()
        super().save()

    def _draw_page_total(self, page_num: int, total_pages: int) -> None:
        self.saveState()
        self.setFont("Helvetica", 8)
        self.setFillColor(colors.HexColor("#64748B"))
        width, _ = A4
        self.drawRightString(width - 18 * mm, 10 * mm, f"Page {page_num} of {total_pages}")
        self.restoreState()


class _SapDocTemplate(BaseDocTemplate):
    """Custom BaseDocTemplate notifying TableOfContents and PDF outlines on headings."""

    def __init__(
        self,
        filename: io.BytesIO,
        *,
        meta: PdfDocumentMetadata,
        tpl: TemplateStyleConfig,
        **kwargs: Any,
    ) -> None:
        super().__init__(filename, **kwargs)
        self._meta = meta
        self._tpl = tpl

    def afterFlowable(self, flowable: Any) -> None:
        if isinstance(flowable, Paragraph) and getattr(flowable, "_toc_level", None) is not None:
            level = int(flowable._toc_level)
            text = flowable.getPlainText()
            bookmark_key = getattr(flowable, "_bookmark_key", None)
            if bookmark_key:
                self.canv.bookmarkPage(bookmark_key)
                self.canv.addOutlineEntry(text, bookmark_key, level=min(level, 3), closed=False)
                self.notify("TOCEntry", (min(level, 3), text, self.page, bookmark_key))
            else:
                self.notify("TOCEntry", (min(level, 3), text, self.page))


class PdfGeneratorService:
    """Generates formatted A4 PDFs with cover page, TOC, tables, code blocks, images, and metadata."""

    def __init__(self, storage: StorageBackend | None = None) -> None:
        self.storage = storage

    def _build_styles(self, accent: colors.Color) -> dict[str, ParagraphStyle]:
        base = getSampleStyleSheet()
        styles: dict[str, ParagraphStyle] = {
            "cover_kicker": ParagraphStyle(
                "CoverKicker",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=10,
                textColor=accent,
                spaceAfter=6,
            ),
            "cover_title": ParagraphStyle(
                "CoverTitle",
                parent=base["Title"],
                fontName="Helvetica-Bold",
                fontSize=24,
                leading=29,
                textColor=colors.HexColor("#0F172A"),
                alignment=0,
                spaceAfter=12,
            ),
            "cover_subtitle": ParagraphStyle(
                "CoverSubtitle",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=11,
                leading=16,
                textColor=colors.HexColor("#475569"),
                spaceAfter=18,
            ),
            "toc_title": ParagraphStyle(
                "TocTitle",
                parent=base["Heading1"],
                fontName="Helvetica-Bold",
                fontSize=16,
                textColor=accent,
                spaceAfter=10,
            ),
            "body": ParagraphStyle(
                "BodyTextCustom",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=10,
                leading=14.5,
                textColor=colors.HexColor("#1E293B"),
                spaceAfter=7,
            ),
            "list_item": ParagraphStyle(
                "ListItemCustom",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=10,
                leading=14,
                leftIndent=14,
                firstLineIndent=-8,
                textColor=colors.HexColor("#1E293B"),
                spaceAfter=4,
            ),
            "code": ParagraphStyle(
                "CodeBlockCustom",
                fontName="Courier",
                fontSize=8.5,
                leading=11.5,
                textColor=colors.HexColor("#0F172A"),
            ),
            "code_label": ParagraphStyle(
                "CodeLabel",
                fontName="Helvetica-Bold",
                fontSize=7.5,
                textColor=colors.HexColor("#475569"),
                spaceAfter=2,
            ),
            "callout": ParagraphStyle(
                "CalloutText",
                parent=base["Normal"],
                fontName="Helvetica",
                fontSize=9.5,
                leading=13.5,
                textColor=colors.HexColor("#0F172A"),
            ),
            "table_header": ParagraphStyle(
                "TableHeader",
                fontName="Helvetica-Bold",
                fontSize=8.5,
                leading=11,
                textColor=colors.white,
            ),
            "table_cell": ParagraphStyle(
                "TableCell",
                fontName="Helvetica",
                fontSize=8.5,
                leading=11,
                textColor=colors.HexColor("#1E293B"),
            ),
            "caption": ParagraphStyle(
                "Caption",
                fontName="Helvetica-Oblique",
                fontSize=8.5,
                textColor=colors.HexColor("#64748B"),
                alignment=1,
                spaceBefore=3,
                spaceAfter=8,
            ),
        }

        for lvl, size, lead, before, after in [
            (1, 16, 20, 14, 6),
            (2, 13.5, 17, 12, 5),
            (3, 11.5, 15, 10, 4),
            (4, 10.5, 14, 8, 3),
            (5, 10, 13.5, 6, 3),
            (6, 9.5, 13, 6, 2),
        ]:
            styles[f"h{lvl}"] = ParagraphStyle(
                f"Heading{lvl}Custom",
                parent=base["Normal"],
                fontName="Helvetica-Bold",
                fontSize=size,
                leading=lead,
                textColor=accent if lvl <= 2 else colors.HexColor("#1E293B"),
                spaceBefore=before,
                spaceAfter=after,
                keepWithNext=True,
            )

        return styles

    def generate(
        self,
        *,
        body: ParsedDocumentBody,
        meta: PdfDocumentMetadata,
        tpl: TemplateStyleConfig,
    ) -> bytes:
        """Render ParsedDocumentBody into a complete A4 PDF byte payload."""
        buffer = io.BytesIO()
        accent = colors.HexColor(tpl.accent_color or "#0F172A")
        styles = self._build_styles(accent)

        top_m = tpl.margin_top_mm * mm
        bot_m = tpl.margin_bottom_mm * mm
        left_m = tpl.margin_left_mm * mm
        right_m = tpl.margin_right_mm * mm
        page_w, page_h = A4
        avail_w = page_w - left_m - right_m
        avail_h = page_h - top_m - bot_m

        def _draw_cover(canv: rl_canvas.Canvas, _doc: BaseDocTemplate) -> None:
            canv.saveState()
            # Top accent bar (no copyrighted branding)
            canv.setFillColor(accent)
            canv.rect(0, page_h - 14 * mm, page_w, 14 * mm, stroke=0, fill=1)
            canv.setFont("Helvetica", 8)
            canv.setFillColor(colors.HexColor("#64748B"))
            canv.drawString(left_m, 12 * mm, f"{tpl.footer_text}  |  Generated {meta.generated_at.strftime('%Y-%m-%d %H:%M UTC')}")
            canv.restoreState()

        def _draw_body(canv: rl_canvas.Canvas, _doc: BaseDocTemplate) -> None:
            canv.saveState()
            canv.setFont("Helvetica", 8)
            canv.setFillColor(colors.HexColor("#64748B"))
            canv.drawString(left_m, page_h - 12 * mm, tpl.header_text)
            canv.drawRightString(page_w - right_m, page_h - 12 * mm, meta.title[:55])
            canv.setStrokeColor(colors.HexColor("#CBD5E1"))
            canv.setLineWidth(0.5)
            canv.line(left_m, page_h - 14 * mm, page_w - right_m, page_h - 14 * mm)
            canv.line(left_m, 14 * mm, page_w - right_m, 14 * mm)
            canv.drawString(left_m, 10 * mm, tpl.footer_text)
            canv.restoreState()

        doc = _SapDocTemplate(
            buffer,
            meta=meta,
            tpl=tpl,
            pagesize=A4,
            leftMargin=left_m,
            rightMargin=right_m,
            topMargin=top_m,
            bottomMargin=bot_m,
            title=meta.title,
            author=f"Universal SAP Documentation Scraper v{GENERATOR_VERSION}",
            subject=f"{meta.sap_product_category.upper()} — {tpl.name}",
            creator=f"Universal SAP Documentation Scraper v{GENERATOR_VERSION}",
        )

        cover_frame = Frame(left_m, bot_m, avail_w, avail_h, id="cover_frame")
        body_frame = Frame(left_m, bot_m, avail_w, avail_h, id="body_frame")
        doc.addPageTemplates(
            [
                PageTemplate(id="cover", frames=[cover_frame], onPage=_draw_cover),
                PageTemplate(id="body", frames=[body_frame], onPage=_draw_body),
            ]
        )

        story: list[Any] = []

        # 1. Cover Page
        if tpl.show_cover:
            story.append(Spacer(1, 24 * mm))
            story.append(Paragraph(escape(tpl.name.upper()), styles["cover_kicker"]))
            story.append(Paragraph(escape(meta.title), styles["cover_title"]))
            story.append(
                Paragraph(
                    f"SAP Product Category: <b>{escape(meta.sap_product_category.upper())}</b>",
                    styles["cover_subtitle"],
                )
            )

            meta_rows = [
                ["PDF Document ID", meta.pdf_document_id],
                ["Source Document ID", meta.original_document_id],
                ["Source Doc Version", f"v{meta.original_document_version}"],
                ["PDF Version", f"v{meta.pdf_version}"],
                ["Template", f"{meta.template_name} (v{meta.template_version})"],
                ["Module / Component", meta.module_or_component or meta.sap_product_category.upper()],
                ["Source URL", meta.source_url or "N/A"],
                ["Generated At", meta.generated_at.strftime("%Y-%m-%d %H:%M:%S UTC")],
            ]
            meta_table = Table(
                [
                    [Paragraph(f"<b>{escape(k)}</b>", styles["table_cell"]), Paragraph(escape(v), styles["table_cell"])]
                    for k, v in meta_rows
                ],
                colWidths=[avail_w * 0.34, avail_w * 0.66],
            )
            meta_table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                        ("PADDING", (0, 0), (-1, -1), 6),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ]
                )
            )
            story.append(meta_table)
            story.append(NextPageTemplate("body"))
            story.append(PageBreak())
        else:
            story.append(NextPageTemplate("body"))

        # 2. Table of Contents
        if tpl.show_toc:
            story.append(Paragraph("Table of Contents", styles["toc_title"]))
            toc = TableOfContents()
            toc.dotsMinLevel = 0
            toc.levelStyles = [
                ParagraphStyle(
                    name=f"TOCLevel{lvl}",
                    fontName="Helvetica-Bold" if lvl == 0 else "Helvetica",
                    fontSize=10 - lvl * 0.5,
                    leftIndent=lvl * 12,
                    firstLineIndent=0,
                    spaceBefore=3,
                    leading=13,
                )
                for lvl in range(4)
            ]
            story.append(toc)
            story.append(PageBreak())

        # 3. Main Content Blocks
        counters = [0, 0, 0, 0, 0, 0]
        heading_seq = 0
        for block in body.blocks:
            if isinstance(block, HeadingBlock):
                lvl = max(1, min(block.level, 6))
                heading_seq += 1
                label = block.text
                if tpl.section_numbering:
                    counters[lvl - 1] += 1
                    for i in range(lvl, 6):
                        counters[i] = 0
                    prefix = ".".join(str(counters[i]) for i in range(lvl) if counters[i] > 0)
                    label = f"{prefix}  {block.text}" if prefix else block.text

                p = Paragraph(escape(label), styles[f"h{lvl}"])
                p._toc_level = lvl - 1  # type: ignore[attr-defined]
                p._bookmark_key = f"sec_{heading_seq}"  # type: ignore[attr-defined]
                story.append(p)

            elif isinstance(block, ParagraphBlock):
                story.append(Paragraph(block.rich_text, styles["body"]))

            elif isinstance(block, ListBlock):
                for idx, item in enumerate(block.items, start=1):
                    bullet = f"{idx}." if block.ordered else "&bull;"
                    story.append(Paragraph(f"{bullet} {item}", styles["list_item"]))
                story.append(Spacer(1, 3))

            elif isinstance(block, CodeBlock):
                wrapped_lines: list[str] = []
                for raw_line in block.code.splitlines():
                    if len(raw_line) > 88:
                        wrapped_lines.extend(
                            textwrap.wrap(
                                raw_line,
                                width=88,
                                replace_whitespace=False,
                                drop_whitespace=False,
                            )
                            or [""]
                        )
                    else:
                        wrapped_lines.append(raw_line)
                code_text = "\n".join(wrapped_lines)
                code_table = Table(
                    [
                        [Paragraph(f"CODE ({escape(block.language.upper())})", styles["code_label"])],
                        [Preformatted(code_text, styles["code"])],
                    ],
                    colWidths=[avail_w],
                )
                code_table.setStyle(
                    TableStyle(
                        [
                            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F1F5F9")),
                            ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#CBD5E1")),
                            ("LINEBEFORE", (0, 0), (0, -1), 2.5, accent),
                            ("PADDING", (0, 0), (-1, -1), 6),
                        ]
                    )
                )
                story.append(code_table)
                story.append(Spacer(1, 6))

            elif isinstance(block, CalloutBlock):
                border_hex = {"warning": "#B91C1C", "important": "#1D4ED8"}.get(block.kind, "#475569")
                bg_hex = {"warning": "#FEF2F2", "important": "#EFF6FF"}.get(block.kind, "#F8FAFC")
                box = Table(
                    [[Paragraph(f"<b>{escape(block.kind.upper())}:</b> {escape(block.text)}", styles["callout"])]],
                    colWidths=[avail_w],
                )
                box.setStyle(
                    TableStyle(
                        [
                            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(bg_hex)),
                            ("LINEBEFORE", (0, 0), (0, -1), 3, colors.HexColor(border_hex)),
                            ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                            ("PADDING", (0, 0), (-1, -1), 8),
                        ]
                    )
                )
                story.append(box)
                story.append(Spacer(1, 6))

            elif isinstance(block, TableBlock):
                col_count = max(
                    len(block.headers),
                    max((len(r) for r in block.rows), default=0),
                )
                if col_count == 0:
                    continue
                table_data: list[list[Paragraph]] = []
                repeat_rows = 0
                if block.headers:
                    padded_h = block.headers + [""] * (col_count - len(block.headers))
                    table_data.append(
                        [Paragraph(escape(c), styles["table_header"]) for c in padded_h]
                    )
                    repeat_rows = 1
                for row in block.rows:
                    padded_r = row + [""] * (col_count - len(row))
                    table_data.append(
                        [Paragraph(escape(c), styles["table_cell"]) for c in padded_r[:col_count]]
                    )
                col_w = avail_w / col_count
                tbl = Table(table_data, colWidths=[col_w] * col_count, repeatRows=repeat_rows)
                t_style: list[tuple[Any, ...]] = [
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("PADDING", (0, 0), (-1, -1), 5),
                ]
                if block.headers:
                    t_style.append(("BACKGROUND", (0, 0), (-1, 0), accent))
                if len(table_data) > (1 if block.headers else 0):
                    start = 1 if block.headers else 0
                    for r_idx in range(start, len(table_data)):
                        if r_idx % 2 == 1:
                            t_style.append(("BACKGROUND", (0, r_idx), (-1, r_idx), colors.HexColor("#F8FAFC")))
                tbl.setStyle(TableStyle(t_style))
                story.append(tbl)
                story.append(Spacer(1, 6))

            elif isinstance(block, ImageBlock):
                self._append_image_flowable(story, block, avail_w, avail_h * 0.55, styles)

        # 4. References Section
        if body.references:
            ref_h = Paragraph("References", styles["h1"])
            ref_h._toc_level = 0  # type: ignore[attr-defined]
            ref_h._bookmark_key = "sec_references"  # type: ignore[attr-defined]
            story.append(ref_h)
            for idx, ref in enumerate(body.references[:50], start=1):
                story.append(
                    Paragraph(
                        f"{idx}. {escape(ref.label)} — <font face='Courier' size='8'>{escape(ref.url)}</font>",
                        styles["list_item"],
                    )
                )

        if not story:
            story.append(Paragraph("No extractable content available.", styles["body"]))

        doc.multiBuild(story, canvasmaker=_NumberedCanvas)

        # Stamp custom SAP metadata fields onto generated PDF info dictionary
        return self._inject_pdf_metadata(buffer.getvalue(), meta)

    def _append_image_flowable(
        self,
        story: list[Any],
        block: ImageBlock,
        max_w: float,
        max_h: float,
        styles: dict[str, ParagraphStyle],
    ) -> None:
        if self.storage is None:
            return
        try:
            img_bytes = self.storage.read(block.storage_key)
            reader = ImageReader(io.BytesIO(img_bytes))
            iw, ih = reader.getSize()
            if iw <= 0 or ih <= 0:
                return
            scale = min(max_w / iw, max_h / ih, 1.0)
            img = Image(io.BytesIO(img_bytes), width=iw * scale, height=ih * scale)
            story.append(img)
            caption_text = block.caption or block.alt_text
            if caption_text:
                story.append(Paragraph(escape(caption_text), styles["caption"]))
            else:
                story.append(Spacer(1, 6))
        except Exception as exc:
            logger.warning("Failed to embed image '%s' in PDF: %s", block.storage_key, exc)

    def _inject_pdf_metadata(self, pdf_bytes: bytes, meta: PdfDocumentMetadata) -> bytes:
        """Embed standard and SAP-specific metadata fields using pypdf."""
        try:
            from pypdf import PdfReader, PdfWriter

            reader = PdfReader(io.BytesIO(pdf_bytes))
            writer = PdfWriter()
            writer.append_pages_from_reader(reader)
            writer.add_metadata(
                {
                    "/Title": meta.title,
                    "/Author": f"Universal SAP Documentation Scraper v{GENERATOR_VERSION}",
                    "/Subject": f"{meta.sap_product_category.upper()} - {meta.template_name}",
                    "/Creator": f"Universal SAP Documentation Scraper v{GENERATOR_VERSION}",
                    "/Keywords": f"SAP,{meta.sap_product_category},{meta.template_name}",
                    "/PDFDocumentID": meta.pdf_document_id,
                    "/OriginalDocumentID": meta.original_document_id,
                    "/OriginalDocumentVersion": str(meta.original_document_version),
                    "/SAPProductCategory": meta.sap_product_category,
                    "/TemplateName": meta.template_name,
                    "/TemplateVersion": meta.template_version,
                    "/PDFVersion": str(meta.pdf_version),
                    "/SourceURL": meta.source_url or "",
                    "/GeneratedAt": meta.generated_at.isoformat(),
                }
            )
            out = io.BytesIO()
            writer.write(out)
            return out.getvalue()
        except Exception as exc:
            logger.warning("Could not inject extended PDF metadata: %s", exc)
            return pdf_bytes

