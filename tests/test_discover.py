"""Discovery tests against a real local fixture HTTP server."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import yaml
from pytest_httpserver import HTTPServer

from fractiskills.discover import discover_site, fetch_sitemap_entries
from fractiskills.models import SiteSpec


def _fixture_spec(httpserver: HTTPServer, sitemap: str = "/sitemap.xml") -> SiteSpec:
    return SiteSpec(
        profile_id="fixture",
        profile_name="Fixture",
        base_url=httpserver.url_for("/"),
        sitemap_url=httpserver.url_for(sitemap),
        user_agent="FractiSkills-Test/0.1",
        discovery_min_delay_seconds=0,
        crawl_min_delay_seconds=0,
    )


def test_discover_unions_sitemap_and_crawl(fixture_inventory) -> None:
    inventory, _, _ = fixture_inventory
    urls = {entry.url for entry in inventory.entries}
    # Homepage and blog pages come from both the sitemap and the crawl.
    assert any(url.endswith("/blog/a") for url in urls)
    assert any(url.endswith("/blog/b") for url in urls)
    # Every entry records honest provenance.
    for entry in inventory.entries:
        assert entry.via_sitemap or entry.via_crawl
    assert inventory.sitemap_url_count == 6  # cross-origin entry rejected
    assert inventory.crawl_accepted_count >= 4


def test_discover_records_redirect_alias(fixture_inventory) -> None:
    inventory, _, _ = fixture_inventory
    blog_a = next(e for e in inventory.entries if e.url.endswith("/blog/a"))
    assert blog_a.via_sitemap is True
    # /old-page is a sitemap URL that redirects onto /blog/a: alias, not page.
    aliases = {alias for entry in inventory.entries for alias in entry.alias_urls}
    assert any(alias.endswith("/old-page") for alias in aliases)
    assert not any(
        url.endswith("/old-page") and url not in aliases
        for url in {e.url for e in inventory.entries}
    )


def test_discover_preserves_query_identity(fixture_inventory) -> None:
    inventory, _, _ = fixture_inventory
    reader = next(e for e in inventory.entries if e.path.startswith("/reader.html"))
    assert reader.path == "/reader.html?id=doc1"
    assert reader.section == "Core"
    assert reader.title == "Reader Shell"


def test_discover_rejects_cross_origin_sitemap_entry(fixture_inventory) -> None:
    inventory, _, _ = fixture_inventory
    assert all("other.example.com" not in entry.url for entry in inventory.entries)
    assert any("cross-origin" in warning for warning in inventory.crawl_warnings)


def test_discover_is_complete_for_fixture(fixture_inventory) -> None:
    inventory, _, _ = fixture_inventory
    assert inventory.incomplete is False


@pytest.mark.parametrize(
    ("path", "warning"),
    [
        ("/blocked", "robots.txt disallows"),
        ("/redirect-blocked", "robots.txt disallows"),
        ("/cross-origin", "cross-origin"),
        ("/unsafe", "unsafe"),
        ("/no-location", "missing Location"),
        ("/two-hops", "HTTP 302"),
        ("/redirect-large", "byte limit"),
        ("/partial", "HTTP 206"),
        ("/index", "expected a URL set"),
        ("/unsupported", "unsupported URL set element"),
        ("/broken", "no location"),
        ("/text", "unexpected text"),
    ],
)
def test_rejected_sitemap_makes_discovery_incomplete(httpserver, tmp_path, path, warning) -> None:
    httpserver.expect_request("/robots.txt").respond_with_data(
        "User-agent: *\nDisallow: /blocked\n"
    )
    httpserver.expect_request("/").respond_with_data("<p>Home</p>", content_type="text/html")
    for route, location in (
        ("/redirect-blocked", "/blocked"),
        ("/cross-origin", "https://other.example.com/sitemap.xml"),
        ("/unsafe", "ftp://other.example.com/sitemap.xml"),
        ("/two-hops", "/redirect-blocked"),
        ("/redirect-large", "/large"),
    ):
        httpserver.expect_request(route).respond_with_data(
            "<urlset/>", status=302, headers={"Location": location}
        )
    httpserver.expect_request("/no-location").respond_with_data("<urlset/>", status=302)
    httpserver.expect_request("/large").respond_with_data("<urlset/>" + " " * 512)
    httpserver.expect_request("/partial").respond_with_data("<urlset/>", status=206)
    httpserver.expect_request("/index").respond_with_data("<sitemapindex/>")
    httpserver.expect_request("/unsupported").respond_with_data("<urlset><urlset/></urlset>")
    httpserver.expect_request("/broken").respond_with_data("<urlset><url/></urlset>")
    httpserver.expect_request("/text").respond_with_data("<urlset>/hidden</urlset>")
    inventory, _ = discover_site(
        replace(_fixture_spec(httpserver, path), crawl_max_response_bytes=512),
        output_dir=str(tmp_path),
        allow_private_hosts=True,
    )
    assert [page.path for page in inventory.entries] == ["/"]
    assert inventory.incomplete
    assert any(warning in note for note in inventory.crawl_warnings)
    assert all(request.path != "/blocked" for request, _ in httpserver.log)


@pytest.mark.parametrize(("status", "error"), [(503, httpx.HTTPStatusError), (200, ValueError)])
def test_fatal_sitemap_errors_preserve_previous_inventory(
    httpserver, tmp_path, status, error
) -> None:
    spec = _fixture_spec(httpserver)
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/").respond_with_data("<p>Home</p>", content_type="text/html")
    httpserver.expect_oneshot_request("/sitemap.xml").respond_with_data("<urlset/>")
    _, path = discover_site(spec, output_dir=str(tmp_path), allow_private_hosts=True)
    before = Path(path).read_bytes()
    httpserver.expect_request("/sitemap.xml").respond_with_data("<invalid", status=status)
    with pytest.raises(error):
        discover_site(spec, output_dir=str(tmp_path), allow_private_hosts=True)
    assert Path(path).read_bytes() == before


def test_filtered_sitemap_entries_do_not_invalidate_discovery(httpserver, tmp_path) -> None:
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/").respond_with_data("<p>Home</p>", content_type="text/html")
    httpserver.expect_request("/sitemap.xml").respond_with_data(
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>ftp://other.example.com/a</loc></url>"
        "<url><loc>https://other.example.com/b</loc></url></urlset>"
    )
    inventory, _ = discover_site(
        _fixture_spec(httpserver), output_dir=str(tmp_path), allow_private_hosts=True
    )
    assert inventory.sitemap_url_count == 0
    assert inventory.crawl_warnings and not inventory.incomplete


@pytest.mark.parametrize(
    ("location", "warning"),
    [
        ("<loc>   </loc>", "no location"),
        ("<loc>/hidden</loc>", "malformed location"),
        ("<loc>//example.org/hidden</loc>", "malformed location"),
        ("<loc>https:///hidden</loc>", "malformed location"),
        ("<loc>http://:80/hidden</loc>", "malformed location"),
        ("<loc>http://[::1/hidden</loc>", "malformed location"),
        ("<loc>http://example.org:bad/hidden</loc>", "malformed location"),
        ("<loc>http://example.org:0/hidden</loc>", "malformed location"),
        ("<loc>http://example.org:/hidden</loc>", "malformed location"),
        ("<loc>http://example.org/bad path</loc>", "malformed location"),
        ("<loc>http://example.org/bad%2</loc>", "malformed location"),
        ("<loc>http://user@example.org/hidden</loc>", "malformed location"),
        ("<loc>{home}</loc><loc>{home}hidden</loc>", "one text-only location"),
        ("<loc>{home}<path>hidden</path></loc>", "one text-only location"),
        ("<loc>{home}</loc>/hidden", "unexpected text"),
        ("<loc>{home}</loc><url><loc>{home}hidden</loc></url>", "nested URLs"),
    ],
)
def test_malformed_location_preserves_valid_entries_and_flags_loss(
    httpserver, tmp_path, location, warning
) -> None:
    home = httpserver.url_for("/")
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/").respond_with_data("<p>Home</p>", content_type="text/html")
    httpserver.expect_request("/sitemap.xml").respond_with_data(
        f"<urlset><url><loc>{home}</loc></url><url>{location.format(home=home)}</url></urlset>"
    )
    inventory, _ = discover_site(
        _fixture_spec(httpserver), output_dir=str(tmp_path), allow_private_hosts=True
    )
    assert inventory.incomplete and inventory.sitemap_url_count == 1
    assert [page.url for page in inventory.entries if page.via_sitemap] == [home]
    assert any(warning in note for note in inventory.crawl_warnings)


@pytest.mark.parametrize(
    ("status", "content_type", "limits", "incomplete"),
    [
        (403, "text/html", {}, True),
        (404, "text/html", {}, False),
        (410, "text/html", {}, False),
        (200, "application/pdf", {}, True),
        (200, "application/json", {}, True),
        (200, "text/html", {"discovery_max_pages": 1}, True),
        (200, "text/html", {"discovery_max_requests": 2}, True),
    ],
)
def test_crawl_only_page_loss_and_limits(
    httpserver, tmp_path, status, content_type, limits, incomplete
) -> None:
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/sitemap.xml").respond_with_data("<urlset/>")
    httpserver.expect_request("/").respond_with_data(
        '<p>Home</p><a href="/linked">Next</a>', content_type="text/html"
    )
    httpserver.expect_request("/linked").respond_with_data(
        "<p>Next</p>", status=status, content_type=content_type
    )
    inventory, _ = discover_site(
        replace(_fixture_spec(httpserver), **limits),
        output_dir=str(tmp_path),
        allow_private_hosts=True,
    )
    assert [page.path for page in inventory.entries] == ["/"]
    assert inventory.incomplete is incomplete
    if limits:
        assert any("limit reached" in note for note in inventory.crawl_warnings)
    if content_type != "text/html":
        assert any("non-HTML response" in note for note in inventory.crawl_warnings)


@pytest.mark.parametrize(
    ("status", "body"),
    [(200, ""), (200, " \n "), (204, ""), (206, "<p>Prefix</p>")],
)
def test_incomplete_redirect_destination(httpserver, tmp_path, status, body) -> None:
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/sitemap.xml").respond_with_data("<urlset/>")
    httpserver.expect_request("/").respond_with_data(
        "", status=302, headers={"Location": "/landing"}
    )
    httpserver.expect_request("/landing").respond_with_data(
        body, status=status, content_type="text/html"
    )
    inventory, _ = discover_site(
        _fixture_spec(httpserver), output_dir=str(tmp_path), allow_private_hosts=True
    )
    assert inventory.incomplete
    assert any(f"HTTP {status}" in note and "/landing" in note for note in inventory.crawl_warnings)


def test_later_redirect_cannot_overwrite_a_blank_response(httpserver, tmp_path) -> None:
    parent = httpserver.url_for("/parent")
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/sitemap.xml").respond_with_data(
        f"<urlset><url><loc>{parent}</loc></url></urlset>"
    )
    httpserver.expect_request("/").respond_with_data(
        '<a href="/legacy">Legacy</a>', content_type="text/html"
    )
    httpserver.expect_request("/legacy").respond_with_data(
        "", status=302, headers={"Location": "/parent"}
    )
    httpserver.expect_oneshot_request("/parent").respond_with_data("  ", content_type="text/html")
    httpserver.expect_oneshot_request("/parent").respond_with_data(
        "<p>Restored</p>", content_type="text/html"
    )
    inventory, _ = discover_site(
        _fixture_spec(httpserver), output_dir=str(tmp_path), allow_private_hosts=True
    )
    assert sum(req.path == "/parent" for req, _ in httpserver.log) == 2
    assert inventory.incomplete
    assert f"incomplete page response: HTTP 200, 2 bytes at {parent}" in inventory.crawl_warnings


def test_partial_duplicate_is_not_hidden_by_canonical_alias(httpserver, tmp_path) -> None:
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/sitemap.xml").respond_with_data("<urlset/>")
    httpserver.expect_request("/").respond_with_data(
        '<a href="/alias">Alias</a>', content_type="text/html"
    )
    httpserver.expect_request("/alias").respond_with_data(
        '<link rel="canonical" href="/">', status=206, content_type="text/html"
    )
    inventory, _ = discover_site(
        _fixture_spec(httpserver), output_dir=str(tmp_path), allow_private_hosts=True
    )
    assert inventory.incomplete and [page.path for page in inventory.entries] == ["/"]
    assert any("HTTP 206" in note and "/alias" in note for note in inventory.crawl_warnings)


def test_partial_exact_resolution_does_not_restore_completeness(httpserver, tmp_path) -> None:
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/").respond_with_data("<p>Home</p>", content_type="text/html")
    hidden = httpserver.url_for("/hidden")
    httpserver.expect_request("/sitemap.xml").respond_with_data(
        f"<urlset><url><loc>{hidden}</loc></url></urlset>"
    )
    httpserver.expect_oneshot_request("/hidden").respond_with_data("", status=404)
    httpserver.expect_request("/hidden").respond_with_data(
        "<p>Prefix</p>", status=206, content_type="text/html"
    )
    inventory, _ = discover_site(
        _fixture_spec(httpserver), output_dir=str(tmp_path), allow_private_hosts=True
    )
    assert len([request for request, _ in httpserver.log if request.path == "/hidden"]) == 2
    assert inventory.incomplete and {page.path for page in inventory.entries} == {"/", "/hidden"}
    assert any("HTTP 206" in note and hidden in note for note in inventory.crawl_warnings)


@pytest.mark.parametrize("initial_status", [404, 410])
@pytest.mark.parametrize(
    ("retry_status", "warning"),
    [(200, "links not followed"), (403, "HTTP 403"), (404, None), (410, None)],
)
def test_absent_sitemap_page_requires_consistent_retry(
    httpserver, tmp_path, initial_status, retry_status, warning
) -> None:
    parent = httpserver.url_for("/parent")
    child = httpserver.url_for("/child")
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/").respond_with_data("<p>Home</p>", content_type="text/html")
    httpserver.expect_request("/sitemap.xml").respond_with_data(
        f"<urlset><url><loc>{parent}</loc></url></urlset>"
    )
    httpserver.expect_oneshot_request("/parent").respond_with_data("", status=initial_status)
    httpserver.expect_request("/parent").respond_with_data(
        '<article>Parent <a href="/child">Child</a></article>' if retry_status == 200 else "",
        status=retry_status,
        content_type="text/html",
    )
    httpserver.expect_request("/child").respond_with_data("<p>Child</p>", content_type="text/html")
    inventory, _ = discover_site(
        _fixture_spec(httpserver), output_dir=str(tmp_path), allow_private_hosts=True
    )
    requests = [request.path for request, _ in httpserver.log]
    assert requests.count("/parent") == 2 and "/child" not in requests
    pages = {page.path: page for page in inventory.entries}
    if retry_status == 200:
        assert set(pages) == {"/", "/parent"}
        assert pages["/parent"].links == (child,)
    else:
        assert set(pages) == {"/"}
    assert inventory.incomplete is (warning is not None)
    if warning:
        assert any(warning in note and parent in note for note in inventory.crawl_warnings)


@pytest.mark.parametrize(
    ("home_link", "max_depth", "child_depth", "incomplete"),
    [("", 1, None, True), ("/bridge", 2, 2, True), ("/child", 1, 1, False), ("", 0, None, False)],
)
def test_canonical_duplicate_cannot_hide_skipped_links(
    httpserver, tmp_path, home_link, max_depth, child_depth, incomplete
) -> None:
    alias = httpserver.url_for("/alias")
    child = httpserver.url_for("/child")
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/sitemap.xml").respond_with_data(
        f"<urlset><url><loc>{alias}</loc></url></urlset>"
    )
    httpserver.expect_request("/").respond_with_data(
        f'<a href="{home_link}">Next</a>' if home_link else "<p>Home</p>", content_type="text/html"
    )
    httpserver.expect_request("/alias").respond_with_data(
        '<link rel="canonical" href="/"><article><a href="/child">Child</a></article>',
        content_type="text/html",
    )
    httpserver.expect_request("/bridge").respond_with_data(
        '<a href="/child">Child</a>', content_type="text/html"
    )
    httpserver.expect_request("/child").respond_with_data(
        '<a href="/grandchild">Grandchild</a>', content_type="text/html"
    )
    inventory, _ = discover_site(
        replace(_fixture_spec(httpserver), discovery_max_depth=max_depth),
        output_dir=str(tmp_path),
        allow_private_hosts=True,
    )
    pages = {page.path: page for page in inventory.entries}
    assert pages["/"].alias_urls == (alias,)
    assert (pages["/child"].crawl_depth if "/child" in pages else None) == child_depth
    assert "/grandchild" not in pages
    assert inventory.incomplete is incomplete
    assert (f"link not followed by depth 1: {child}" in inventory.crawl_warnings) is incomplete


@pytest.mark.parametrize(
    ("same_identity", "new_link"), [(True, False), (False, False), (True, True)]
)
def test_exact_alias_resolution_must_match_a_traversed_seed(
    httpserver, tmp_path, same_identity, new_link
) -> None:
    seed = httpserver.url_for("/seed")
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/sitemap.xml").respond_with_data(
        f"<urlset><url><loc>{seed}</loc></url></urlset>"
    )
    httpserver.expect_request("/").respond_with_data("<p>Home</p>", content_type="text/html")
    # The initial redirect produces a canonical duplicate of the home page.
    httpserver.expect_oneshot_request("/seed").respond_with_data(
        "", status=302, headers={"Location": "/variant"}
    )
    duplicate = '<link rel="canonical" href="/"><p>Home</p>'
    httpserver.expect_request("/variant").respond_with_data(duplicate, content_type="text/html")
    body = duplicate if same_identity else "<p>Different page</p>"
    if new_link:
        body += '<a href="/child">Unvisited child</a>'
    httpserver.expect_oneshot_request("/seed").respond_with_data(body, content_type="text/html")
    inventory, _ = discover_site(
        _fixture_spec(httpserver), output_dir=str(tmp_path), allow_private_hosts=True
    )
    paths = [request.path for request, _ in httpserver.log]
    assert paths.count("/seed") == 2 and "/child" not in paths
    assert inventory.incomplete is (not same_identity or new_link)
    if same_identity:
        assert inventory.entries[0].alias_urls == (seed,)
    else:
        assert any("seed depth" in note and seed in note for note in inventory.crawl_warnings)
    if new_link:
        assert any(
            "link not followed" in note and "/child" in note for note in inventory.crawl_warnings
        )


@pytest.mark.parametrize("absent_first", [True, False])
@pytest.mark.parametrize("success", ["canonical", "duplicate", "redirect"])
def test_crawl_only_alias_conflicts_in_either_order(
    httpserver, tmp_path, absent_first, success
) -> None:
    # Neither queued URL is a sitemap seed. The two paths meet only at a
    # canonical identity, a discarded duplicate, or an intermediate redirect.
    shared = httpserver.url_for("/shared")
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/sitemap.xml").respond_with_data("<urlset/>")
    httpserver.expect_request("/").respond_with_data(
        '<a href="/a">A</a><a href="/b">B</a>', content_type="text/html"
    )
    for path, absent in (("/a", absent_first), ("/b", not absent_first)):
        if not absent and success == "canonical":
            httpserver.expect_request(path).respond_with_data(
                '<link rel="canonical" href="/shared"><p>Live</p>', content_type="text/html"
            )
            continue
        httpserver.expect_request(path).respond_with_data(
            "", status=302, headers={"Location": "/shared"}
        )
        target = httpserver.expect_oneshot_request("/shared")
        if absent:
            target.respond_with_data("", status=410)
        elif success == "duplicate":
            target.respond_with_data(
                '<link rel="canonical" href="/"><p>Home</p>', content_type="text/html"
            )
        else:
            target.respond_with_data("", status=302, headers={"Location": "/live"})
            httpserver.expect_request("/live").respond_with_data(
                "<p>Live</p>", content_type="text/html"
            )

    inventory, _ = discover_site(
        _fixture_spec(httpserver), output_dir=str(tmp_path), allow_private_hosts=True
    )
    visits = [req.path for req, _ in httpserver.log if req.path in {"/a", "/b"}]
    assert visits == ["/a", "/b"]
    assert inventory.incomplete
    assert f"conflicting page success and absence: {shared}" in inventory.crawl_warnings


@pytest.mark.parametrize(
    ("live", "terminal_status", "warning"),
    [(True, 410, "conflicting page success"), (False, 403, "HTTP 403"), (False, 410, None)],
)
def test_absence_retry_checks_redirect_destination(
    httpserver, tmp_path, live, terminal_status, warning
) -> None:
    seed = httpserver.url_for("/seed")
    target = httpserver.url_for("/target")
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/sitemap.xml").respond_with_data(
        f"<urlset><url><loc>{seed}</loc></url></urlset>"
    )
    httpserver.expect_request("/").respond_with_data(
        '<a href="/target">Live</a>' if live else "<p>Home</p>", content_type="text/html"
    )
    httpserver.expect_oneshot_request("/seed").respond_with_data("", status=404)
    httpserver.expect_oneshot_request("/seed").respond_with_data(
        "", status=301, headers={"Location": "/target"}
    )
    if live:
        httpserver.expect_oneshot_request("/target").respond_with_data(
            "<p>Live</p>", content_type="text/html"
        )
    httpserver.expect_oneshot_request("/target").respond_with_data("", status=terminal_status)
    inventory, _ = discover_site(
        _fixture_spec(httpserver), output_dir=str(tmp_path), allow_private_hosts=True
    )
    statuses = [resp.status_code for req, resp in httpserver.log if req.path == "/target"]
    assert statuses == ([200, terminal_status] if live else [terminal_status])
    assert inventory.incomplete is (warning is not None)
    if warning:
        assert any(warning in note and target in note for note in inventory.crawl_warnings)


def test_robots_failure_cannot_confirm_a_sitemap_page_removal(httpserver, tmp_path) -> None:
    parent = httpserver.url_for("/parent")
    # Permit sitemap acquisition and the crawl, then block exact resolution.
    for _ in range(2):
        httpserver.expect_oneshot_request("/robots.txt").respond_with_data(
            "User-agent: *\nAllow: /\n"
        )
    httpserver.expect_request("/robots.txt").respond_with_data("", status=410)
    httpserver.expect_request("/sitemap.xml").respond_with_data(
        f"<urlset><url><loc>{parent}</loc></url></urlset>"
    )
    httpserver.expect_request("/").respond_with_data("<p>Home</p>", content_type="text/html")
    httpserver.expect_request("/parent").respond_with_data("", status=404)
    inventory, _ = discover_site(
        _fixture_spec(httpserver), output_dir=str(tmp_path), allow_private_hosts=True
    )
    assert inventory.incomplete
    assert any("robots.txt" in note and parent in note for note in inventory.crawl_warnings)
    assert sum(request.path == "/parent" for request, _ in httpserver.log) == 1


@pytest.mark.parametrize(("status", "incomplete"), [(403, True), (410, False)])
def test_redirect_without_a_page_is_not_a_covered_alias(
    httpserver, tmp_path, status, incomplete
) -> None:
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/").respond_with_data("<p>Home</p>", content_type="text/html")
    alias = httpserver.url_for("/alias")
    httpserver.expect_request("/sitemap.xml").respond_with_data(
        f"<urlset><url><loc>{alias}</loc></url></urlset>"
    )
    httpserver.expect_request("/alias").respond_with_data(
        "", status=301, headers={"Location": "/target"}
    )
    httpserver.expect_request("/target").respond_with_data("", status=status)
    inventory, _ = discover_site(
        _fixture_spec(httpserver), output_dir=str(tmp_path), allow_private_hosts=True
    )
    assert inventory.incomplete is incomplete
    assert any(f"not represented in inventory: {alias}" in w for w in inventory.crawl_warnings)


def test_fetch_sitemap_entries_reports_bad_priority(fixture_site: str) -> None:
    server = HTTPServer()
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    server.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    server.expect_request("/sitemap.xml").respond_with_data(
        f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{base}/a</loc><priority>not-a-number</priority></url></urlset>",
        content_type="application/xml",
    )
    try:
        entries, notes = fetch_sitemap_entries(
            f"{base}/sitemap.xml", base_url=f"{base}/", user_agent="Test/0.1"
        )
        assert len(entries) == 1
        assert entries[0]["priority"] is None
        assert any("non-numeric priority" in note for note in notes)
    finally:
        server.stop()


def test_discover_handles_unreachable_sitemap_url(fixture_site: str, tmp_path: Path) -> None:
    """A sitemap URL that 404s becomes a recorded note, never a fake page."""
    server = HTTPServer()
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    server.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    server.expect_request("/sitemap.xml").respond_with_data(
        f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{base}/gone</loc></url>"
        f"<url><loc>{base}/blog/a</loc></url></urlset>",
        content_type="application/xml",
    )
    server.expect_request("/blog/a").respond_with_data(
        "<html><head><title>A</title></head><body><article>alpha</article></body></html>",
        content_type="text/html",
    )
    spec_data = {
        "id": "gone",
        "name": "Gone",
        "base_url": f"{base}/",
        "sitemap_url": f"{base}/sitemap.xml",
        "discovery": {"min_delay_seconds": 0.0},
        "crawl": {"min_delay_seconds": 0.0},
    }
    spec_path = tmp_path / "gone.yaml"
    spec_path.write_text(yaml.safe_dump(spec_data))
    try:
        inventory, _ = discover_site(
            SiteSpec.load(str(spec_path)),
            output_dir=str(tmp_path / "out"),
            allow_private_hosts=True,
        )
        urls = {entry.url for entry in inventory.entries}
        assert f"{base}/blog/a" in urls
        assert f"{base}/gone" not in urls
        assert any("could not be fetched" in w for w in inventory.crawl_warnings)
    finally:
        server.stop()
