"""Page discovery: sitemap enumeration plus a bounded, robots-respecting crawl.

The discovery boundary owns these network touches:

1. ``GET <sitemap_url>`` — the site declares its own sitemap; parsed as XML.
2. One bounded breadth-first crawl through Skillarum's ``WebsiteCrawler``
   (same-origin only, robots respected, streamed, rate-limited) seeded with
   ``/`` and every sitemap URL so redirect aliases resolve to their canonical
   page during the union.
3. One exact-page resolution fetch per sitemap URL the BFS could not accept —
   the site declares canonical duplicates (``<link rel="canonical">``), so a
   sitemap URL that duplicates an accepted page becomes an alias of it, and
   only genuinely unfetchable URLs are recorded as notes.

Everything else in FractiSkills consumes the persisted inventory.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from skillarum.crawler import CrawlError, WebsiteCrawler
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

_SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


def _stream_get_bounded(
    client: httpx.Client,
    url: str,
    max_response_bytes: int,
) -> tuple[int, httpx.Headers, bytes]:
    """GET one URL without following redirects, streaming at most
    ``max_response_bytes`` bytes and rejecting an oversized declared
    ``Content-Length`` before reading the body."""
    with client.stream("GET", url, follow_redirects=False) as response:
        if response.status_code >= 400:
            response.raise_for_status()
        declared = response.headers.get("content-length")
        if declared:
            try:
                declared_bytes = int(declared)
            except ValueError:
                declared_bytes = None
            if declared_bytes is not None and declared_bytes > max_response_bytes:
                raise ResponseTooLargeError(f"response exceeds byte limit: {url}")
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_bytes():
            total += len(chunk)
            if total > max_response_bytes:
                raise ResponseTooLargeError(f"response exceeds byte limit: {url}")
            chunks.append(chunk)
        return response.status_code, response.headers, b"".join(chunks)


def fetch_sitemap_entries(
    sitemap_url: str,
    *,
    base_url: str,
    user_agent: str,
    timeout_seconds: float = 30.0,
    max_response_bytes: int = 3_000_000,
    allow_private_hosts: bool = False,
) -> tuple[list[dict[str, object]], list[str]]:
    """Fetch and parse the sitemap XML into normalized, same-origin URL
    records, following at most one redirect hop manually.

    Redirect targets are validated for same-origin and public-host safety
    before being fetched; unsafe or oversized responses become notes.
    Unsafe, cross-origin, and non-numeric-priority entries are downgraded to
    notes rather than errors; unparseable XML raises :class:`ValueError`."""
    notes: list[str] = []
    with httpx.Client(
        headers={"User-Agent": user_agent},
        timeout=timeout_seconds,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        try:
            status_code, headers, body = _stream_get_bounded(
                client, sitemap_url, max_response_bytes
            )
            if status_code in {301, 302, 303, 307, 308}:
                location = headers.get("location", "")
                if location:
                    try:
                        resolved = resolve_url(sitemap_url, location)
                    except ValueError as exc:
                        notes.append(f"sitemap redirect rejected as unsafe: {location!r}: {exc}")
                        return [], notes
                    if not same_origin(base_url, resolved):
                        notes.append(f"sitemap redirect rejected as cross-origin: {resolved}")
                        return [], notes
                    if not is_public_http_url(
                        resolved,
                        allow_private=allow_private_hosts,
                        resolve_dns=True,
                    ):
                        notes.append(f"sitemap redirect rejected as unsafe: {resolved}")
                        return [], notes
                    sitemap_url = resolved
                    _, _, body = _stream_get_bounded(client, sitemap_url, max_response_bytes)
        except ResponseTooLargeError as exc:
            notes.append(f"sitemap response rejected: {exc}")
            return [], notes
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise ValueError(f"sitemap is not parseable XML: {sitemap_url}: {exc}") from exc
    entries: list[dict[str, object]] = []
    for node in root.iter():
        if not node.tag.endswith("url"):
            continue
        loc_node = node.find(f"{_SITEMAP_NS}loc")
        if loc_node is None or not (loc_node.text or "").strip():
            continue
        try:
            loc = normalize_url((loc_node.text or "").strip())
        except ValueError:
            notes.append(f"sitemap URL rejected as unsafe: {loc_node.text!r}")
            continue
        if not same_origin(base_url, loc):
            notes.append(f"sitemap URL rejected as cross-origin: {loc}")
            continue
        priority_node = node.find(f"{_SITEMAP_NS}priority")
        changefreq_node = node.find(f"{_SITEMAP_NS}changefreq")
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
    return entries, notes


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
    warning note; ``incomplete`` is set only when the crawler reports a page
    or request limit. Returns the inventory and the persisted JSON path.
    """
    sitemap_entries, sitemap_notes = fetch_sitemap_entries(
        spec.sitemap_url,
        base_url=spec.base_url,
        user_agent=spec.user_agent,
        max_response_bytes=spec.crawl_max_response_bytes,
        allow_private_hosts=allow_private_hosts,
    )
    sitemap_urls = [str(entry["url"]) for entry in sitemap_entries]
    sitemap_meta = {str(entry["url"]): entry for entry in sitemap_entries}

    profile = build_discovery_profile(spec, tuple(sitemap_urls), allow_private_hosts)
    with WebsiteCrawler(profile) as crawler:
        bundle = crawler.crawl(profile.targets[0])
        events = [dict(event) for event in bundle.events]
        fetch_entries = dict(crawler.fetch_cache)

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
    covered_sitemap = {url for url in sitemap_urls if url in alias_map or url in pages}
    uncovered = [
        url
        for url in sitemap_urls
        if url not in covered_sitemap and _resolve_alias_chain(alias_map, url) not in pages
    ]
    for url in uncovered:
        resolve_profile = build_resolve_profile(spec, url, allow_private_hosts=allow_private_hosts)
        try:
            with WebsiteCrawler(resolve_profile) as crawler:
                resolve_bundle = crawler.crawl(resolve_profile.targets[0])
        except (CrawlError, httpx.HTTPError, ValueError) as exc:
            sitemap_notes.append(f"sitemap URL could not be fetched: {url}: {exc}")
            continue
        if not resolve_bundle.pages:
            sitemap_notes.append(f"sitemap URL produced no page: {url}")
            continue
        page = resolve_bundle.pages[0]
        identity = str(page.canonical_url or page.final_url)
        if identity not in pages:
            pages[identity] = _page_info(page)
            accepted_final_urls.add(str(page.final_url))
        alias_map.setdefault(url, identity)

    resolved_aliases = {url: _resolve_alias_chain(alias_map, url) for url in alias_map}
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
            covered_sitemap.add(url)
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
    for url in sitemap_urls:
        if url not in covered_sitemap:
            sitemap_notes.append(f"sitemap URL not represented in inventory: {url}")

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
        crawl_warnings=tuple(dict.fromkeys(bundle.warnings)) + tuple(sitemap_notes),
        incomplete=any("limit reached" in warning for warning in bundle.warnings),
    )
    output_path = f"{output_dir}/data/inventory.json"
    write_json_atomic(output_path, inventory.to_dict())
    return inventory, output_path


__all__ = [
    "discover_site",
    "fetch_sitemap_entries",
    "section_for_path",
]
