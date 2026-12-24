"""Edge-path tests: research layer, CLI subcommands, and sitemap robustness."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pytest_httpserver import HTTPServer

from fractiskills.cli import main
from fractiskills.discover import fetch_sitemap_entries
from fractiskills.figures import figure_words_vs_pages
from fractiskills.models import try_load_json
from fractiskills.publication import _skill_catalog_table, bind_manuscript

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_fetch_sitemap_respects_robots_disallow() -> None:
    server = HTTPServer()
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    server.expect_request("/robots.txt").respond_with_data(
        "User-agent: *\nDisallow: /sitemap.xml\n"
    )
    server.expect_request("/sitemap.xml").respond_with_data(
        f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{base}/a</loc></url></urlset>",
        content_type="application/xml",
    )
    try:
        entries, notes = fetch_sitemap_entries(
            f"{base}/sitemap.xml",
            base_url=f"{base}/",
            user_agent="SitemapAgent/2.0",
            allow_private_hosts=True,
        )
        assert entries == []
        assert any("robots.txt disallows" in note for note in notes)
        sitemap_requests = [request for request, _ in server.log if request.path == "/sitemap.xml"]
        assert sitemap_requests == []
    finally:
        server.stop()


def test_fetch_sitemap_sends_user_agent_and_rate_limits(monkeypatch) -> None:
    server = HTTPServer()
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    server.expect_request("/robots.txt").respond_with_data(
        "User-agent: *\nAllow: /\n", content_type="text/plain"
    )
    server.expect_request("/sitemap2.xml").respond_with_data(
        f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{base}/a</loc></url></urlset>",
        content_type="application/xml",
    )
    server.expect_request("/sitemap.xml").respond_with_data(
        "", status=301, headers={"Location": "/sitemap2.xml"}
    )
    sleeps: list[float] = []
    monkeypatch.setattr(
        "fractiskills.request_policy.time.sleep", lambda seconds: sleeps.append(seconds)
    )
    try:
        entries, _ = fetch_sitemap_entries(
            f"{base}/sitemap.xml",
            base_url=f"{base}/",
            user_agent="SitemapAgent/2.0",
            allow_private_hosts=True,
            min_delay_seconds=0.25,
        )
        assert [str(entry["url"]) for entry in entries] == [f"{base}/a"]
        sitemap_requests = [
            request
            for request, _ in server.log
            if request.path in {"/sitemap.xml", "/sitemap2.xml"}
        ]
        assert len(sitemap_requests) == 2
        assert all(
            request.headers["User-Agent"] == "SitemapAgent/2.0" for request in sitemap_requests
        )
        assert len(sleeps) >= 2
        assert all(seconds >= 0.2 for seconds in sleeps)
    finally:
        server.stop()


def test_fetch_sitemap_follows_redirect() -> None:
    server = HTTPServer()
    server.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    server.expect_request("/sitemap2.xml").respond_with_data(
        f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{base}/a</loc></url></urlset>",
        content_type="application/xml",
    )
    server.expect_request("/sitemap.xml").respond_with_data(
        "", status=301, headers={"Location": "/sitemap2.xml"}
    )
    try:
        entries, _ = fetch_sitemap_entries(
            f"{base}/sitemap.xml",
            base_url=f"{base}/",
            user_agent="Test/0.1",
            allow_private_hosts=True,
        )
        assert [str(entry["url"]) for entry in entries] == [f"{base}/a"]
    finally:
        server.stop()


def test_fetch_sitemap_rejects_private_redirect_without_opt_in() -> None:
    server = HTTPServer()
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    server.expect_request("/sitemap2.xml").respond_with_data(
        f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{base}/a</loc></url></urlset>",
        content_type="application/xml",
    )
    server.expect_request("/sitemap.xml").respond_with_data(
        "", status=301, headers={"Location": "/sitemap2.xml"}
    )
    try:
        entries, notes = fetch_sitemap_entries(
            f"{base}/sitemap.xml",
            base_url=f"{base}/",
            user_agent="Test/0.1",
            respect_robots=False,
        )
        assert entries == []
        assert any("unsafe" in note for note in notes)
    finally:
        server.stop()


def test_fetch_sitemap_rejects_cross_origin_redirect() -> None:
    first = HTTPServer()
    second = HTTPServer()
    first.start()
    second.start()
    first_base = f"http://127.0.0.1:{first.port}"
    second_base = f"http://127.0.0.1:{second.port}"
    second.expect_request("/evil.xml").respond_with_data(
        f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{second_base}/a</loc></url></urlset>",
        content_type="application/xml",
    )
    first.expect_request("/robots.txt").respond_with_data(
        "User-agent: *\nAllow: /\n", content_type="text/plain"
    )
    first.expect_request("/sitemap.xml").respond_with_data(
        "", status=302, headers={"Location": f"{second_base}/evil.xml"}
    )
    try:
        entries, notes = fetch_sitemap_entries(
            f"{first_base}/sitemap.xml",
            base_url=f"{first_base}/",
            user_agent="Test/0.1",
            allow_private_hosts=True,
        )
        assert entries == []
        assert second.log == []
        assert any("cross-origin" in note for note in notes)
    finally:
        first.stop()
        second.stop()


def test_fetch_sitemap_rejects_oversized_response() -> None:
    server = HTTPServer()
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    server.expect_request("/sitemap.xml").respond_with_data(
        f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{base}/a</loc></url></urlset>",
        content_type="application/xml",
    )
    try:
        entries, notes = fetch_sitemap_entries(
            f"{base}/sitemap.xml",
            base_url=f"{base}/",
            user_agent="Test/0.1",
            max_response_bytes=32,
            respect_robots=False,
        )
        assert entries == []
        assert any("byte limit" in note for note in notes)
    finally:
        server.stop()


def test_fetch_sitemap_parse_error_raises() -> None:
    server = HTTPServer()
    server.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    server.expect_request("/sitemap.xml").respond_with_data(
        "<not-xml", content_type="application/xml"
    )
    try:
        with pytest.raises(ValueError, match="not parseable XML"):
            fetch_sitemap_entries(f"{base}/sitemap.xml", base_url=f"{base}/", user_agent="T/0.1")
    finally:
        server.stop()


def test_fetch_sitemap_rejects_unsafe_urls() -> None:
    server = HTTPServer()
    server.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    server.expect_request("/sitemap.xml").respond_with_data(
        '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>ftp://x.example/a</loc></url>"
        "<url><loc>https://other.example.com/foreign</loc></url></urlset>",
        content_type="application/xml",
    )
    try:
        entries, notes = fetch_sitemap_entries(
            f"{base}/sitemap.xml", base_url=f"{base}/", user_agent="T/0.1"
        )
        assert entries == []
        assert any("unsafe" in note for note in notes)
        assert any("cross-origin" in note for note in notes)
    finally:
        server.stop()


def test_try_load_missing_returns_none(tmp_path: Path) -> None:
    assert try_load_json(str(tmp_path / "missing.json")) is None


def test_bind_manuscript_rejects_unresolved_braces(tmp_path: Path) -> None:
    manuscript = tmp_path / "manuscript"
    manuscript.mkdir()
    (manuscript / "00_abstract.md").write_text(
        "# Abstract {#sec:abstract}\n\nKnown {{TOTAL_PAGES}} and stray {{lower_case}}.\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unresolved manuscript tokens"):
        bind_manuscript(
            manuscript_dir=str(manuscript),
            output_dir=str(tmp_path / "out"),
            variables={"TOTAL_PAGES": "5"},
        )


def test_figure_words_vs_pages_handles_mid_band_sections(tmp_path: Path) -> None:
    (tmp_path / "figures").mkdir()
    analysis = {
        "sections": [
            {"section": "A", "pages": 10, "words": 1000},
            {"section": "B", "pages": 11, "words": 1200},
        ]
    }
    path = figure_words_vs_pages(analysis, str(tmp_path))
    assert Path(path).is_file()


def test_skill_catalog_totals_keep_header_column_order() -> None:
    analysis = {
        "inventory": {"discovered_pages": 5},
        "skills": {
            "count": 2,
            "total_words": 1234,
            "records": [
                {
                    "area": "Core",
                    "skill": "a",
                    "source_urls": ["https://x/a"],
                    "word_count": 600,
                },
                {
                    "area": "Core",
                    "skill": "b",
                    "source_urls": ["https://x/b"],
                    "word_count": 634,
                },
            ],
        },
    }
    lines = _skill_catalog_table(analysis).splitlines()
    assert lines[0] == "| Section | Skill | Source page | Words |"
    assert lines[-1] == "| **Total** | **2** | **5** | **1234** |"


def test_cli_all_subcommands(run_env, spec_file, capsys) -> None:
    output = run_env / "out"
    skills = run_env / "skills"
    assert (
        main(
            [
                "run",
                "--spec",
                str(spec_file),
                "--output-dir",
                str(output),
                "--skills-dir",
                str(skills),
                "--allow-private",
                "--json",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert (
        main(
            [
                "analyze",
                "--spec",
                str(spec_file),
                "--output-dir",
                str(output),
                "--skills-dir",
                str(skills),
                "--json",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["discovered_pages"] >= 4

    assert (
        main(
            [
                "figures",
                "--spec",
                str(spec_file),
                "--output-dir",
                str(output),
                "--skills-dir",
                str(skills),
                "--json",
            ]
        )
        == 0
    )
    registry = json.loads(capsys.readouterr().out)
    assert len(registry) == 13

    assert (
        main(
            [
                "research",
                "--spec",
                str(spec_file),
                "--output-dir",
                str(output),
                "--json",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert (
        main(
            [
                "publish",
                "--spec",
                str(spec_file),
                "--output-dir",
                str(output),
                "--skills-dir",
                str(skills),
                "--json",
            ]
        )
        == 0
    )
    published = json.loads(capsys.readouterr().out)
    assert published["count"] >= 4

    assert main(["validate", "--spec", str(spec_file), "--skills-dir", str(skills), "--json"]) == 0
    validated = json.loads(capsys.readouterr().out)
    assert validated["failures"] == []
