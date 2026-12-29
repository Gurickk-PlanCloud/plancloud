"""Polite breadth-first web crawler with SSRF protection and robots.txt checks."""

from __future__ import annotations

import ipaddress
import re
import socket
import urllib.error
import urllib.request
import urllib.robotparser
from collections import deque
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

from . import database

USER_AGENT = "PlanCloudBot/1.0 (+https://plancloud.dev/bot)"
MAX_BODY_BYTES = 1_200_000  # 1.2 MB per page safety cap
TIMEOUT_SECONDS = 8.0


def _is_safe_public_url(url: str) -> tuple[bool, str]:
    """Validate URL scheme and block private, loopback, and link-local destinations."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, f"Blocked scheme: {parsed.scheme}"
    host = parsed.hostname
    if not host:
        return False, "Missing hostname"
    if host.lower() in ("localhost", "metadata.google.internal"):
        return False, f"Blocked internal host: {host}"
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        return False, f"DNS resolution failed for {host}: {exc}"

    for info in infos:
        ip_str = info[4][0]
        try:
            ip = ipaddress.ip_address(ip_str)
            if (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_multicast
                or ip.is_reserved
                or ip.is_unspecified
            ):
                return False, f"Blocked non-public IP: {ip_str}"
        except ValueError:
            return False, f"Invalid resolved IP: {ip_str}"
    return True, "ok"


def _canonicalize_url(url: str) -> str:
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return urlunparse((scheme, netloc, path, "", parsed.query, ""))


class _PageExtractor(HTMLParser):
    """Lightweight HTML parser extracting title, meta description, text, links, and OG image."""

    SKIP_TAGS = {"script", "style", "noscript", "svg", "iframe", "template"}

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.in_title = False
        self.skip_depth = 0
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.description = ""
        self.og_image = ""
        self.keywords = ""
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in self.SKIP_TAGS:
            self.skip_depth += 1
            return
        if t == "title" and self.skip_depth == 0:
            self.in_title = True
        elif t == "meta":
            name = attr_map.get("name", "").lower()
            prop = attr_map.get("property", "").lower()
            content = attr_map.get("content", "").strip()
            if (name == "description" or prop == "og:description") and content and not self.description:
                self.description = content
            elif prop == "og:image" and content and not self.og_image:
                self.og_image = urljoin(self.base_url, content)
            elif name == "keywords" and content:
                self.keywords = content
        elif t == "a":
            href = attr_map.get("href", "").strip()
            if href and not href.startswith(("#", "mailto:", "javascript:", "tel:")):
                abs_url = urljoin(self.base_url, href)
                p = urlparse(abs_url)
                if p.scheme in ("http", "https"):
                    self.links.append(_canonicalize_url(abs_url))

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS and self.skip_depth > 0:
            self.skip_depth -= 1
            return
        if t == "title":
            self.in_title = False

    def handle_data(self, data: str) -> None:
        if self.skip_depth > 0:
            return
        cleaned = re.sub(r"\s+", " ", data).strip()
        if not cleaned:
            return
        if self.in_title:
            self.title_parts.append(cleaned)
        else:
            self.text_parts.append(cleaned)


def _classify_category(url: str, title: str, text: str) -> str:
    low = f"{url} {title}".lower()
    if any(k in low for k in ("/docs", "docs.", "documentation", "reference", "guide", "api", "manual", "wiki")):
        return "docs"
    if any(k in low for k in ("/news", "news.", "/blog", "/press", "release", "launch", "2026/", "2025/")):
        return "news"
    return "web"


def _can_fetch_robots(url: str, cache: dict[str, urllib.robotparser.RobotFileParser | None]) -> bool:
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin not in cache:
        robots_url = f"{origin}/robots.txt"
        rp = urllib.robotparser.RobotFileParser()
        try:
            req = urllib.request.Request(robots_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                if resp.status == 200:
                    body = resp.read(65_536).decode("utf-8", errors="ignore")
                    rp.parse(body.splitlines())
                    cache[origin] = rp
                else:
                    cache[origin] = None
        except Exception:
            cache[origin] = None
    parser = cache[origin]
    if parser is None:
        return True
    try:
        return parser.can_fetch(USER_AGENT, url)
    except Exception:
        return True


def crawl_seed(
    seed_url: str,
    max_pages: int = 5,
    max_depth: int = 1,
    same_domain_only: bool = True,
    respect_robots: bool = True,
) -> dict[str, Any]:
    """Perform a bounded BFS crawl starting from seed_url and index extracted pages."""
    started_at = database.utc_now_iso()
    norm_seed = _canonicalize_url(seed_url)
    seed_host = (urlparse(norm_seed).hostname or "").lower()
    max_pages = max(1, min(25, int(max_pages)))
    max_depth = max(0, min(2, int(max_depth)))

    queue: deque[tuple[str, int]] = deque([(norm_seed, 0)])
    visited: set[str] = set()
    robots_cache: dict[str, urllib.robotparser.RobotFileParser | None] = {}
    indexed_docs: list[dict[str, Any]] = []
    log: list[str] = []
    pages_failed = 0

    while queue and len(indexed_docs) < max_pages:
        current_url, depth = queue.popleft()
        if current_url in visited:
            continue
        visited.add(current_url)

        safe, reason = _is_safe_public_url(current_url)
        if not safe:
            pages_failed += 1
            log.append(f"Skipped {current_url}: {reason}")
            continue

        if respect_robots and not _can_fetch_robots(current_url, robots_cache):
            pages_failed += 1
            log.append(f"Blocked by robots.txt: {current_url}")
            continue

        try:
            req = urllib.request.Request(
                current_url,
                headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain;q=0.9"},
            )
            with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/html" not in ctype and "text/plain" not in ctype:
                    log.append(f"Skipped non-text ({ctype}): {current_url}")
                    continue
                raw = resp.read(MAX_BODY_BYTES)
                charset = resp.headers.get_content_charset() or "utf-8"
                html_text = raw.decode(charset, errors="ignore")
        except Exception as exc:
            pages_failed += 1
            log.append(f"Failed {current_url}: {exc}")
            continue

        if "text/plain" in ctype:
            title = current_url.rsplit("/", 1)[-1] or current_url
            body = re.sub(r"\s+", " ", html_text).strip()
            summary = body[:210]
            links: list[str] = []
            og_image = ""
            keywords = ""
        else:
            extractor = _PageExtractor(current_url)
            extractor.feed(html_text)
            title = " ".join(extractor.title_parts).strip() or current_url
            body = " ".join(extractor.text_parts).strip()
            summary = extractor.description or body[:210]
            links = extractor.links
            og_image = extractor.og_image
            keywords = extractor.keywords

        if len(body) < 20:
            body = summary or title

        category = _classify_category(current_url, title, body)
        auto_tags = [t.strip() for t in keywords.split(",") if t.strip()][:6]
        if category not in auto_tags:
            auto_tags.append(category)
        auto_tags.append("crawled")

        doc = database.upsert_document(
            url=current_url,
            title=title[:180],
            summary=summary[:300],
            body=body[:20_000],
            category=category,
            tags=", ".join(auto_tags),
            image_url=og_image if og_image.startswith(("http://", "https://")) else "",
            source="crawl",
            outbound_links=links,
        )
        indexed_docs.append(doc)
        log.append(f"Indexed [{category}] {title[:70]} ({current_url})")

        if depth < max_depth:
            for link in links:
                if link in visited:
                    continue
                if same_domain_only and (urlparse(link).hostname or "").lower() != seed_host:
                    continue
                queue.append((link, depth + 1))

    pr_info = database.recompute_pagerank() if indexed_docs else {"nodes": 0, "edges": 0, "iterations": 0}
    status = "completed" if indexed_docs else "failed"
    job = database.record_crawl_job(
        seed_url=norm_seed,
        max_pages=max_pages,
        max_depth=max_depth,
        status=status,
        pages_indexed=len(indexed_docs),
        pages_failed=pages_failed,
        log=log,
        started_at=started_at,
    )
    return {
        "job": job,
        "indexed": indexed_docs,
        "pagerank": pr_info,
    }
