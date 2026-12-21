"""Streaming document downloader with SSRF redirect checks, backoff retries, and content validation."""

import hashlib
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlparse

import httpx

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.services.security import (
    build_pinned_httpx_client,
    resolve_and_validate_url_ssrf,
    sanitize_filename,
)

logger = logging.getLogger(__name__)

SUPPORTED_MIME_PREFIXES = (
    "text/html",
    "application/xhtml+xml",
    "application/pdf",
    "application/xml",
    "text/xml",
    "text/plain",
    "text/markdown",
)


class DownloadError(AppError):
    """Raised when downloading or validating a remote document fails."""

    def __init__(self, message: str, *, retryable: bool = False, status_code: int | None = None) -> None:
        super().__init__(message, code="DOWNLOAD_ERROR")
        self.retryable = retryable
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class DownloadedDocument:
    """Result of a validated document download."""

    requested_url: str
    final_url: str
    status_code: int
    document_type: str
    mime_type: str
    content: bytes
    byte_size: int
    content_hash: str
    suggested_filename: str
    etag: str | None
    last_modified: str | None
    published_at: datetime | None
    downloaded_at: datetime


def detect_document_type(content: bytes, declared_mime: str | None) -> tuple[str, str]:
    """Validate content using magic bytes and declared MIME type, returning (doc_type, mime_type)."""
    mime = (declared_mime or "").split(";")[0].strip().lower()
    head = content[:1024].lstrip()

    if head.startswith(b"%PDF-"):
        return "pdf", "application/pdf"

    # Reject obvious binary executables/archives disguised as text
    if head.startswith((b"MZ", b"\x7fELF", b"PK\x03\x04")):
        raise DownloadError("Unsupported or potentially unsafe binary file format.")

    head_lower = head.lower()
    if mime in ("text/html", "application/xhtml+xml") or b"<html" in head_lower or b"<!doctype html" in head_lower:
        return "html", "text/html"

    if mime in ("application/xml", "text/xml") or head_lower.startswith(b"<?xml"):
        return "xml", "application/xml"

    if mime.startswith("text/"):
        return "text", mime

    if mime == "application/pdf":
        raise DownloadError("Declared application/pdf does not start with %PDF- magic bytes.")

    raise DownloadError(f"Unsupported content type: '{mime or 'unknown'}'.")


class DocumentDownloader:
    """HTTP document downloader with streaming size limits, SSRF redirect checks, and retries."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.Client | None = None,
        *,
        sleep_fn=time.sleep,
    ) -> None:
        self.settings = settings or get_settings()
        self._external_client = client
        self._sleep = sleep_fn
        self._pinned_ips: dict[str, str] = {}

    def _build_client(self) -> httpx.Client:
        return build_pinned_httpx_client(
            user_agent=self.settings.USER_AGENT,
            timeout=self.settings.DOWNLOAD_TIMEOUT_SECONDS,
            pinned_ips=self._pinned_ips,
        )

    def _fetch_with_safe_redirects(
        self,
        client: httpx.Client,
        url: str,
        allowed_domains: Iterable[str] | None,
    ) -> tuple[str, httpx.Response, bytes]:
        current_url = url
        for _ in range(self.settings.MAX_REDIRECTS + 1):
            validated = resolve_and_validate_url_ssrf(current_url, allowed_domains=allowed_domains)
            if validated.resolved_ip:
                self._pinned_ips[validated.hostname.lower()] = validated.resolved_ip

            with client.stream("GET", validated.url) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location")
                    if not location:
                        raise DownloadError(
                            f"Redirect {response.status_code} missing Location header.",
                            status_code=response.status_code,
                        )
                    current_url = urljoin(current_url, location)
                    continue

                if response.status_code in (429, 500, 502, 503, 504):
                    raise DownloadError(
                        f"Transient HTTP {response.status_code} from {current_url}",
                        retryable=True,
                        status_code=response.status_code,
                    )

                if response.status_code >= 400:
                    raise DownloadError(
                        f"HTTP {response.status_code} fetching {current_url}",
                        retryable=False,
                        status_code=response.status_code,
                    )

                content_length = response.headers.get("Content-Length")
                if content_length and content_length.isdigit():
                    if int(content_length) > self.settings.MAX_DOWNLOAD_BYTES:
                        raise DownloadError(
                            f"Content-Length {content_length} exceeded max size limit of {self.settings.MAX_DOWNLOAD_BYTES} bytes."
                        )

                chunks: list[bytes] = []
                total_bytes = 0
                for chunk in response.iter_bytes(chunk_size=65536):
                    total_bytes += len(chunk)
                    if total_bytes > self.settings.MAX_DOWNLOAD_BYTES:
                        raise DownloadError(
                            f"Download exceeded max size limit of {self.settings.MAX_DOWNLOAD_BYTES} bytes."
                        )
                    chunks.append(chunk)

                raw_bytes = b"".join(chunks)
                if content_length and content_length.isdigit():
                    expected = int(content_length)
                    if len(raw_bytes) != expected:
                        raise DownloadError(
                            f"Incomplete download: expected {expected} bytes, got {len(raw_bytes)}.",
                            retryable=True,
                        )

                return current_url, response, raw_bytes

        raise DownloadError(f"Exceeded maximum redirects ({self.settings.MAX_REDIRECTS}).")

    def download(
        self,
        url: str,
        *,
        allowed_domains: Iterable[str] | None = None,
        max_retries: int = 2,
    ) -> DownloadedDocument:
        """Download and validate a document with exponential backoff retries."""
        last_exc: Exception | None = None
        client = self._external_client or self._build_client()
        owns_client = self._external_client is None

        try:
            for attempt in range(max_retries + 1):
                try:
                    final_url, response, raw_bytes = self._fetch_with_safe_redirects(
                        client, url, allowed_domains
                    )
                    declared_mime = response.headers.get("Content-Type")
                    doc_type, mime_type = detect_document_type(raw_bytes, declared_mime)
                    content_hash = hashlib.sha256(raw_bytes).hexdigest()

                    path_name = urlparse(final_url).path.rstrip("/").split("/")[-1]
                    ext = f".{doc_type}" if doc_type in ("html", "pdf", "xml") else ".txt"
                    base_name = sanitize_filename(path_name or "document", default="document")
                    if not base_name.lower().endswith(ext):
                        base_name = f"{base_name}{ext}"

                    last_modified = response.headers.get("Last-Modified")
                    published_at: datetime | None = None
                    if last_modified:
                        try:
                            published_at = parsedate_to_datetime(last_modified)
                        except (TypeError, ValueError):
                            published_at = None

                    return DownloadedDocument(
                        requested_url=url,
                        final_url=final_url,
                        status_code=response.status_code,
                        document_type=doc_type,
                        mime_type=mime_type,
                        content=raw_bytes,
                        byte_size=len(raw_bytes),
                        content_hash=content_hash,
                        suggested_filename=base_name,
                        etag=response.headers.get("ETag"),
                        last_modified=last_modified,
                        published_at=published_at,
                        downloaded_at=datetime.now(UTC),
                    )
                except DownloadError as exc:
                    last_exc = exc
                    if not exc.retryable or attempt >= max_retries:
                        raise
                except httpx.HTTPError as exc:
                    last_exc = DownloadError(f"Network error fetching {url}: {exc}", retryable=True)
                    if attempt >= max_retries:
                        raise last_exc from exc

                backoff = min(2**attempt, 8)
                self._sleep(backoff)
        finally:
            if owns_client:
                client.close()

        assert last_exc is not None
        raise last_exc

