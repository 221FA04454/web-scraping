"""RFC 9309-compliant robots.txt fetching, parsing, and crawl policy evaluation."""

from collections.abc import Iterable
from dataclasses import dataclass, field
import logging
import re
from urllib.parse import urlparse

import httpx

from app.core.config import Settings, get_settings
from app.services.security import SSRFError, validate_url_ssrf

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _RobotsRule:
    allow: bool
    pattern: str
    regex: re.Pattern[str]


@dataclass(slots=True)
class _RobotsGroup:
    user_agents: list[str] = field(default_factory=list)
    rules: list[_RobotsRule] = field(default_factory=list)


def _compile_robots_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a robots.txt path pattern supporting '*' wildcards and '$' end anchor."""
    end_anchor = pattern.endswith("$")
    core = pattern[:-1] if end_anchor else pattern
    parts = [re.escape(part) for part in core.split("*")]
    regex_str = "^" + ".*".join(parts) + ("$" if end_anchor else "")
    return re.compile(regex_str)


class _RFC9309RobotsRuleset:
    """RFC 9309 longest-match-wins robots.txt parser and evaluator."""

    def __init__(self, content: str | Iterable[str]) -> None:
        self.groups: list[_RobotsGroup] = []
        self.sitemaps: list[str] = []
        lines = content.splitlines() if isinstance(content, str) else list(content)
        self._parse(lines)

    def _parse(self, lines: list[str]) -> None:
        current_group: _RobotsGroup | None = None
        seen_rule_in_group = False

        for raw_line in lines:
            line = raw_line.split("#", 1)[0].strip()
            if not line or ":" not in line:
                continue
            field_name, value = line.split(":", 1)
            key = field_name.strip().lower()
            val = value.strip()

            if key == "sitemap":
                if val:
                    self.sitemaps.append(val)
                continue

            if key == "user-agent":
                if current_group is None or seen_rule_in_group:
                    current_group = _RobotsGroup()
                    self.groups.append(current_group)
                    seen_rule_in_group = False
                if val:
                    current_group.user_agents.append(val.lower())
                continue

            if key in ("allow", "disallow") and current_group is not None:
                seen_rule_in_group = True
                if not val:
                    # Empty Disallow: means allow all (no-op rule per RFC 9309)
                    continue
                current_group.rules.append(
                    _RobotsRule(
                        allow=(key == "allow"),
                        pattern=val,
                        regex=_compile_robots_pattern(val),
                    )
                )

    def _select_rules(self, user_agent: str) -> list[_RobotsRule]:
        ua_lower = user_agent.lower()
        best_len = -1
        best_rules: list[_RobotsRule] = []
        wildcard_rules: list[_RobotsRule] = []

        for group in self.groups:
            for agent in group.user_agents:
                if agent == "*":
                    wildcard_rules.extend(group.rules)
                elif agent in ua_lower and len(agent) > best_len:
                    best_len = len(agent)
                    best_rules = list(group.rules)

        return best_rules if best_len >= 0 else wildcard_rules

    def can_fetch(self, user_agent: str, url: str) -> bool:
        """Evaluate URL against selected group using RFC 9309 longest-match-wins."""
        rules = self._select_rules(user_agent)
        if not rules:
            return True

        parsed = urlparse(url)
        target = parsed.path or "/"
        if parsed.query:
            target = f"{target}?{parsed.query}"

        best_len = -1
        best_allow = True
        for rule in rules:
            if rule.regex.match(target):
                pat_len = len(rule.pattern)
                if pat_len > best_len or (pat_len == best_len and rule.allow):
                    best_len = pat_len
                    best_allow = rule.allow

        return best_allow


class RobotsPolicyChecker:
    """Fetches, caches, and evaluates robots.txt policies per origin."""

    def __init__(self, settings: Settings | None = None, client: httpx.Client | None = None) -> None:
        self.settings = settings or get_settings()
        self._client = client
        self._rulesets: dict[str, _RFC9309RobotsRuleset | None] = {}

    def _get_ruleset(self, url: str) -> _RFC9309RobotsRuleset | None:
        parsed = urlparse(url)
        origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        if origin in self._rulesets:
            return self._rulesets[origin]

        robots_url = f"{origin}/robots.txt"
        try:
            validate_url_ssrf(robots_url)
        except SSRFError:
            self._rulesets[origin] = None
            return None

        try:
            if self._client is not None:
                resp = self._client.get(robots_url, timeout=10.0)
            else:
                with httpx.Client(
                    headers={"User-Agent": self.settings.USER_AGENT},
                    timeout=10.0,
                    follow_redirects=False,
                ) as client:
                    resp = client.get(robots_url)

            if resp.status_code == 200:
                ruleset = _RFC9309RobotsRuleset(resp.text.splitlines())
                self._rulesets[origin] = ruleset
                return ruleset
            if resp.status_code in (401, 403):
                ruleset = _RFC9309RobotsRuleset(["User-agent: *", "Disallow: /"])
                self._rulesets[origin] = ruleset
                return ruleset
        except Exception as exc:
            logger.debug("Could not fetch robots.txt at %s: %s", robots_url, exc)

        self._rulesets[origin] = None
        return None

    def is_allowed(self, url: str, *, respect_robots_txt: bool = True) -> bool:
        """Return True if crawling the URL is permitted."""
        if not respect_robots_txt:
            return True
        ruleset = self._get_ruleset(url)
        if ruleset is None:
            return True
        return ruleset.can_fetch(self.settings.USER_AGENT, url)

    def get_sitemaps(self, url: str) -> list[str]:
        """Return any Sitemap URLs declared in the origin's robots.txt."""
        ruleset = self._get_ruleset(url)
        if ruleset is None:
            return []
        return list(ruleset.sitemaps)
