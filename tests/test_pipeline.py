"""End-to-end pipeline test on the fixture site: render, publish, research."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from skillarum.render import validate_skill_package

from fractiskills.analysis import build_analysis
from fractiskills.cli import main
from fractiskills.figures import build_figures
from fractiskills.models import (
    BindingSpec,
    PageEntry,
    SiteInventory,
    SiteSpec,
    load_json,
    write_json_atomic,
)
from fractiskills.pipeline import publish_skills, render_site
from fractiskills.publication import build_research_package

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path: Path):
    inventory, output_dir, _ = fixture_inventory
    summary = render_site(
        inventory,
        loaded_spec,
        output_dir=output_dir,
        evidence_origin="fixture",
        allow_private_hosts=True,
    )
    skills_dir = str(tmp_path / "skills")
    receipt = publish_skills(output_dir, skills_dir)
    return inventory, output_dir, summary, receipt


def test_render_publishes_one_skill_per_page(loaded_spec, fixture_inventory, tmp_path) -> None:
    inventory, _, summary, receipt = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    assert all(run.ok for run in summary.runs)
    assert sum(len(run.rendered) for run in summary.runs) == len(inventory.entries)
    assert receipt["count"] == len(inventory.entries)
    assert summary.evidence_origin == "fixture"


def test_published_packages_validate_and_carry_provenance(
    loaded_spec, fixture_inventory, tmp_path
) -> None:
    _, output_dir, _, receipt = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    for skill in receipt["skills"]:
        package_root = Path(receipt["skills_dir"]) / skill["area"] / skill["skill"]
        validate_skill_package(package_root / "SKILL.md")
        manifest = load_json(str(package_root / "manifest.json"))
        assert manifest["source_urls"]
        assert manifest["profile_id"].startswith("fixturesite-")


def test_augmented_skill_carries_document(loaded_spec, fixture_inventory, tmp_path) -> None:
    _, _, _, receipt = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    reader = next(s for s in receipt["skills"] if s["target_id"] == "reader-html-id-doc1")
    skill_md = (
        Path(receipt["skills_dir"]) / reader["area"] / reader["skill"] / "SKILL.md"
    ).read_text(encoding="utf-8")
    assert "Document One · Real Paper" in skill_md
    assert "Dynamic document retrieved from" in skill_md


def test_publish_reconciles_stale_packages(loaded_spec, fixture_inventory, tmp_path) -> None:
    _, output_dir, _, receipt = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    skills_root = Path(receipt["skills_dir"])
    stale = skills_root / "Core" / "Stale-Thing"
    stale.mkdir(parents=True, exist_ok=True)
    (stale / "SKILL.md").write_text("---\nname: stale\n---\nbody\n", encoding="utf-8")
    publish_skills(output_dir, str(skills_root))
    assert not stale.exists()


@pytest.mark.parametrize("incomplete", [False, True])
def test_rerender_excludes_removed_page_from_publish_and_index(
    loaded_spec, fixture_inventory, tmp_path, incomplete
) -> None:
    inventory, output_dir, _, first = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    before = _publication_snapshot(output_dir, first["skills_dir"])
    removed = next(entry for entry in inventory.entries if entry.path == "/blog/b")
    old = next(skill for skill in first["skills"] if removed.url in skill["source_urls"])
    relative = Path(old["area"]) / old["skill"]
    reduced = replace(
        inventory,
        entries=tuple(e for e in inventory.entries if e != removed),
        incomplete=incomplete,
    )
    write_json_atomic(f"{output_dir}/data/inventory.json", reduced.to_dict())
    summary = render_site(
        reduced,
        loaded_spec,
        output_dir=output_dir,
        evidence_origin="fixture",
        allow_private_hosts=True,
        force_process=True,
    )
    assert all(run.ok for run in summary.runs)
    assert sum(len(run.rendered) for run in summary.runs) == len(reduced.entries)
    # Leave a complete old package alongside the current render, including in recovery mode.
    stale = Path(output_dir) / "skills" / relative
    destination = Path(first["skills_dir"]) / relative
    shutil.copytree(destination, stale, dirs_exist_ok=True)
    for allow_partial in (False, True):
        if incomplete and not allow_partial:
            with pytest.raises(ValueError, match="inventory is incomplete"):
                publish_skills(output_dir, first["skills_dir"])
            assert _publication_snapshot(output_dir, first["skills_dir"]) == before
            continue
        receipt = publish_skills(output_dir, first["skills_dir"], allow_partial=allow_partial)
        assert receipt["count"] == len(reduced.entries)
        assert not destination.exists()
        index = load_json(receipt["index_path"])
        assert {item["target_id"] for item in index["skills"]} == {
            item["target_id"] for item in first["skills"] if item != old
        }
        assert stale.is_dir()


def _fixture_pipeline_args(httpserver, tmp_path: Path) -> tuple[str, str, list[str]]:
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    spec = SiteSpec(
        profile_id="fixture",
        profile_name="Fixture",
        base_url=httpserver.url_for("/"),
        sitemap_url=httpserver.url_for("/sitemap.xml"),
        user_agent="FractiSkills-Test/0.1",
        discovery_min_delay_seconds=0,
        crawl_min_delay_seconds=0,
        crawl_max_response_bytes=512,
        discovery_max_depth=1,
    )
    spec_path = tmp_path / "fixture.yaml"
    spec_path.write_text(yaml.safe_dump(spec.to_dict()), encoding="utf-8")
    output = str(tmp_path / "out")
    skills = str(tmp_path / "skills")
    args = ["--spec", str(spec_path), "--output-dir", output, "--skills-dir", skills]
    return output, skills, args


@pytest.mark.parametrize(
    ("problem", "warning"),
    [
        ("oversize", "byte limit"),
        ("relative-location", "malformed location"),
        ("partial-page", "HTTP 206"),
    ],
)
def test_incomplete_discovery_preserves_publication_until_complete_rerun(
    httpserver, tmp_path, monkeypatch, capsys, problem, warning
) -> None:
    """A smaller successful render cannot authorize removals after losing a discovery source."""
    monkeypatch.chdir(tmp_path)
    output, skills, args = _fixture_pipeline_args(httpserver, tmp_path)
    httpserver.expect_request("/hidden").respond_with_data(
        "<html><head><title>Hidden</title></head><body><article>"
        "This page is still available.</article></body></html>",
        content_type="text/html",
    )
    hidden = httpserver.url_for("/hidden")
    prefix = "<html><head><title>Home</title></head><body><article>Welcome to the fixture."
    suffix = "</article></body></html>"
    via_link = problem == "partial-page"
    link = '<a href="/hidden">Next</a>' if via_link else ""
    home = prefix + link + suffix
    urlset = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    empty = f"{urlset}</urlset>"
    sitemap = empty if via_link else f"{urlset}<url><loc>{hidden}</loc></url></urlset>"
    discover = ["discover", *args, "--allow-private"]
    render = ["render", *args, "--evidence-origin", "fixture", "--refresh", "--force-process"]
    data = Path(output) / "data"
    httpserver.expect_oneshot_request("/sitemap.xml").respond_with_data(sitemap)
    for command in (discover, render):
        httpserver.expect_oneshot_request("/").respond_with_data(home, content_type="text/html")
        assert main(command) == 0
    first = publish_skills(output, skills)
    assert first["count"] == 2
    assert any(hidden in skill["source_urls"] for skill in first["skills"])
    before = _publication_snapshot(output, skills)
    previous_summary = (data / "render_summary.json").read_bytes()
    capsys.readouterr()

    if problem == "oversize":
        sitemap += " " * 512
    elif problem == "relative-location":
        sitemap = sitemap.replace(hidden, "/hidden")
    httpserver.expect_oneshot_request("/sitemap.xml").respond_with_data(sitemap)
    httpserver.expect_oneshot_request("/").respond_with_data(
        prefix if via_link else home, status=206 if via_link else 200, content_type="text/html"
    )
    assert main(["run", *args, "--allow-private", "--evidence-origin", "fixture"]) == 1
    assert "discovery is incomplete" in capsys.readouterr().out
    assert (data / "render_summary.json").read_bytes() == previous_summary
    assert _publication_snapshot(output, skills) == before
    reduced = SiteInventory.from_dict(load_json(str(data / "inventory.json")))
    assert reduced.incomplete and [page.path for page in reduced.entries] == ["/"]
    assert any(warning in note for note in reduced.crawl_warnings)
    # A healthy exact-page render does not follow the link missed during discovery.
    httpserver.expect_oneshot_request("/").respond_with_data(home, content_type="text/html")
    assert main(render) == 0
    (run,) = load_json(str(data / "render_summary.json"))["runs"]
    assert run["ok"] and len(run["rendered"]) == 1
    with pytest.raises(ValueError, match="inventory is incomplete"):
        publish_skills(output, skills)
    assert _publication_snapshot(output, skills) == before

    # With a complete home page and empty sitemap the unlinked page can be retired.
    httpserver.expect_request("/").respond_with_data(prefix + suffix, content_type="text/html")
    httpserver.expect_oneshot_request("/sitemap.xml").respond_with_data(empty)
    assert main(discover) == 0
    assert main(render) == 0
    final = publish_skills(output, skills)
    assert final["count"] == 1
    assert len(list(Path(skills).glob("*/*/SKILL.md"))) == 1
    assert [item["source_urls"] for item in final["skills"]] == [[httpserver.url_for("/")]]
    assert len(load_json(final["index_path"])["skills"]) == 1


@pytest.mark.parametrize(
    ("recovery", "after_absence"),
    [
        ("exact", [("/parent", 200)]),
        ("blocked", [("/parent", 403)]),
        ("redirect", [("/legacy", 302), ("/parent", 200)]),
        ("canonical", [("/legacy", 200)]),
    ],
)
def test_inconsistent_sitemap_absence_preserves_crawl_only_child(
    httpserver, tmp_path, monkeypatch, capsys, recovery, after_absence
) -> None:
    monkeypatch.chdir(tmp_path)
    output, skills, args = _fixture_pipeline_args(httpserver, tmp_path)
    discover = ["discover", *args, "--allow-private"]
    render = ["render", *args, "--evidence-origin", "fixture", "--refresh", "--force-process"]
    data = Path(output) / "data"
    parent = httpserver.url_for("/parent")
    child = httpserver.url_for("/child")
    httpserver.expect_request("/sitemap.xml").respond_with_data(
        f"<urlset><url><loc>{parent}</loc></url></urlset>"
    )
    via_alias = recovery in {"redirect", "canonical"}
    link = '<a href="/legacy">Legacy</a>' if via_alias else ""
    httpserver.expect_request("/").respond_with_data(
        f"<title>Home</title><article>Welcome home.{link}</article>", content_type="text/html"
    )
    httpserver.expect_request("/child").respond_with_data(
        "<title>Child</title><article>This page stays live.</article>", content_type="text/html"
    )

    body = '<title>Parent</title><article>See <a href="/child">the child</a>.</article>'

    def serve_parent(status: int) -> None:
        httpserver.expect_oneshot_request("/parent").respond_with_data(
            body if status == 200 else "", status=status, content_type="text/html"
        )

    def serve_alias() -> None:
        if recovery == "redirect":
            httpserver.expect_oneshot_request("/legacy").respond_with_data(
                "", status=302, headers={"Location": "/parent"}
            )
            serve_parent(200)
        elif recovery == "canonical":
            httpserver.expect_oneshot_request("/legacy").respond_with_data(
                f'<link rel="canonical" href="/parent">{body}', content_type="text/html"
            )

    def publish_healthy_site() -> None:
        serve_parent(200)
        serve_alias()
        assert main(discover) == 0
        serve_parent(200)
        assert main(render) == 0
        receipt = publish_skills(output, skills)
        assert receipt["count"] == 3
        index = load_json(receipt["index_path"])
        urls = {item["source_urls"][0] for item in index["skills"]}
        assert urls == {httpserver.url_for("/"), parent, child}

    publish_healthy_site()
    before = _publication_snapshot(output, skills)
    previous_summary = (data / "render_summary.json").read_bytes()
    capsys.readouterr()
    start = len(httpserver.log)
    serve_parent(404)
    if via_alias:
        serve_alias()
    else:
        serve_parent(403 if recovery == "blocked" else 200)
    assert main(["run", *args, "--allow-private", "--evidence-origin", "fixture"]) == 1
    assert "discovery is incomplete" in capsys.readouterr().out
    visits = [
        (request.path, response.status_code)
        for request, response in httpserver.log[start:]
        if request.path in {"/parent", "/legacy", "/child"}
    ]
    assert visits == [("/parent", 404), *after_absence]
    assert (data / "render_summary.json").read_bytes() == previous_summary
    assert _publication_snapshot(output, skills) == before

    reduced = SiteInventory.from_dict(load_json(str(data / "inventory.json")))
    expected = {"/"} if recovery == "blocked" else {"/", "/parent"}
    assert reduced.incomplete and {page.path for page in reduced.entries} == expected
    warning = "HTTP 403" if recovery == "blocked" else "links not followed at seed depth"
    assert any(warning in note and parent in note for note in reduced.crawl_warnings)
    if via_alias:
        recovered = next(page for page in reduced.entries if page.url == parent)
        assert recovered.via_sitemap and recovered.crawl_depth == 1
        assert recovered.links == (child,)
        assert recovered.alias_urls == (httpserver.url_for("/legacy"),)
    if recovery != "blocked":
        serve_parent(200)
    assert main(render) == 0
    (run,) = load_json(str(data / "render_summary.json"))["runs"]
    assert run["ok"] and len(run["rendered"]) == len(expected)
    assert main(["publish", *args]) == 1
    assert "inventory is incomplete" in capsys.readouterr().err
    assert _publication_snapshot(output, skills) == before

    publish_healthy_site()
    # The sitemap still lists the parent, but both requests now confirm its removal.
    if via_alias:
        httpserver.expect_oneshot_request("/legacy").respond_with_data("", status=410)
    serve_parent(404)
    serve_parent(410)
    assert main(discover) == 0
    assert main(render) == 0
    final = publish_skills(output, skills)
    assert [item["source_urls"] for item in final["skills"]] == [[httpserver.url_for("/")]]
    assert len(load_json(final["index_path"])["skills"]) == 1
    assert len(list(Path(skills).glob("*/*/SKILL.md"))) == 1


def test_repeated_render_counts_only_current_augmentation_attempts(
    loaded_spec, fixture_inventory, tmp_path
) -> None:
    inventory, output_dir, _, first = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    ledger = Path(output_dir) / "data" / "augmentation_receipts.jsonl"
    previous = [json.loads(line) for line in ledger.read_text().splitlines()]
    assert previous and all(row["ok"] for row in previous)
    summary = render_site(
        inventory,
        loaded_spec,
        output_dir=output_dir,
        evidence_origin="fixture",
        allow_private_hosts=True,
        refresh=True,
        force_process=True,
    )
    receipt = publish_skills(output_dir, first["skills_dir"])
    analysis = build_analysis(
        output_dir=output_dir,
        skills_dir=first["skills_dir"],
        inventory=inventory,
        render_summary=summary.to_dict(),
        publish_receipt=receipt,
    )
    current = analysis["augmentation"]
    assert current["attempts"] == current["ok"] == len(previous)
    assert current["document_text_chars"] == sum(row["text_chars"] for row in previous)
    assert sorted(row["page_url"] for row in current["receipts"]) == sorted(
        row["page_url"] for row in previous
    )
    # A render with no targets must also start a fresh ledger.
    render_site(
        replace(inventory, entries=()),
        loaded_spec,
        output_dir=output_dir,
        evidence_origin="fixture",
        allow_private_hosts=True,
    )
    assert ledger.read_text() == ""


def test_cached_augmentation_is_not_a_new_request(tmp_path) -> None:
    package = tmp_path / "skills" / "Core" / "Reader"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text("cached document", encoding="utf-8")
    write_json_atomic(
        str(package / "manifest.json"),
        {"metadata": {"fractiskills_augmentation": [{"ok": True, "text_chars": 15}]}},
    )
    analysis = build_analysis(
        output_dir=str(tmp_path / "output"),
        skills_dir=str(tmp_path / "skills"),
        inventory=SiteInventory("https://example.org", "https://example.org/map", "then", ()),
    )
    assert analysis["augmentation"]["attempts"] == 0
    assert analysis["skills"]["augmented_count"] == 1


def test_augmentation_failure_retry_and_cache_hit(httpserver, tmp_path) -> None:
    httpserver.expect_request("/robots.txt").respond_with_data("User-agent: *\nAllow: /\n")
    httpserver.expect_request("/reader").respond_with_data(
        "<html><body><article><h1>Reader</h1><p>Loading document...</p></article></body></html>",
        content_type="text/html",
    )
    httpserver.expect_oneshot_request("/api/doc").respond_with_json({}, status=503)
    spec = SiteSpec(
        profile_id="fixture",
        profile_name="Fixture",
        base_url=httpserver.url_for("/"),
        sitemap_url=httpserver.url_for("/sitemap.xml"),
        user_agent="FractiSkills-Test/0.1",
        crawl_min_delay_seconds=0,
        bindings=(BindingSpec("/reader", "/api/doc"),),
    )
    page = PageEntry(httpserver.url_for("/reader"), "/reader", "Core")
    inventory = SiteInventory(spec.base_url, spec.sitemap_url, "then", (page,))
    output_dir = str(tmp_path / "output")
    skills_dir = str(tmp_path / "skills")
    write_json_atomic(f"{output_dir}/data/inventory.json", inventory.to_dict())

    def render_once(*, force_process=False, expect_hit=False):
        summary = render_site(
            inventory,
            spec,
            output_dir=output_dir,
            evidence_origin="fixture",
            allow_private_hosts=True,
            force_process=force_process,
        )
        receipt = publish_skills(output_dir, skills_dir)
        run = load_json(f"{output_dir}/runs/{summary.runs[0].run_id}/manifest.json")
        assert run["target_records"][0]["process_cache_hit"] is expect_hit
        skill = receipt["skills"][0]
        manifest = load_json(f"{skills_dir}/{skill['area']}/{skill['skill']}/manifest.json")
        (provenance,) = manifest["metadata"]["fractiskills_augmentation"]
        analysis = build_analysis(
            output_dir=output_dir,
            skills_dir=skills_dir,
            inventory=inventory,
            render_summary=summary.to_dict(),
            publish_receipt=receipt,
        )
        assert analysis["skills"]["records"][0]["augmentation_ok"] is provenance["ok"]
        return analysis["augmentation"], provenance

    failed, failure = render_once()
    assert not failure["ok"] and "503" in failure["error"]
    assert failed["receipts"] == [failure]
    assert (failed["attempts"], failed["ok"], failed["failed"]) == (1, 0, 1)
    assert failed["document_text_chars"] == 0

    httpserver.expect_request("/api/doc").respond_with_json({"html": "<p>Recovered</p>"})
    retried, success = render_once(force_process=True)
    assert success["ok"] and success["text_chars"] == len("Recovered")
    assert retried["receipts"] == [success]
    assert (retried["attempts"], retried["ok"], retried["failed"]) == (1, 1, 0)
    assert retried["document_text_chars"] == len("Recovered")

    cached, retained = render_once(expect_hit=True)
    assert retained == success
    assert cached["receipts"] == []
    assert (cached["attempts"], cached["ok"], cached["failed"]) == (0, 0, 0)
    assert cached["document_text_chars"] == 0
    assert len([req for req, _ in httpserver.log if req.path == "/api/doc"]) == 2


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _publication_snapshot(output_dir: str, skills_dir: str) -> tuple[dict[str, bytes], bytes]:
    receipt = Path(output_dir) / "data" / "publish_receipt.json"
    return _snapshot(Path(skills_dir)), receipt.read_bytes()


def test_publish_from_another_directory_after_relative_render(
    loaded_spec, fixture_inventory, tmp_path, monkeypatch
) -> None:
    inventory, output_dir, _ = fixture_inventory
    monkeypatch.chdir(tmp_path)
    summary = render_site(
        inventory,
        loaded_spec,
        output_dir=Path(output_dir).name,
        evidence_origin="fixture",
        allow_private_hosts=True,
    )
    assert all(run.ok for run in summary.runs)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    receipt = publish_skills(output_dir, str(tmp_path / "skills"))
    assert receipt["count"] == len(inventory.entries)


def test_publish_requires_explicit_complete_inventory_and_section_status(
    loaded_spec, fixture_inventory, tmp_path
) -> None:
    inventory, output_dir, summary, first = _run_full_pipeline(
        loaded_spec, fixture_inventory, tmp_path
    )
    before = _publication_snapshot(output_dir, first["skills_dir"])
    inventory_path = f"{output_dir}/data/inventory.json"
    summary_path = f"{output_dir}/data/render_summary.json"
    missing_flag = inventory.to_dict()
    del missing_flag["incomplete"]
    for invalid in ({}, {"incomplete": None}, {"incomplete": 0}, {"incomplete": ""}):
        write_json_atomic(inventory_path, {**missing_flag, **invalid})
        with pytest.raises(ValueError, match="boolean incomplete flag"):
            publish_skills(output_dir, first["skills_dir"])
        assert _publication_snapshot(output_dir, first["skills_dir"]) == before

    # Matching empty artifacts cannot authorize deleting the entire publication.
    write_json_atomic(inventory_path, {**inventory.to_dict(), "entries": []})
    write_json_atomic(summary_path, {**summary.to_dict(), "runs": []})
    with pytest.raises(ValueError, match="nonempty list"):
        publish_skills(output_dir, first["skills_dir"])
    assert _publication_snapshot(output_dir, first["skills_dir"]) == before

    write_json_atomic(inventory_path, inventory.to_dict())
    missing_status = summary.to_dict()
    first_run = missing_status["runs"][0]
    del first_run["ok"]
    for invalid in ({}, {"ok": "false"}, {"ok": True, "rendered": {}}):
        missing_status["runs"][0] = {**first_run, **invalid}
        write_json_atomic(summary_path, missing_status)
        for recovery in (False, True):
            with pytest.raises(ValueError, match="unreadable render summary"):
                publish_skills(output_dir, first["skills_dir"], allow_partial=recovery)
            assert _publication_snapshot(output_dir, first["skills_dir"]) == before

    wrong_count = summary.to_dict()
    wrong_count["runs"][0]["target_count"] += 1
    write_json_atomic(summary_path, wrong_count)
    with pytest.raises(ValueError, match="rendered count"):
        publish_skills(output_dir, first["skills_dir"])
    assert _publication_snapshot(output_dir, first["skills_dir"]) == before


def test_invalid_rendered_paths_leave_publication_untouched(
    loaded_spec, fixture_inventory, tmp_path
) -> None:
    _, output_dir, summary, first = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    root = Path(first["skills_dir"])
    before = _publication_snapshot(output_dir, first["skills_dir"])
    value = summary.to_dict()
    paths = next(run["rendered"] for run in value["runs"] if len(run["rendered"]) >= 2)
    for invalid in (paths[0], str(next(root.glob("*/*/SKILL.md"))), "missing"):
        paths[1] = invalid
        write_json_atomic(f"{output_dir}/data/render_summary.json", value)
        with pytest.raises(ValueError, match="rendered package"):
            publish_skills(output_dir, str(root))
        assert _publication_snapshot(output_dir, first["skills_dir"]) == before


def test_partial_publish_uses_only_successful_sections(
    loaded_spec, fixture_inventory, tmp_path
) -> None:
    _, output_dir, summary, first = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    value = summary.to_dict()
    failed = value["runs"][0]
    failed["ok"] = False
    write_json_atomic(f"{output_dir}/data/render_summary.json", value)
    partial = publish_skills(output_dir, first["skills_dir"], allow_partial=True)
    assert partial["count"] == first["count"] - len(failed["rendered"])
    assert all(skill["area"] != failed["section"] for skill in partial["skills"])
    before = _publication_snapshot(output_dir, first["skills_dir"])
    for run in value["runs"]:
        run["ok"] = False
    missing_runs = summary.to_dict()
    del missing_runs["runs"]
    empty_success = {**failed, "ok": True, "rendered": []}
    for unusable in (
        value,
        missing_runs,
        {**value, "runs": []},
        {**value, "runs": [empty_success]},
    ):
        write_json_atomic(f"{output_dir}/data/render_summary.json", unusable)
        with pytest.raises(ValueError, match="no packages selected for recovery"):
            publish_skills(output_dir, first["skills_dir"], allow_partial=True)
        assert _publication_snapshot(output_dir, first["skills_dir"]) == before


def test_publish_refuses_failed_render_and_preserves_tree(
    loaded_spec, fixture_inventory, tmp_path
) -> None:
    _, output_dir, _, receipt = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    skills_root = Path(receipt["skills_dir"])
    before = _snapshot(skills_root)
    summary_path = Path(output_dir) / "data" / "render_summary.json"
    summary = load_json(str(summary_path))
    summary["runs"][0]["ok"] = False
    summary["runs"][0]["error"] = "boom"
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    with pytest.raises(ValueError, match="failed sections"):
        publish_skills(output_dir, str(skills_root))
    assert _snapshot(skills_root) == before


def test_publish_refuses_missing_render_summary(loaded_spec, fixture_inventory, tmp_path) -> None:
    _, output_dir, _, receipt = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    skills_root = Path(receipt["skills_dir"])
    before = _snapshot(skills_root)
    (Path(output_dir) / "data" / "render_summary.json").unlink()
    with pytest.raises(ValueError, match="render summary missing"):
        publish_skills(output_dir, str(skills_root))
    assert _snapshot(skills_root) == before


def test_publish_refuses_summary_inventory_mismatch(
    loaded_spec, fixture_inventory, tmp_path
) -> None:
    _, output_dir, _, receipt = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    skills_root = Path(receipt["skills_dir"])
    summary_path = Path(output_dir) / "data" / "render_summary.json"
    summary = load_json(str(summary_path))
    summary["runs"][0]["rendered"] = summary["runs"][0]["rendered"][:-1]
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    with pytest.raises(ValueError, match="rendered count does not match inventory"):
        publish_skills(output_dir, str(skills_root))


def test_publish_refuses_different_targets_with_equal_section_counts(
    loaded_spec, fixture_inventory, tmp_path
) -> None:
    inventory, output_dir, summary, first = _run_full_pipeline(
        loaded_spec, fixture_inventory, tmp_path
    )
    before = _publication_snapshot(output_dir, first["skills_dir"])
    old = next(page for page in inventory.entries if page.path == "/blog/b")
    for path in ("/blog/c", "/blog/B"):  # The second substitution keeps the same target ID.
        new = replace(old, path=path, url=loaded_spec.base_url + path.lstrip("/"))
        changed = replace(
            inventory, entries=tuple(new if page == old else page for page in inventory.entries)
        )
        write_json_atomic(f"{output_dir}/data/inventory.json", changed.to_dict())
        with pytest.raises(ValueError, match="rendered targets do not match inventory"):
            publish_skills(output_dir, first["skills_dir"])
        assert _publication_snapshot(output_dir, first["skills_dir"]) == before

    write_json_atomic(f"{output_dir}/data/inventory.json", inventory.to_dict())
    for field in ("profile_id", "run_id"):
        stale = summary.to_dict()
        stale["runs"][0][field] = "another-run"
        write_json_atomic(f"{output_dir}/data/render_summary.json", stale)
        with pytest.raises(ValueError, match="rendered targets do not match inventory"):
            publish_skills(output_dir, first["skills_dir"])
        assert _publication_snapshot(output_dir, first["skills_dir"]) == before


def test_publish_allows_partial_override(loaded_spec, fixture_inventory, tmp_path) -> None:
    inventory, output_dir, _, receipt = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    skills_root = Path(receipt["skills_dir"])
    summary_path = Path(output_dir) / "data" / "render_summary.json"
    summary_path.unlink()
    receipt = publish_skills(output_dir, str(skills_root), allow_partial=True)
    assert receipt["count"] == len(inventory.entries)
    assert not summary_path.exists()
    before = _publication_snapshot(output_dir, str(skills_root))
    summary_path.mkdir()
    with pytest.raises(ValueError, match="render summary missing"):
        publish_skills(output_dir, str(skills_root), allow_partial=True)
    assert _publication_snapshot(output_dir, str(skills_root)) == before
    summary_path.rmdir()
    source = Path(output_dir) / "skills"
    source.rename(source.with_name("previous-skills"))
    source.mkdir()
    with pytest.raises(ValueError, match="no packages selected for recovery"):
        publish_skills(output_dir, str(skills_root), allow_partial=True)
    assert _publication_snapshot(output_dir, str(skills_root)) == before


def test_cli_publish_fails_nonzero_on_failed_render(
    loaded_spec, fixture_inventory, tmp_path, capsys
) -> None:
    _, output_dir, _, receipt = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    skills_root = Path(receipt["skills_dir"])
    before = _snapshot(skills_root)
    summary_path = Path(output_dir) / "data" / "render_summary.json"
    summary = load_json(str(summary_path))
    summary["runs"][0]["ok"] = False
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    code = main(["publish", "--output-dir", output_dir, "--skills-dir", str(skills_root)])
    assert code == 1
    assert "publish failed" in capsys.readouterr().err
    assert _snapshot(skills_root) == before


def test_build_figures_handles_empty_inventory(tmp_path) -> None:
    inventory = SiteInventory(
        base_url="https://x.example/",
        sitemap_url="https://x.example/sitemap.xml",
        generated_at="2026-01-01T00:00:00+00:00",
        entries=(),
    )
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    output_dir = tmp_path / "out"
    analysis = build_analysis(
        output_dir=str(output_dir),
        skills_dir=str(skills_dir),
        inventory=inventory,
        render_summary={
            "generated_at": "2026-01-01T00:00:00+00:00",
            "backend": "deterministic",
            "evidence_origin": "fixture",
            "runs": [],
        },
        publish_receipt=None,
    )
    registry = build_figures(analysis, output_dir=str(output_dir))
    assert len(registry) == 13
    assert all(Path(figure["path"]).is_file() for figure in registry)


def test_analysis_counts_match_published_tree(loaded_spec, fixture_inventory, tmp_path) -> None:
    inventory, output_dir, _, receipt = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    analysis = build_analysis(
        output_dir=output_dir,
        skills_dir=receipt["skills_dir"],
        inventory=inventory,
        render_summary=load_json(f"{output_dir}/data/render_summary.json"),
        publish_receipt=receipt,
    )
    assert analysis["skills"]["count"] == len(inventory.entries)
    assert analysis["inventory"]["discovered_pages"] == len(inventory.entries)
    assert analysis["augmentation"]["attempts"] >= 1
    assert analysis["augmentation"]["failed"] == 0
    assert analysis["runs"]["evidence_origins"] == ["fixture"]
    assert (Path(output_dir) / "data" / "skills.csv").is_file()


@pytest.mark.parametrize(
    ("runs", "expected_ids", "expected_count", "expected_origins"),
    [
        (
            [{"run_id": "current", "ok": True}, {"run_id": "old", "ok": False}],
            ["current"],
            3,
            ["fixture"],
        ),
        ([], [], 0, []),
        (None, ["current", "old"], 10, ["fixture", "unknown"]),
    ],
)
def test_analysis_counts_only_current_render_runs(
    tmp_path, runs, expected_ids, expected_count, expected_origins
) -> None:
    inventory = SiteInventory(
        base_url="https://x.example/",
        sitemap_url="https://x.example/sitemap.xml",
        generated_at="2026-01-01T00:00:00+00:00",
        entries=(),
    )
    output_dir = tmp_path / "out"
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    for name, count, origin in (("old", 7, "unknown"), ("current", 3, "fixture")):
        write_json_atomic(
            str(output_dir / "runs" / name / "manifest.json"),
            {"state": "rendered", "request_count": count, "evidence_origin": origin},
        )

    analysis = build_analysis(
        output_dir=str(output_dir),
        skills_dir=str(skills_dir),
        inventory=inventory,
        render_summary={"runs": runs} if runs is not None else None,
    )

    assert analysis["runs"]["successful"] == expected_ids
    assert analysis["runs"]["request_count"] == expected_count
    assert analysis["runs"]["evidence_origins"] == expected_origins


@pytest.mark.filterwarnings("error::matplotlib.MatplotlibDeprecationWarning")
def test_figures_and_research_package_bind(loaded_spec, fixture_inventory, tmp_path) -> None:
    inventory, output_dir, _, receipt = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    analysis = build_analysis(
        output_dir=output_dir,
        skills_dir=receipt["skills_dir"],
        inventory=inventory,
        render_summary=load_json(f"{output_dir}/data/render_summary.json"),
        publish_receipt=receipt,
    )
    registry = build_figures(analysis, output_dir=output_dir)
    assert len(registry) == 13
    for figure in registry:
        assert Path(figure["path"]).is_file()
    # Build against a disposable project copy so the research package's cover
    # copy cannot overwrite the tracked cover asset at the repository root.
    project_dir = tmp_path / "project"
    shutil.copytree(REPO_ROOT / "docs" / "manuscript", project_dir / "docs" / "manuscript")
    (project_dir / "cover").mkdir(parents=True)
    variables_receipt = build_research_package(
        str(project_dir), output_dir, skills_dir=receipt["skills_dir"]
    )
    assert variables_receipt["figures"] == 13
    bound = Path(output_dir) / "manuscript"
    assert (bound / "00_abstract.md").is_file()
    abstract = (bound / "00_abstract.md").read_text(encoding="utf-8")
    assert "{{" not in abstract
    assert "Fixture verification only" in abstract
    results = (bound / "04_results.md").read_text(encoding="utf-8")
    assert (
        f"identifies {analysis['mode_depth']} as the most common category, "
        f"accounting for {analysis['mode_depth_share']:.0f}% of all pages."
    ) in results
    assert "depth depth" not in results
    assert not (project_dir / "cover" / "FractiSkills_cover.png").exists()
    catalog = (bound / "06_skill_catalog.md").read_text(encoding="utf-8")
    assert "reader.html?id=doc1" in catalog


def test_unknown_token_fails_loudly(loaded_spec, fixture_inventory, tmp_path) -> None:
    inventory, output_dir, _, receipt = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    from fractiskills.publication import bind_manuscript

    with pytest.raises(ValueError, match="unknown manuscript tokens"):
        bind_manuscript(
            manuscript_dir=str(REPO_ROOT / "docs" / "manuscript"),
            output_dir=output_dir,
            variables={"ONLY_ONE": "x"},
        )
