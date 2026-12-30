"""Page discovery: sitemap enumeration plus a bounded, robots-respecting crawl.

The discovery boundary owns these network touches:

1. ``GET <sitemap_url>`` — the site declares its own sitemap; parsed as XML.
2. One bounded breadth-first crawl through Skillarum's ``WebsiteCrawler``
   (same-origin only, robots respected, streamed, rate-limited) seeded with
   ``/`` and every sitemap URL so redirect aliases resolve to their canonical
   page during the union.
3. One exact-page resolution fetch per sitemap URL the BFS could not accept —
   the site declares canonical duplicates (``<link rel="canonical">``), so a
   sitemap URL that duplicates an accepted page becomes an alias of it.
   Resolution can recover identity, but it never follows additional links.

Everything else in FractiSkills consumes the persisted inventory.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from skillarum.crawler import CrawlError, HTTPFetcher, PageAbsent, WebsiteCrawler
from skillarum.models import PageRecord, SourceProfile
from skillarum.urls import is_public_http_url, normalize_url, resolve_url, same_origin

from .models import (
    PageEntry,
    ResponseTooLargeError,
    SiteInventory,
    SiteSpec,
    write_json_atomic,
)
from .profiles import (
    build_discovery_profile,
    build_resolve_profile,
    section_for_path,
    slug_for_path,
)
from .request_policy import RequestGate
from .request_policy import stream_get_bounded as _stream_get_bounded

_SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


@dataclass(frozen=True)
class _SitemapResult:
    """Keep acquisition failure distinct from an empty or filtered URL set."""

    entries: list[dict[str, object]]
    notes: list[str]
    incomplete: bool = False

    @classmethod
    def rejected(cls, reason: str) -> _SitemapResult:
        """Record a document-level rejection without losing the diagnostic."""
        return cls([], [reason], incomplete=True)


def fetch_sitemap_entries(
    sitemap_url: str,
    *,
    base_url: str,
    user_agent: str,
    timeout_seconds: float = 30.0,
    max_response_bytes: int = 3_000_000,
    allow_private_hosts: bool = False,
    min_delay_seconds: float = 0.0,
    respect_robots: bool = True,
) -> tuple[list[dict[str, object]], list[str]]:
    """Fetch and parse the sitemap XML into normalized, same-origin URL
    records, following at most one redirect hop manually.

    Redirect targets are validated for same-origin and public-host safety
    before being fetched; unsafe or oversized responses become notes.
    Unsafe, cross-origin, and non-numeric-priority entries are downgraded to
    notes rather than errors; unparseable XML raises :class:`ValueError`."""
    gate = RequestGate(
        user_agent=user_agent,
        min_delay_seconds=min_delay_seconds,
        timeout_seconds=timeout_seconds,
        max_response_bytes=max_response_bytes,
        allow_private_hosts=allow_private_hosts,
    )
    result = _read_sitemap(sitemap_url, base_url, gate, respect_robots=respect_robots)
    return result.entries, result.notes


def _sitemap_location(value: str) -> str | None:
    """Return None only for a deliberately excluded, non-HTTP scheme."""
    parsed = urlparse(value)
    if parsed.scheme and parsed.scheme not in {"http", "https"}:
        return None
    # A broken absolute URL must not disappear as an off-site entry. Accessing
    # port also checks the range and syntax before same_origin uses it.
    if (
        not parsed.hostname
        or parsed.port == 0
        or parsed.netloc.endswith(":")
        or re.search(r"[\s\\]|%(?![0-9a-fA-F]{2})", value)
    ):
        raise ValueError("malformed sitemap location")
    return normalize_url(value)


def _read_sitemap(
    sitemap_url: str, base_url: str, gate: RequestGate, *, respect_robots: bool = True
) -> _SitemapResult:
    """Fetch one bounded URL set and report whether discovery can rely on it."""
    with httpx.Client(
        headers={"User-Agent": gate.user_agent},
        timeout=gate.timeout_seconds,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        try:
            gate.prepare(sitemap_url, respect_robots=respect_robots)
            status_code, headers, body = _stream_get_bounded(
                client, sitemap_url, gate.max_response_bytes
            )
            if status_code in {301, 302, 303, 307, 308}:
                location = headers.get("location", "")
                if not location:
                    return _SitemapResult.rejected("sitemap redirect missing Location")
                try:
                    resolved = resolve_url(sitemap_url, location)
                except (TypeError, ValueError) as exc:
                    return _SitemapResult.rejected(
                        f"sitemap redirect rejected as unsafe: {location!r}: {exc}"
                    )
                if not same_origin(base_url, resolved):
                    return _SitemapResult.rejected(
                        f"sitemap redirect rejected as cross-origin: {resolved}"
                    )
                if not is_public_http_url(
                    resolved, allow_private=gate.allow_private_hosts, resolve_dns=True
                ):
                    return _SitemapResult.rejected(
                        f"sitemap redirect rejected as unsafe: {resolved}"
                    )
                gate.prepare(resolved, respect_robots=respect_robots)
                sitemap_url = resolved
                status_code, _, body = _stream_get_bounded(
                    client, sitemap_url, gate.max_response_bytes
                )
            if status_code != 200:
                return _SitemapResult.rejected(f"sitemap response rejected: HTTP {status_code}")
        except ResponseTooLargeError as exc:
            return _SitemapResult.rejected(f"sitemap response rejected: {exc}")
        except ValueError as exc:
            return _SitemapResult.rejected(f"sitemap request blocked by request policy: {exc}")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise ValueError(f"sitemap is not parseable XML: {sitemap_url}: {exc}") from exc
    if root.tag not in ("urlset", f"{_SITEMAP_NS}urlset"):
        return _SitemapResult.rejected("sitemap response rejected: expected a URL set")
    namespace = "" if root.tag == "urlset" else _SITEMAP_NS
    entries: list[dict[str, object]] = []
    notes: list[str] = []
    incomplete = False
    if (root.text or "").strip() or any((node.tail or "").strip() for node in root):
        notes.append("sitemap contains unexpected text in the URL set")
        incomplete = True
    for position, node in enumerate(root, start=1):
        if node.tag != f"{namespace}url":
            notes.append("sitemap contains an unsupported URL set element")
            incomplete = True
            continue
        if (
            (node.text or "").strip()
            or any((child.tail or "").strip() for child in node)
            or node.find(f".//{namespace}url") is not None
        ):
            notes.append(f"sitemap URL {position} contains unexpected text or nested URLs")
            incomplete = True
            continue
        locations = node.findall(f"{namespace}loc")
        if not locations or not (locations[0].text or "").strip():
            notes.append("sitemap URL has no location")
            incomplete = True
            continue
        if len(locations) != 1 or len(locations[0]):
            notes.append(f"sitemap URL {position} must have one text-only location")
            incomplete = True
            continue
        try:
            loc = _sitemap_location((locations[0].text or "").strip())
        except ValueError:
            notes.append(f"sitemap URL {position} has a malformed location")
            incomplete = True
            continue
        if loc is None:
            notes.append(f"sitemap URL rejected as unsafe: unsupported scheme at {position}")
            continue
        if not same_origin(base_url, loc):
            notes.append(f"sitemap URL rejected as cross-origin: {loc}")
            continue
        priority_node = node.find(f"{namespace}priority")
        changefreq_node = node.find(f"{namespace}changefreq")
        priority: float | None = None
        if priority_node is not None and (priority_node.text or "").strip():
            try:
                priority = float(priority_node.text or "")
            except ValueError:
                notes.append(f"sitemap URL has non-numeric priority: {loc}")
        entries.append(
            {
                "url": loc,
                "priority": priority,
                "changefreq": (changefreq_node.text or "").strip() or None
                if changefreq_node is not None
                else None,
            }
        )
    return _SitemapResult(entries, notes, incomplete=incomplete)


@dataclass
class _TraversalEvidence:
    """Retain observations independently of which page wins canonical selection."""

    max_depth: int
    visited: dict[str, int] = field(default_factory=dict)
    required: dict[str, int] = field(default_factory=dict)
    present: set[str] = field(default_factory=set)
    absent: set[str] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)

    def record_page(self, page: PageRecord, body: bytes) -> None:
        """Check the actual response before a repeated fetch can replace it."""
        if page.status_code != 200 or not body.strip():
            self.warnings.append(
                f"incomplete page response: HTTP {page.status_code}, "
                f"{len(body)} bytes at {page.final_url}"
            )
        if page.canonical_url:
            self.present.add(page.canonical_url)
        # Discovery includes every allowed link. Even an exact retry can
        # reveal a child the original breadth-first crawl failed to visit.
        child_depth = page.depth + 1
        if child_depth <= self.max_depth:
            for link in page.links:
                self.required[link] = min(child_depth, self.required.get(link, child_depth))

    def check(self) -> None:
        """Evaluate both orders of disagreement after collecting all retries."""
        for url in sorted(self.present & self.absent):
            self.warnings.append(f"conflicting page success and absence: {url}")
        for url, depth in self.required.items():
            if url not in self.visited or self.visited[url] > depth:
                self.warnings.append(f"link not followed by depth {depth}: {url}")


class _DiscoveryCrawler(WebsiteCrawler):
    """Observe parsed pages before Skillarum drops canonical duplicates."""

    def __init__(self, profile: SourceProfile, evidence: _TraversalEvidence) -> None:
        super().__init__(profile)
        self.evidence = evidence
        self.absent_urls: set[str] = set()

    def _parse_page(self, requested_url: str, response: httpx.Response, depth: int) -> PageRecord:
        # Only the breadth-first crawl can satisfy a traversal requirement.
        # A real absence is a completed visit, even though parsing raises.
        if self.profile.crawl.follow_links:
            self.evidence.visited[requested_url] = depth
        urls = {requested_url, normalize_url(str(response.url))}
        # Skillarum fetches one page at a time. Walk back from this response
        # to its initial GET, retaining intermediate redirect spellings too.
        if isinstance(self.fetcher, HTTPFetcher):
            for event in reversed(self.fetcher.events):
                if event.get("kind") == "page":
                    break
                if event.get("kind") == "redirect" and event.get("status") == "received":
                    urls.add(str(event["url"]))
        try:
            page = super()._parse_page(requested_url, response, depth)
        except PageAbsent:
            # An empty single-URL crawl raises without returning a bundle.
            # Only a terminal page 404/410, never a robots failure, gets here.
            self.absent_urls.add(requested_url)
            self.evidence.absent.update(urls)
            raise
        self.evidence.present.update(urls)
        self.evidence.record_page(page, response.content)
        return page


def _resolve_alias_chain(alias_map: dict[str, str], url: str) -> str:
    """Follow alias links from ``url`` to a fixed point, guarding against
    cycles; the last unmapped URL wins."""
    seen: set[str] = set()
    current = url
    while current in alias_map and current not in seen:
        seen.add(current)
        current = alias_map[current]
    return current


def _page_info(page) -> dict[str, object]:  # noqa: ANN001 - PageRecord contract
    """Project a Skillarum page record onto the (title, depth, links) dict
    discover_site merges across duplicate identities."""
    return {
        "title": page.title,
        "depth": int(page.depth),
        "links": tuple(page.links),
    }


def _canonical_from_duplicate(url: str, fetch_entries: dict) -> str:
    """Recover the declared canonical URL of a duplicate-rejected page from
    its cached fetch content; empty string when none can be recovered.

    The crawler rejects a request whose canonical/final identity it has
    already accepted, so the alias target exists only in the cached HTML.
    """
    entry = fetch_entries.get(url)
    if entry is None or not entry.content:
        return ""
    soup = BeautifulSoup(entry.content, "html.parser")
    canonical_node = soup.select_one('link[rel~="canonical"][href]')
    if canonical_node is None:
        return ""
    try:
        return resolve_url(url, str(canonical_node.get("href")))
    except (TypeError, ValueError):
        return ""


def discover_site(
    spec: SiteSpec,
    *,
    output_dir: str,
    allow_private_hosts: bool = False,
) -> tuple[SiteInventory, str]:
    """Run discovery and persist the inventory.

    Every declared sitemap URL ends up either represented in the inventory
    (directly, via an alias, or via a resolution fetch) or recorded as a
    warning note. A rejected sitemap, interrupted crawl or unresolved page
    makes the inventory incomplete. Confirmed absences remain removals.
    Returns the inventory and the persisted JSON path.
    """
    gate = RequestGate(
        user_agent=spec.user_agent,
        max_response_bytes=spec.crawl_max_response_bytes,
        allow_private_hosts=allow_private_hosts,
        min_delay_seconds=spec.crawl_min_delay_seconds,
    )
    sitemap = _read_sitemap(spec.sitemap_url, spec.base_url, gate)
    sitemap_notes = list(sitemap.notes)
    sitemap_urls = [str(entry["url"]) for entry in sitemap.entries]
    sitemap_meta = {str(entry["url"]): entry for entry in sitemap.entries}

    profile = build_discovery_profile(spec, tuple(sitemap_urls), allow_private_hosts)
    evidence = _TraversalEvidence(profile.crawl.max_depth)
    with _DiscoveryCrawler(profile, evidence) as crawler:
        bundle = crawler.crawl(profile.targets[0])
        events = [dict(event) for event in bundle.events]
        fetch_entries = dict(crawler.fetch_cache)
    absent_seeds = set(sitemap_urls).intersection(bundle.absent_urls)
    seed_identities = {
        page.canonical_url or page.final_url for page in bundle.pages if page.depth == 0
    }

    # The request budget can expire on the final queued URL, leaving only a warning.
    incomplete = (
        sitemap.incomplete
        or bundle.incomplete
        or any("limit reached" in warning for warning in bundle.warnings)
    )

    alias_map: dict[str, str] = {}
    for event in events:
        if event.get("kind") == "redirect":
            source, location = str(event.get("url", "")), str(event.get("location", ""))
            if source and location:
                alias_map.setdefault(source, location)

    pages: dict[str, dict[str, object]] = {}
    for page in bundle.pages:
        identity = str(page.canonical_url or page.final_url)
        current = pages.get(identity)
        if current is None:
            pages[identity] = _page_info(page)
            continue
        if page.title and not current.get("title"):
            current["title"] = page.title
        current["depth"] = min(int(current["depth"]), int(page.depth))
        current["links"] = tuple(sorted(set(current["links"]) | set(page.links)))  # type: ignore[union-attr]

    accepted_final_urls = {str(page.final_url) for page in bundle.pages} | {
        str(page.canonical_url) for page in bundle.pages if page.canonical_url
    }
    for page in bundle.pages:
        identity = str(page.canonical_url or page.final_url)
        requested = str(page.requested_url)
        if requested != identity:
            # Any accepted page reached under a different URL spelling (a
            # canonical duplicate, redirect stub, or trailing-slash variant)
            # becomes an alias of the identity it was accepted as.
            alias_map.setdefault(requested, identity)

    # Duplicate-rejected requests carry their canonical only inside the
    # crawler's fetch cache; recover it so canonical-declared duplicates
    # (a landing page reached under two spellings) fold onto the page they
    # duplicate.
    for event in events:
        if event.get("kind") != "duplicate":
            continue
        url = str(event.get("url", ""))
        if not url or url in alias_map or url in pages:
            continue
        candidate = _canonical_from_duplicate(url, fetch_entries)
        if candidate in pages:
            alias_map.setdefault(url, candidate)

    for requested in {str(page.requested_url) for page in bundle.pages}:
        if requested in sitemap_urls:
            resolved = _resolve_alias_chain(alias_map, requested)
            if resolved != requested:
                alias_map.setdefault(requested, resolved)

    # Resolve sitemap URLs the BFS could not accept: each is either a declared
    # canonical duplicate (an alias of an accepted page) or a page of its own.
    uncovered = [
        url
        for url in sitemap_meta
        if url not in pages and _resolve_alias_chain(alias_map, url) not in pages
    ]
    confirmed_absences: set[str] = set()
    for url in uncovered:
        resolve_profile = build_resolve_profile(spec, url, allow_private_hosts=allow_private_hosts)
        resolver = None
        try:
            resolver = _DiscoveryCrawler(resolve_profile, evidence)
            with resolver:
                resolve_bundle = resolver.crawl(resolve_profile.targets[0])
        except (CrawlError, httpx.HTTPError, ValueError) as exc:
            sitemap_notes.append(f"sitemap URL could not be fetched: {url}: {exc}")
            if url in absent_seeds and resolver is not None and url in resolver.absent_urls:
                confirmed_absences.add(url)
            else:
                incomplete = True
            continue
        if resolve_bundle.incomplete:
            incomplete = True
            sitemap_notes.extend(resolve_bundle.warnings)
        if not resolve_bundle.pages:
            sitemap_notes.append(f"sitemap URL produced no page: {url}")
            continue
        page = resolve_bundle.pages[0]
        identity = str(page.canonical_url or page.final_url)
        if identity not in pages:
            pages[identity] = _page_info(page)
            accepted_final_urls.add(str(page.final_url))
        alias_map[url] = identity

    evidence.check()
    resolved_aliases = {url: _resolve_alias_chain(alias_map, url) for url in alias_map}
    # Only an emitted page or its resolved aliases establish sitemap coverage.
    covered_sitemap: dict[str, str] = {}
    entries: list[PageEntry] = []
    for identity, info in sorted(pages.items()):
        identity = str(identity)
        parsed = urlparse(identity)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        aliases = sorted(
            url
            for url, target in resolved_aliases.items()
            if target == identity and url != identity
        )
        sitemap_hits = sorted(url for url in sitemap_urls if url == identity or url in aliases)
        via_sitemap = bool(sitemap_hits)
        via_crawl = identity in accepted_final_urls
        if not (via_sitemap or via_crawl):
            continue
        meta = sitemap_meta.get(identity)
        if meta is None:
            for url in sitemap_hits:
                if url in sitemap_meta:
                    meta = sitemap_meta[url]
                    break
        for url in sitemap_hits:
            covered_sitemap[url] = identity
        entries.append(
            PageEntry(
                url=identity,
                path=path,
                section=section_for_path(path),
                via_sitemap=via_sitemap,
                via_crawl=via_crawl,
                title=str(info["title"]) if info["title"] else None,
                sitemap_priority=meta["priority"] if meta else None,  # type: ignore[arg-type]
                sitemap_changefreq=str(meta["changefreq"])  # type: ignore[arg-type]
                if meta and meta.get("changefreq")  # type: ignore[union-attr]
                else None,
                crawl_depth=int(info["depth"]),  # type: ignore[arg-type]
                links=tuple(str(link) for link in info["links"]),  # type: ignore[arg-type]
                alias_urls=tuple(aliases),
            )
        )

    # Every seed needs either a consistent removal or a successful traversal
    # at the original depth. A later alias or exact fetch may restore a page
    # without following its links. Never infer traversal from coverage alone.
    for url in sitemap_meta:
        if url not in covered_sitemap:
            sitemap_notes.append(f"sitemap URL not represented in inventory: {url}")
            if url in confirmed_absences:
                continue
        if url in absent_seeds or covered_sitemap.get(url) not in seed_identities:
            evidence.warnings.append(
                f"incomplete sitemap traversal, links not followed at seed depth: {url}"
            )

    # Merge entries whose path identity collides after query routing (for
    # example a UI-flag query on the same route): the first URL stays the
    # page, the others become recorded aliases of it.
    by_slug: dict[str, PageEntry] = {}
    merged_entries: list[PageEntry] = []
    for entry in entries:
        slug = slug_for_path(entry.path)
        keeper = by_slug.get(slug)
        if keeper is None:
            by_slug[slug] = entry
            merged_entries.append(entry)
            continue
        alias = entry.url
        sitemap_notes.append(f"path alias merged: {alias} -> {keeper.url}")
        merged_aliases = set(keeper.alias_urls) | {alias} | set(entry.alias_urls)
        merged_aliases.discard(keeper.url)
        depth_candidates = [d for d in (keeper.crawl_depth, entry.crawl_depth) if d is not None]
        replacement = PageEntry(
            url=keeper.url,
            path=keeper.path,
            section=keeper.section,
            via_sitemap=keeper.via_sitemap or entry.via_sitemap,
            via_crawl=keeper.via_crawl or entry.via_crawl,
            title=keeper.title or entry.title,
            sitemap_priority=(
                keeper.sitemap_priority
                if keeper.sitemap_priority is not None
                else entry.sitemap_priority
            ),
            sitemap_changefreq=keeper.sitemap_changefreq or entry.sitemap_changefreq,
            crawl_depth=min(depth_candidates) if depth_candidates else None,
            links=tuple(sorted(set(keeper.links) | set(entry.links))),
            alias_urls=tuple(sorted(merged_aliases)),
        )
        by_slug[slug] = replacement
        merged_entries[merged_entries.index(keeper)] = replacement

    inventory = SiteInventory(
        base_url=spec.base_url,
        sitemap_url=spec.sitemap_url,
        generated_at=datetime.now(UTC).isoformat(),
        entries=tuple(merged_entries),
        sitemap_url_count=len(sitemap_urls),
        crawl_accepted_count=len(bundle.pages),
        crawl_warnings=tuple(dict.fromkeys((*bundle.warnings, *evidence.warnings, *sitemap_notes))),
        incomplete=incomplete or bool(evidence.warnings),
    )
    output_path = f"{output_dir}/data/inventory.json"
    write_json_atomic(output_path, inventory.to_dict())
    return inventory, output_path


__all__ = [
    "discover_site",
    "fetch_sitemap_entries",
    "section_for_path",
]
