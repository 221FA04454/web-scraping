"""Structured content block parser converting HTML or ExtractedContent into PDF blocks."""

from dataclasses import dataclass, field
from html import escape
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, NavigableString, Tag

from app.models.extraction import ExtractedContent

SUPPORTED_CODE_LANGUAGES = (
    "abap",
    "sql",
    "javascript",
    "python",
    "json",
    "xml",
    "yaml",
    "shell",
)


@dataclass(frozen=True, slots=True)
class HeadingBlock:
    level: int
    text: str
    anchor: str | None = None


@dataclass(frozen=True, slots=True)
class ParagraphBlock:
    rich_text: str


@dataclass(frozen=True, slots=True)
class ListBlock:
    ordered: bool
    items: list[str]


@dataclass(frozen=True, slots=True)
class TableBlock:
    headers: list[str]
    rows: list[list[str]]


@dataclass(frozen=True, slots=True)
class CodeBlock:
    language: str
    code: str


@dataclass(frozen=True, slots=True)
class CalloutBlock:
    kind: str  # "note" | "warning" | "important"
    text: str


@dataclass(frozen=True, slots=True)
class ImageBlock:
    storage_key: str
    alt_text: str | None = None
    caption: str | None = None


@dataclass(frozen=True, slots=True)
class LinkReference:
    label: str
    url: str


ContentBlock = (
    HeadingBlock
    | ParagraphBlock
    | ListBlock
    | TableBlock
    | CodeBlock
    | CalloutBlock
    | ImageBlock
)


@dataclass(slots=True)
class ParsedDocumentBody:
    blocks: list[ContentBlock] = field(default_factory=list)
    references: list[LinkReference] = field(default_factory=list)


def _detect_code_language(tag: Tag, code_text: str) -> str:
    classes = " ".join(tag.get("class") or []).lower()
    for lang in SUPPORTED_CODE_LANGUAGES:
        if lang in classes:
            return lang
    if "js" in classes:
        return "javascript"
    if "bash" in classes or "sh" in classes:
        return "shell"

    sample = code_text.strip()
    upper = sample.upper()
    if upper.startswith(("REPORT ", "DATA:", "CLASS ", "METHOD ", "SELECT ")):
        if "ENDMETHOD" in upper or "DATA:" in upper or "WRITE:" in upper:
            return "abap"
    if upper.startswith(("SELECT ", "INSERT ", "UPDATE ", "CREATE TABLE")):
        return "sql"
    if sample.startswith("{") or sample.startswith("["):
        return "json"
    if sample.startswith("<"):
        return "xml"
    if sample.startswith("$ ") or sample.startswith("docker "):
        return "shell"
    return "text"


def _render_inline_html(tag: Tag, *, base_url: str | None, refs: list[LinkReference]) -> str:
    """Convert inline HTML elements to ReportLab-safe XML markup."""
    parts: list[str] = []
    for child in tag.children:
        if isinstance(child, NavigableString):
            parts.append(escape(str(child)))
            continue
        if not isinstance(child, Tag):
            continue
        name = child.name.lower()
        if name in ("strong", "b"):
            parts.append(f"<b>{_render_inline_html(child, base_url=base_url, refs=refs)}</b>")
        elif name in ("em", "i"):
            parts.append(f"<i>{_render_inline_html(child, base_url=base_url, refs=refs)}</i>")
        elif name == "code":
            parts.append(f'<font face="Courier">{escape(child.get_text())}</font>')
        elif name == "a" and child.get("href"):
            href = str(child["href"]).strip()
            label = child.get_text(" ", strip=True) or href
            if href.startswith(("http://", "https://")) or (base_url and not href.startswith(("#", "javascript:", "mailto:"))):
                full_url = urljoin(base_url, href) if base_url else href
                refs.append(LinkReference(label=label, url=full_url))
                parts.append(f'<link href="{escape(full_url)}"><u>{escape(label)}</u></link>')
            else:
                parts.append(escape(label))
        elif name == "br":
            parts.append("<br/>")
        else:
            parts.append(_render_inline_html(child, base_url=base_url, refs=refs))
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def parse_html_to_blocks(
    html_bytes: bytes,
    *,
    base_url: str | None = None,
    image_map: dict[str, str] | None = None,
) -> ParsedDocumentBody:
    """Parse raw HTML bytes into structured PDF content blocks."""
    soup = BeautifulSoup(html_bytes.decode("utf-8", errors="replace"), "lxml")
    for junk in soup(["script", "style", "noscript", "svg"]):
        junk.decompose()

    root = soup.body or soup
    body = ParsedDocumentBody()
    seen_refs: set[str] = set()
    img_lookup = image_map or {}

    def _walk(container: Tag) -> None:
        for child in container.children:
            if not isinstance(child, Tag):
                continue
            name = child.name.lower()

            if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                txt = child.get_text(" ", strip=True)
                if txt:
                    body.blocks.append(
                        HeadingBlock(
                            level=int(name[1]),
                            text=txt,
                            anchor=str(child.get("id")) if child.get("id") else None,
                        )
                    )
                continue

            if name == "pre":
                code_tag = child.find("code") or child
                code_text = code_tag.get_text("\n")
                if code_text.strip():
                    body.blocks.append(
                        CodeBlock(
                            language=_detect_code_language(code_tag, code_text),
                            code=code_text.rstrip(),
                        )
                    )
                continue

            if name in ("ul", "ol"):
                items = [
                    _render_inline_html(li, base_url=base_url, refs=body.references)
                    for li in child.find_all("li", recursive=False)
                ]
                items = [i for i in items if i]
                if items:
                    body.blocks.append(ListBlock(ordered=(name == "ol"), items=items))
                continue

            if name == "table":
                headers: list[str] = []
                rows: list[list[str]] = []
                thead = child.find("thead")
                if thead:
                    first_tr = thead.find("tr")
                    if first_tr:
                        headers = [c.get_text(" ", strip=True) for c in first_tr.find_all(["th", "td"])]
                for tr in child.find_all("tr"):
                    if thead and tr.parent == thead:
                        continue
                    ths = tr.find_all("th")
                    if ths and not headers and not rows:
                        headers = [c.get_text(" ", strip=True) for c in ths]
                        continue
                    cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
                    if cells:
                        rows.append(cells)
                if headers or rows:
                    body.blocks.append(TableBlock(headers=headers, rows=rows))
                continue

            if name == "img":
                src = str(child.get("src") or "").strip()
                resolved_src = urljoin(base_url, src) if base_url and src else src
                storage_key = img_lookup.get(resolved_src) or img_lookup.get(src)
                if storage_key:
                    body.blocks.append(
                        ImageBlock(
                            storage_key=storage_key,
                            alt_text=str(child.get("alt") or "") or None,
                        )
                    )
                continue

            if name in ("div", "aside", "blockquote"):
                classes = " ".join(child.get("class") or []).lower()
                if any(k in classes for k in ("warning", "caution", "danger")):
                    txt = child.get_text(" ", strip=True)
                    if txt:
                        body.blocks.append(CalloutBlock(kind="warning", text=txt))
                    continue
                if any(k in classes for k in ("important", "tip")):
                    txt = child.get_text(" ", strip=True)
                    if txt:
                        body.blocks.append(CalloutBlock(kind="important", text=txt))
                    continue
                if "note" in classes or name == "blockquote":
                    txt = child.get_text(" ", strip=True)
                    if txt:
                        body.blocks.append(CalloutBlock(kind="note", text=txt))
                    continue
                _walk(child)
                continue

            if name == "p":
                # Check if paragraph contains an inline img
                for img in child.find_all("img"):
                    src = str(img.get("src") or "").strip()
                    resolved_src = urljoin(base_url, src) if base_url and src else src
                    storage_key = img_lookup.get(resolved_src) or img_lookup.get(src)
                    if storage_key:
                        body.blocks.append(
                            ImageBlock(
                                storage_key=storage_key,
                                alt_text=str(img.get("alt") or "") or None,
                            )
                        )
                rich = _render_inline_html(child, base_url=base_url, refs=body.references)
                if rich:
                    body.blocks.append(ParagraphBlock(rich_text=rich))
                continue

            # Recurse into generic containers (section, article, main, etc.)
            if child.find(["h1", "h2", "h3", "h4", "h5", "h6", "p", "ul", "ol", "table", "pre", "img"]):
                _walk(child)
            else:
                txt = _render_inline_html(child, base_url=base_url, refs=body.references)
                if txt:
                    body.blocks.append(ParagraphBlock(rich_text=txt))

    _walk(root)

    # Deduplicate references
    deduped: list[LinkReference] = []
    for ref in body.references:
        if ref.url not in seen_refs:
            seen_refs.add(ref.url)
            deduped.append(ref)
    body.references = deduped
    return body


def parse_extracted_content_to_blocks(extracted: ExtractedContent) -> ParsedDocumentBody:
    """Fallback builder converting ExtractedContent + ExtractedSections into PDF blocks."""
    body = ParsedDocumentBody()
    if extracted.sections:
        for sec in extracted.sections:
            body.blocks.append(
                HeadingBlock(level=sec.heading_level, text=sec.heading, anchor=sec.anchor)
            )
            if sec.content_text.strip():
                for para in sec.content_text.splitlines():
                    if para.strip():
                        body.blocks.append(ParagraphBlock(rich_text=escape(para.strip())))
    elif extracted.full_text.strip():
        for para in extracted.full_text.splitlines():
            if para.strip():
                body.blocks.append(ParagraphBlock(rich_text=escape(para.strip())))

    for img in extracted.images:
        body.blocks.append(
            ImageBlock(
                storage_key=img.storage_key,
                alt_text=img.alt_text,
                caption=img.caption,
            )
        )
    return body

