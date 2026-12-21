"""Format-specific content extraction engine for HTML, PDF, XML, and text documents."""

import hashlib
import io
import logging
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from pypdf import PdfReader

from app.models.enums import ExtractionStatus

logger = logging.getLogger(__name__)


def compute_content_fingerprint(text: str) -> str:
    """Compute SHA-256 fingerprint of whitespace- and case-normalized text."""
    normalized = re.sub(r"\s+", " ", text).strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ExtractedSectionData:
    """Structured section extracted from a document."""

    section_order: int
    heading_level: int
    heading: str
    content_text: str
    anchor: str | None = None
    page_number: int | None = None


@dataclass(slots=True)
class ExtractionResult:
    """Normalized extraction output for a document version."""

    extractor_name: str
    extractor_version: str
    status: str
    title: str | None = None
    language: str | None = None
    canonical_url: str | None = None
    summary: str | None = None
    full_text: str = ""
    word_count: int = 0
    char_count: int = 0
    content_fingerprint: str = ""
    sections: list[ExtractedSectionData] = field(default_factory=list)
    metadata_json: dict[str, Any] = field(default_factory=dict)
    warning: str | None = None


class ContentExtractor:
    """Extracts structured text, sections, and metadata from HTML, PDF, XML, and text."""

    EXTRACTOR_NAME = "universal_sap_extractor"
    EXTRACTOR_VERSION = "2.0.0"

    def extract(
        self,
        raw_bytes: bytes,
        document_type: str,
        *,
        base_url: str | None = None,
    ) -> ExtractionResult:
        """Dispatch extraction based on validated document_type."""
        if not raw_bytes or not raw_bytes.strip():
            return ExtractionResult(
                extractor_name=self.EXTRACTOR_NAME,
                extractor_version=self.EXTRACTOR_VERSION,
                status=ExtractionStatus.SKIPPED.value,
                warning="Document body is empty.",
            )

        dtype = document_type.lower()
        if dtype == "html":
            return self.extract_html(raw_bytes, base_url=base_url)
        if dtype == "pdf":
            return self.extract_pdf(raw_bytes)
        if dtype in ("xml", "text"):
            return self.extract_text_or_xml(raw_bytes, dtype)

        return ExtractionResult(
            extractor_name=self.EXTRACTOR_NAME,
            extractor_version=self.EXTRACTOR_VERSION,
            status=ExtractionStatus.SKIPPED.value,
            warning=f"No extractor available for document_type='{document_type}'.",
        )

    def extract_html(self, raw_bytes: bytes, *, base_url: str | None = None) -> ExtractionResult:
        """Extract title, headings, paragraphs, lists, tables, code blocks, links, and metadata."""
        try:
            text_html = raw_bytes.decode("utf-8", errors="replace")
            soup = BeautifulSoup(text_html, "lxml")

            # Remove non-content elements
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()

            html_tag = soup.find("html")
            language = None
            if html_tag and html_tag.get("lang"):
                language = str(html_tag["lang"]).strip()[:32]

            title = soup.title.get_text(strip=True)[:512] if soup.title and soup.title.string else None

            canonical_url: str | None = None
            canonical_tag = soup.find("link", rel=lambda v: v and "canonical" in v)
            if canonical_tag and canonical_tag.get("href"):
                href = str(canonical_tag["href"]).strip()
                canonical_url = urljoin(base_url, href) if base_url else href

            meta_info: dict[str, str] = {}
            for meta in soup.find_all("meta"):
                key = meta.get("name") or meta.get("property")
                val = meta.get("content")
                if key and val:
                    meta_info[str(key).strip().lower()] = str(val).strip()

            summary = meta_info.get("description") or meta_info.get("og:description")
            if not title:
                title = meta_info.get("og:title")
            if not title:
                h1 = soup.find("h1")
                if h1:
                    title = h1.get_text(" ", strip=True)[:512]

            # Extract structured elements
            code_blocks = [
                pre.get_text("\n", strip=True)
                for pre in soup.find_all(["pre", "code"])
                if pre.get_text(strip=True)
            ]
            tables_data: list[list[list[str]]] = []
            for table in soup.find_all("table"):
                rows = []
                for tr in table.find_all("tr"):
                    cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
                    if cells:
                        rows.append(cells)
                if rows:
                    tables_data.append(rows)

            links: list[str] = []
            for a_tag in soup.find_all("a", href=True):
                href = str(a_tag["href"]).strip()
                if href and not href.startswith(("#", "javascript:", "mailto:")):
                    links.append(urljoin(base_url, href) if base_url else href)

            # Build ordered sections from headings + following blocks
            sections: list[ExtractedSectionData] = []
            heading_tags = soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"])
            if heading_tags:
                for idx, h_tag in enumerate(heading_tags, start=1):
                    level = int(h_tag.name[1])
                    heading_text = h_tag.get_text(" ", strip=True)[:512] or f"Section {idx}"
                    anchor = str(h_tag.get("id"))[:255] if h_tag.get("id") else None
                    # Collect sibling text until next heading
                    parts: list[str] = []
                    for sib in h_tag.find_next_siblings():
                        if getattr(sib, "name", None) in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                            break
                        txt = sib.get_text(" ", strip=True)
                        if txt:
                            parts.append(txt)
                    sections.append(
                        ExtractedSectionData(
                            section_order=idx,
                            heading_level=level,
                            heading=heading_text,
                            anchor=anchor,
                            content_text="\n".join(parts),
                        )
                    )

            body = soup.body or soup
            full_text = "\n".join(
                line.strip()
                for line in body.get_text("\n", strip=True).splitlines()
                if line.strip()
            )
            if not sections and full_text:
                sections.append(
                    ExtractedSectionData(
                        section_order=1,
                        heading_level=1,
                        heading=title or "Document Body",
                        content_text=full_text,
                    )
                )

            words = full_text.split()
            return ExtractionResult(
                extractor_name=self.EXTRACTOR_NAME,
                extractor_version=self.EXTRACTOR_VERSION,
                status=ExtractionStatus.COMPLETED.value if full_text else ExtractionStatus.PARTIAL.value,
                title=title,
                language=language,
                canonical_url=canonical_url,
                summary=summary,
                full_text=full_text,
                word_count=len(words),
                char_count=len(full_text),
                content_fingerprint=compute_content_fingerprint(full_text),
                sections=sections,
                metadata_json={
                    "meta": meta_info,
                    "code_block_count": len(code_blocks),
                    "table_count": len(tables_data),
                    "link_count": len(links),
                },
            )
        except Exception as exc:
            logger.exception("HTML extraction failed: %s", exc)
            return ExtractionResult(
                extractor_name=self.EXTRACTOR_NAME,
                extractor_version=self.EXTRACTOR_VERSION,
                status=ExtractionStatus.FAILED.value,
                warning=f"HTML extraction error: {exc}",
            )

    def extract_pdf(self, raw_bytes: bytes) -> ExtractionResult:
        """Extract PDF metadata, page count, and per-page text gracefully."""
        try:
            reader = PdfReader(io.BytesIO(raw_bytes))
            if reader.is_encrypted:
                return ExtractionResult(
                    extractor_name=self.EXTRACTOR_NAME,
                    extractor_version=self.EXTRACTOR_VERSION,
                    status=ExtractionStatus.PARTIAL.value,
                    warning="PDF is encrypted; text extraction skipped.",
                    metadata_json={"encrypted": True, "page_count": len(reader.pages)},
                )

            pdf_meta = reader.metadata or {}
            title = str(pdf_meta.get("/Title") or "").strip()[:512] or None
            author = str(pdf_meta.get("/Author") or "").strip() or None

            sections: list[ExtractedSectionData] = []
            page_texts: list[str] = []
            for idx, page in enumerate(reader.pages, start=1):
                page_text = (page.extract_text() or "").strip()
                if page_text:
                    page_texts.append(page_text)
                sections.append(
                    ExtractedSectionData(
                        section_order=idx,
                        heading_level=1,
                        heading=f"Page {idx}",
                        content_text=page_text,
                        page_number=idx,
                    )
                )

            full_text = "\n\n".join(page_texts)
            status = ExtractionStatus.COMPLETED.value if full_text else ExtractionStatus.PARTIAL.value
            warning = None if full_text else "No extractable text found (possibly scanned PDF)."

            return ExtractionResult(
                extractor_name=self.EXTRACTOR_NAME,
                extractor_version=self.EXTRACTOR_VERSION,
                status=status,
                title=title,
                full_text=full_text,
                word_count=len(full_text.split()),
                char_count=len(full_text),
                content_fingerprint=compute_content_fingerprint(full_text),
                sections=sections,
                metadata_json={
                    "page_count": len(reader.pages),
                    "author": author,
                    "creator": str(pdf_meta.get("/Creator") or "") or None,
                    "producer": str(pdf_meta.get("/Producer") or "") or None,
                },
                warning=warning,
            )
        except Exception as exc:
            logger.exception("PDF extraction failed: %s", exc)
            return ExtractionResult(
                extractor_name=self.EXTRACTOR_NAME,
                extractor_version=self.EXTRACTOR_VERSION,
                status=ExtractionStatus.FAILED.value,
                warning=f"PDF extraction error: {exc}",
            )

    def extract_text_or_xml(self, raw_bytes: bytes, doc_type: str) -> ExtractionResult:
        """Extract plain text or XML text content."""
        try:
            decoded = raw_bytes.decode("utf-8", errors="replace").strip()
            if doc_type == "xml":
                soup = BeautifulSoup(decoded, "xml")
                text = "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())
            else:
                text = decoded

            return ExtractionResult(
                extractor_name=self.EXTRACTOR_NAME,
                extractor_version=self.EXTRACTOR_VERSION,
                status=ExtractionStatus.COMPLETED.value if text else ExtractionStatus.PARTIAL.value,
                full_text=text,
                word_count=len(text.split()),
                char_count=len(text),
                content_fingerprint=compute_content_fingerprint(text),
                sections=[
                    ExtractedSectionData(
                        section_order=1,
                        heading_level=1,
                        heading="Content",
                        content_text=text,
                    )
                ]
                if text
                else [],
            )
        except Exception as exc:
            logger.exception("%s extraction failed: %s", doc_type.upper(), exc)
            return ExtractionResult(
                extractor_name=self.EXTRACTOR_NAME,
                extractor_version=self.EXTRACTOR_VERSION,
                status=ExtractionStatus.FAILED.value,
                warning=f"{doc_type.upper()} extraction error: {exc}",
            )

