"""Documentation URL discovery engine: sitemap parsing and BFS internal link crawling."""

from collections import Counter, deque
from dataclasses import dataclass, field
import logging
import time
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree

import httpx
from bs4 import BeautifulSoup

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.services.robots import RobotsPolicyChecker
from app.services.security import (
    SSRFError,
    build_pinned_httpx_client,
    normalize_url,
    resolve_and_validate_url_ssrf,
)

logger = logging.getLogger(__name__)

SKIPPED_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".ico",
    ".css",
    ".js",
    ".woff",
    ".woff2",
    ".ttf",
    ".zip",
    ".tar",
    ".gz",
    ".mp4",
)


class RobotsBlockedError(AppError):
    """Raised when a target or redirect URL is disallowed by robots.txt."""

    def __init__(self, url: str) -> None:
        super().__init__(f"Disallowed by robots.txt: {url}", code="BLOCKED_BY_ROBOTS_TXT")
        self.url = url


@dataclass(frozen=True, slots=True)
class DiscoveredLink:
    """Represents a discovered and normalized documentation URL."""

    url: str
    normalized_url: str
    depth: int
    discovered_from_url: str | None
    discovery_method: str  # "seed" | "sitemap" | "link"


@dataclass(slots=True)
class DiscoveryReport:
    """Structured discovery output with candidate/accepted/rejected diagnostics."""

    links: list[DiscoveredLink] = field(default_factory=list)
    candidate_count: int = 0
    accepted_count: int = 0
    rejected_count: int = 0
    rejection_reasons: dict[str, int] = field(default_factory=dict)
    spa_detected: bool = False
    warnings: list[str] = field(default_factory=list)


class DiscoveryEngine:
    """Discovers documentation URLs via sitemaps and depth-bounded internal link crawling."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.Client | None = None,
        robots_checker: RobotsPolicyChecker | None = None,
        *,
        sleep_fn=time.sleep,
    ) -> None:
        self.settings = settings or get_settings()
        self._external_client = client
        self._robots = robots_checker
        self._sleep = sleep_fn
        self._pinned_ips: dict[str, str] = {}

    def _build_client(self) -> httpx.Client:
        return build_pinned_httpx_client(
            user_agent=self.settings.USER_AGENT,
            timeout=self.settings.DOWNLOAD_TIMEOUT_SECONDS,
            pinned_ips=self._pinned_ips,
        )

    def _safe_get(
        self,
        client: httpx.Client,
        url: str,
        *,
        allowed_domains: list[str] | None,
        robots: RobotsPolicyChecker,
        respect_robots_txt: bool,
        timeout: float,
    ) -> tuple[str, httpx.Response]:
        """Perform GET enforcing robots.txt, SSRF, and DNS-pinning on initial and redirect URLs."""
        current_url = url
        for _ in range(self.settings.MAX_REDIRECTS + 1):
            validated = resolve_and_validate_url_ssrf(current_url, allowed_domains=allowed_domains)
            if not robots.is_allowed(validated.url, respect_robots_txt=respect_robots_txt):
                raise RobotsBlockedError(validated.url)
            if validated.resolved_ip:
                self._pinned_ips[validated.hostname.lower()] = validated.resolved_ip

            # Keep original hostname URL so Host header, TLS SNI, and logs preserve hostname.
            resp = client.get(validated.url, timeout=timeout)
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location")
                if not location:
                    return validated.url, resp
                current_url = urljoin(validated.url, location)
                continue
            return validated.url, resp

        raise SSRFError(f"Exceeded maximum redirects ({self.settings.MAX_REDIRECTS}) at {url}")

    def parse_sitemap_xml(self, xml_bytes: bytes) -> tuple[list[str], list[str]]:
        """Parse sitemap XML into (page_urls, nested_sitemap_urls)."""
        page_urls: list[str] = []
        sitemap_urls: list[str] = []
        try:
            root = ElementTree.fromstring(xml_bytes)
        except ElementTree.ParseError as exc:
            logger.warning("Malformed sitemap XML: %s", exc)
            return page_urls, sitemap_urls

        tag_name = root.tag.split("}")[-1].lower()
        if tag_name == "sitemapindex":
            for loc in root.iter():
                if loc.tag.split("}")[-1].lower() == "loc" and loc.text:
                    sitemap_urls.append(loc.text.strip())
        elif tag_name == "urlset":
            for loc in root.iter():
                if loc.tag.split("}")[-1].lower() == "loc" and loc.text:
                    page_urls.append(loc.text.strip())
        return page_urls, sitemap_urls

    def _is_candidate_doc_url(self, url: str) -> bool:
        path = urlparse(url).path.lower()
        return not path.endswith(SKIPPED_EXTENSIONS)

    def discover_with_report(
        self,
        seed_url: str,
        *,
        allowed_domains: list[str] | None = None,
        max_depth: int = 2,
        max_pages: int = 100,
        respect_robots_txt: bool = True,
        include_sitemap: bool = True,
    ) -> DiscoveryReport:
        """Discover documentation URLs and return structured counts and rejection diagnostics."""
        domains = allowed_domains or [urlparse(seed_url).hostname or ""]
        resolve_and_validate_url_ssrf(seed_url, allowed_domains=domains)

        client = self._external_client or self._build_client()
        owns_client = self._external_client is None
        robots = self._robots or RobotsPolicyChecker(settings=self.settings, client=client)

        seen: set[str] = set()
        report = DiscoveryReport()
        rejections: Counter[str] = Counter()

        def _reject(reason: str) -> bool:
            report.rejected_count += 1
            rejections[reason] += 1
            return False

        def _add_link(raw_url: str, depth: int, parent: str | None, method: str) -> bool:
            report.candidate_count += 1
            if len(report.links) >= max_pages:
                return _reject("max_pages_reached")
            if not self._is_candidate_doc_url(raw_url):
                return _reject("skipped_extension")
            try:
                resolve_and_validate_url_ssrf(raw_url, allowed_domains=domains)
            except SSRFError:
                return _reject("ssrf_or_domain_blocked")
            if not robots.is_allowed(raw_url, respect_robots_txt=respect_robots_txt):
                return _reject("blocked_robots")

            norm = normalize_url(raw_url)
            if norm in seen:
                return _reject("duplicate_url")
            seen.add(norm)
            report.links.append(
                DiscoveredLink(
                    url=raw_url,
                    normalized_url=norm,
                    depth=depth,
                    discovered_from_url=parent,
                    discovery_method=method,
                )
            )
            report.accepted_count += 1
            return True

        try:
            seed_allowed = _add_link(seed_url, 0, None, "seed")
            if not seed_allowed and rejections.get("blocked_robots", 0) > 0:
                report.warnings.append(
                    f"Seed URL '{seed_url}' is disallowed by robots.txt for User-Agent '{self.settings.USER_AGENT}'."
                )

            # 1. Sitemap Discovery (enforces robots.txt BEFORE requesting any sitemap or nested sitemap)
            if include_sitemap and len(report.links) < max_pages:
                parsed = urlparse(seed_url)
                default_sitemap = f"{parsed.scheme}://{parsed.netloc}/sitemap.xml"
                sitemap_candidates = robots.get_sitemaps(seed_url) if respect_robots_txt else []
                if default_sitemap not in sitemap_candidates:
                    sitemap_candidates.append(default_sitemap)

                sitemap_queue: deque[str] = deque(sitemap_candidates)
                visited_sitemaps: set[str] = set()
                while sitemap_queue and len(report.links) < max_pages and len(visited_sitemaps) < 10:
                    sm_url = sitemap_queue.popleft()
                    if sm_url in visited_sitemaps:
                        continue
                    visited_sitemaps.add(sm_url)

                    # Enforce robots.txt before fetching sitemap URL
                    if not robots.is_allowed(sm_url, respect_robots_txt=respect_robots_txt):
                        rejections["blocked_robots"] += 1
                        report.rejected_count += 1
                        report.warnings.append(
                            f"Sitemap '{sm_url}' blocked by robots.txt and was not fetched."
                        )
                        continue

                    try:
                        final_sm_url, resp = self._safe_get(
                            client,
                            sm_url,
                            allowed_domains=domains,
                            robots=robots,
                            respect_robots_txt=respect_robots_txt,
                            timeout=15.0,
                        )
                        if resp.status_code == 200:
                            ctype = resp.headers.get("Content-Type", "").lower()
                            if (
                                "xml" in ctype
                                or resp.content.lstrip().startswith(b"<?xml")
                                or b"<urlset" in resp.content[:500]
                                or b"<sitemapindex" in resp.content[:500]
                            ):
                                pages, nested = self.parse_sitemap_xml(resp.content)
                                for p_url in pages:
                                    _add_link(p_url, 1, final_sm_url, "sitemap")
                                    if len(report.links) >= max_pages:
                                        break
                                for n_url in nested:
                                    if n_url not in visited_sitemaps:
                                        sitemap_queue.append(n_url)
                            else:
                                report.warnings.append(
                                    f"Sitemap '{final_sm_url}' returned non-XML Content-Type '{ctype or 'unknown'}'."
                                )
                        else:
                            report.warnings.append(
                                f"Sitemap '{sm_url}' returned HTTP {resp.status_code} (final: '{final_sm_url}')."
                            )
                    except RobotsBlockedError as exc:
                        rejections["blocked_robots"] += 1
                        report.rejected_count += 1
                        report.warnings.append(
                            f"Sitemap redirect target '{exc.url}' blocked by robots.txt and was not fetched."
                        )
                    except SSRFError as exc:
                        rejections["ssrf_or_domain_blocked"] += 1
                        report.rejected_count += 1
                        report.warnings.append(f"Sitemap '{sm_url}' blocked by SSRF policy: {exc.message}")
                    except Exception as exc:
                        logger.debug("Sitemap check skipped for %s: %s", sm_url, exc)

            # 2. Depth-bounded BFS HTML link discovery
            crawl_queue: deque[tuple[str, int]] = deque([(seed_url, 0)]) if seed_allowed else deque()
            crawled_pages: set[str] = set()

            while crawl_queue and len(report.links) < max_pages:
                current_url, depth = crawl_queue.popleft()
                norm_current = normalize_url(current_url)
                if norm_current in crawled_pages or depth >= max_depth:
                    continue
                crawled_pages.add(norm_current)

                try:
                    if self.settings.CRAWL_DELAY_SECONDS > 0 and len(crawled_pages) > 1:
                        self._sleep(self.settings.CRAWL_DELAY_SECONDS)
                    final_url, resp = self._safe_get(
                        client,
                        current_url,
                        allowed_domains=domains,
                        robots=robots,
                        respect_robots_txt=respect_robots_txt,
                        timeout=self.settings.DOWNLOAD_TIMEOUT_SECONDS,
                    )
                    if resp.status_code != 200:
                        report.warnings.append(f"Page '{current_url}' returned HTTP {resp.status_code}.")
                        continue
                    ctype = resp.headers.get("Content-Type", "").lower()
                    if "html" not in ctype and not resp.content.lstrip()[:200].lower().startswith((b"<html", b"<!doctype")):
                        continue

                    soup = BeautifulSoup(resp.text, "lxml")
                    anchors = soup.find_all("a", href=True)
                    if not anchors and soup.find("script", src=True):
                        report.spa_detected = True
                        report.warnings.append(
                            f"Page '{final_url}' contains 0 <a href> links and loads JS bundles (client-rendered SPA)."
                        )

                    for tag in anchors:
                        href = str(tag["href"]).strip()
                        if not href or href.startswith(("#", "mailto:", "javascript:")):
                            continue
                        abs_url = urljoin(final_url, href)
                        if _add_link(abs_url, depth + 1, final_url, "link"):
                            crawl_queue.append((abs_url, depth + 1))
                        if len(report.links) >= max_pages:
                            break
                except RobotsBlockedError as exc:
                    rejections["blocked_robots"] += 1
                    report.rejected_count += 1
                    report.warnings.append(f"Page redirect target '{exc.url}' blocked by robots.txt.")
                except SSRFError as exc:
                    rejections["ssrf_or_domain_blocked"] += 1
                    report.rejected_count += 1
                    report.warnings.append(f"Blocked redirect/URL from '{current_url}': {exc.message}")
                except Exception as exc:
                    logger.debug("Link discovery failed on %s: %s", current_url, exc)
        finally:
            if owns_client:
                client.close()

        report.rejection_reasons = dict(rejections)
        logger.info(
            "Discovery completed for %s | candidates=%d accepted=%d rejected=%d reasons=%s spa=%s",
            seed_url,
            report.candidate_count,
            report.accepted_count,
            report.rejected_count,
            report.rejection_reasons,
            report.spa_detected,
        )
        return report

    def discover(
        self,
        seed_url: str,
        *,
        allowed_domains: list[str] | None = None,
        max_depth: int = 2,
        max_pages: int = 100,
        respect_robots_txt: bool = True,
        include_sitemap: bool = True,
    ) -> list[DiscoveredLink]:
        """Discover documentation URLs starting from seed_url within depth/page limits."""
        return self.discover_with_report(
            seed_url,
            allowed_domains=allowed_domains,
            max_depth=max_depth,
            max_pages=max_pages,
            respect_robots_txt=respect_robots_txt,
            include_sitemap=include_sitemap,
        ).links
