"""Security controls: SSRF protection, URL normalization, domain allowlisting, and safe filenames."""

import ipaddress
import re
import socket
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpcore
import httpx

from app.core.exceptions import AppError

ALLOWED_SCHEMES = {"http", "https"}
TRACKING_QUERY_PREFIXES = ("utm_",)
TRACKING_QUERY_PARAMS = {"fbclid", "gclid", "mc_cid", "mc_eid"}


class SSRFError(AppError):
    """Raised when a URL fails SSRF, scheme, IP, or domain allowlist validation."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="SSRF_VALIDATION_FAILED")


@dataclass(frozen=True, slots=True)
class ValidatedTarget:
    """Validated URL paired with its DNS-resolved safe IP to prevent DNS rebinding."""

    url: str
    scheme: str
    hostname: str
    netloc: str
    resolved_ip: str | None


def _is_disallowed_ip(ip_str: str) -> bool:
    """Return True if an IP address is private, loopback, link-local, multicast, or reserved."""
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def is_domain_allowed(hostname: str, allowed_domains: Iterable[str] | None) -> bool:
    """Check whether hostname matches or is a subdomain of any allowed domain."""
    if not allowed_domains:
        return True
    host_lower = hostname.lower().rstrip(".")
    for domain in allowed_domains:
        dom_lower = domain.strip().lower().lstrip("*.")
        if not dom_lower:
            continue
        if host_lower == dom_lower or host_lower.endswith(f".{dom_lower}"):
            return True
    return False


def resolve_and_validate_url_ssrf(
    url: str,
    *,
    allowed_domains: Iterable[str] | None = None,
    resolve_dns: bool = True,
) -> ValidatedTarget:
    """Validate URL and return resolved safe IP so callers can pin connections against DNS rebinding."""
    if not url or not url.strip():
        raise SSRFError("URL must not be empty.")

    cleaned_url = url.strip()
    parsed = urlparse(cleaned_url)
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise SSRFError(f"Unsupported URL scheme: '{parsed.scheme}'. Only http/https allowed.")

    if parsed.username or parsed.password:
        raise SSRFError("URLs containing embedded credentials are not allowed.")

    hostname = parsed.hostname
    if not hostname:
        raise SSRFError("URL is missing a valid hostname.")

    host_lower = hostname.lower()
    if host_lower in {"localhost", "localhost.localdomain"} or host_lower.endswith(".local"):
        raise SSRFError(f"Blocked local hostname: '{hostname}'.")

    if not is_domain_allowed(hostname, allowed_domains):
        raise SSRFError(f"Domain '{hostname}' is not in the allowed domains list.")

    # Direct IP literal check
    try:
        ipaddress.ip_address(hostname)
        if _is_disallowed_ip(hostname):
            raise SSRFError(f"Blocked disallowed IP address: '{hostname}'.")
        return ValidatedTarget(
            url=cleaned_url,
            scheme=scheme,
            hostname=hostname,
            netloc=parsed.netloc,
            resolved_ip=hostname,
        )
    except ValueError:
        pass

    resolved_ip: str | None = None
    if resolve_dns:
        port = parsed.port or (443 if scheme == "https" else 80)
        try:
            addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise SSRFError(f"DNS resolution failed for '{hostname}': {exc}") from exc

        if not addr_info:
            raise SSRFError(f"No DNS records resolved for '{hostname}'.")

        for entry in addr_info:
            candidate_ip = entry[4][0]
            if _is_disallowed_ip(candidate_ip):
                raise SSRFError(
                    f"Hostname '{hostname}' resolved to disallowed IP '{candidate_ip}'."
                )
            if resolved_ip is None:
                resolved_ip = candidate_ip

    return ValidatedTarget(
        url=cleaned_url,
        scheme=scheme,
        hostname=hostname,
        netloc=parsed.netloc,
        resolved_ip=resolved_ip,
    )


def validate_url_ssrf(
    url: str,
    *,
    allowed_domains: Iterable[str] | None = None,
    resolve_dns: bool = True,
) -> str:
    """Validate URL against SSRF, scheme, credential, IP, and domain allowlist rules."""
    return resolve_and_validate_url_ssrf(
        url,
        allowed_domains=allowed_domains,
        resolve_dns=resolve_dns,
    ).url


def normalize_url(url: str) -> str:
    """Normalize URL for consistent deduplication (lowercase host, strip fragment/utm, sort query)."""
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower()
    port = parsed.port

    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None

    netloc = f"{hostname}:{port}" if port else hostname

    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    filtered_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith(TRACKING_QUERY_PREFIXES)
        and k.lower() not in TRACKING_QUERY_PARAMS
    ]
    filtered_params.sort(key=lambda item: (item[0], item[1]))
    query = urlencode(filtered_params)

    return urlunparse((scheme, netloc, path, "", query, ""))


def sanitize_filename(name: str, default: str = "document") -> str:
    """Generate a safe POSIX filename component without path traversal characters."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("._")
    return cleaned[:120] if cleaned else default


def build_storage_key(
    *,
    product_category: str,
    document_type: str,
    document_id: str,
    version_number: int,
    filename: str,
) -> str:
    """Build hierarchical storage key: sap/<product>/<doc_type>/<doc_id>/v<N>/<filename>."""
    cat = sanitize_filename(product_category.lower(), default="other")
    dtype = sanitize_filename(document_type.lower(), default="bin")
    safe_name = sanitize_filename(filename, default="document")
    return f"sap/{cat}/{dtype}/{document_id}/v{version_number}/{safe_name}"


class PinnedDNSBackend(httpcore.SyncBackend):
    """httpcore network backend that pins TCP connections to pre-validated IPs.

    Preserves the original hostname in the HTTP request URL, Host header, and TLS SNI,
    while preventing DNS rebinding between SSRF validation and socket connection.
    """

    def __init__(self, pinned_ips: dict[str, str]) -> None:
        super().__init__()
        self._pinned_ips = pinned_ips

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ) -> httpcore.NetworkStream:
        target_ip = self._pinned_ips.get(host.lower(), host)
        if _is_disallowed_ip(target_ip):
            raise SSRFError(f"Blocked TCP connection to disallowed IP '{target_ip}'.")
        return super().connect_tcp(
            target_ip,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )


def build_pinned_httpx_client(
    *,
    user_agent: str,
    timeout: float,
    pinned_ips: dict[str, str],
) -> httpx.Client:
    """Create an httpx.Client that preserves hostnames while pinning TCP to validated IPs."""
    transport = httpx.HTTPTransport()
    transport._pool._network_backend = PinnedDNSBackend(pinned_ips)  # type: ignore[attr-defined]
    return httpx.Client(
        headers={"User-Agent": user_agent},
        timeout=timeout,
        follow_redirects=False,
        transport=transport,
    )

