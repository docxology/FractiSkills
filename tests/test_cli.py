"""CLI dispatch smoke tests over the fixture site."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from fractiskills.cli import build_parser, main
from fractiskills.models import write_json_atomic

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_shared_options_work_before_and_after_subcommand() -> None:
    parser = build_parser()
    options = [
        "--spec",
        "custom.yaml",
        "--output-dir",
        "custom-output",
        "--skills-dir",
        "custom-skills",
        "--json",
    ]

    before = parser.parse_args([*options, "preflight"])
    after = parser.parse_args(["preflight", *options])

    assert vars(before) == vars(after)
    assert (before.spec, before.output_dir, before.skills_dir, before.json) == (
        "custom.yaml",
        "custom-output",
        "custom-skills",
        True,
    )
    defaults = parser.parse_args(["preflight"])
    assert defaults.spec == "data/sources/ssvibelandia.yaml"
    assert not defaults.json


@pytest.mark.parametrize("json_output", [False, True])
def test_preflight_rejects_file_as_output_directory(
    tmp_path, spec_file, capsys, json_output
) -> None:
    output = tmp_path / "output"
    output.write_text("keep this file", encoding="utf-8")
    flags = ["--json"] if json_output else []

    code = main(["preflight", "--spec", str(spec_file), "--output-dir", str(output), *flags])

    result = capsys.readouterr()
    assert code == 1
    assert not result.out
    assert f"cannot write to output directory {output}" in result.err
    assert output.read_text(encoding="utf-8") == "keep this file"


@pytest.mark.parametrize("json_output", [False, True])
def test_preflight_leaves_nested_output_ready(tmp_path, spec_file, capsys, json_output) -> None:
    output = tmp_path / "nested" / "output"
    flags = ["--json"] if json_output else []

    code = main(["preflight", "--spec", str(spec_file), "--output-dir", str(output), *flags])

    result = capsys.readouterr()
    assert code == 0
    assert not result.err
    assert output.is_dir()
    assert not list(output.iterdir())
    if json_output:
        assert set(json.loads(result.out)) == {"profile_id", "base_url", "bindings", "origin"}
    else:
        assert "output/ writable" in result.out


def test_discover_and_validate_cli_json(run_env, spec_file, capsys) -> None:
    output = run_env / "out"
    code = main(
        [
            "discover",
            "--spec",
            str(spec_file),
            "--output-dir",
            str(output),
            "--allow-private",
            "--json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["discovered_pages"] >= 4
    assert payload["incomplete"] is False

    empty = run_env / "empty-skills"
    empty.mkdir()
    code = main(["validate", "--skills-dir", str(empty), "--json"])
    assert code == 0  # zero tracked packages is a valid empty state
    capsys.readouterr()


def test_full_run_cli(run_env, spec_file, capsys, monkeypatch) -> None:
    output = run_env / "out"
    skills = run_env / "skills"
    # The CLI research stage writes cover/ and manuscript variables relative to
    # the working directory, so run from a disposable project copy instead of
    # the repository root (which owns the tracked cover asset).
    project = run_env / "project"
    shutil.copytree(REPO_ROOT / "docs" / "manuscript", project / "docs" / "manuscript")
    (project / "cover").mkdir(parents=True)
    (project / "skills").symlink_to(REPO_ROOT / "skills")
    monkeypatch.chdir(project)
    code = main(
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
    assert code == 0
    capsys.readouterr()
    # The tracked tree now holds validated packages and a discovery index.
    assert (skills / "index.json").is_file()
    packages = sorted(1 for p in skills.glob("*/*/SKILL.md"))
    assert len(packages) >= 4
    assert (output / "data" / "fractiskills_analysis.json").is_file()
    assert (output / "data" / "manuscript_receipt.json").is_file()


def test_render_reports_failed_section(run_env, spec_file, tmp_path, capsys) -> None:
    """A page that dies between discovery and render fails its section loudly."""

    from fractiskills.cli import cmd_render
    from fractiskills.discover import discover_site
    from fractiskills.models import SiteInventory, SiteSpec

    spec = SiteSpec.load(str(spec_file))
    discover_site(spec, output_dir=str(tmp_path / "out"), allow_private_hosts=True)
    # Rewrite the inventory to include a page the fixture server will not serve.
    payload = json.loads((tmp_path / "out" / "data" / "inventory.json").read_text())
    payload["entries"].append(
        {
            "url": f"{spec.base_url}vanishing-page",
            "path": "/vanishing-page",
            "section": "Core",
            "via_sitemap": False,
            "via_crawl": True,
            "title": None,
        }
    )
    write_json_atomic(
        str(tmp_path / "out" / "data" / "inventory.json"),
        SiteInventory.from_dict(payload).to_dict(),
    )
    args = type(
        "NS",
        (),
        {
            "spec": str(spec_file),
            "output_dir": str(tmp_path / "out"),
            "skills_dir": str(tmp_path / "skills"),
            "json": False,
            "refresh": False,
            "force_process": False,
            "evidence_origin": "fixture",
            "allow_private": True,
        },
    )()
    code = cmd_render(args)
    assert code == 1
