"""End-to-end pipeline test on the fixture site: render, publish, research."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from skillarum.render import validate_skill_package

from fractiskills.analysis import build_analysis
from fractiskills.cli import main
from fractiskills.figures import build_figures
from fractiskills.models import SiteInventory, load_json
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


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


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


def test_publish_allows_partial_override(loaded_spec, fixture_inventory, tmp_path) -> None:
    _, output_dir, _, receipt = _run_full_pipeline(loaded_spec, fixture_inventory, tmp_path)
    skills_root = Path(receipt["skills_dir"])
    summary_path = Path(output_dir) / "data" / "render_summary.json"
    (Path(output_dir) / "data" / "render_summary.json").unlink()
    receipt = publish_skills(output_dir, str(skills_root), allow_partial=True)
    assert receipt["count"] > 0
    assert not summary_path.exists()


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
