"""Keep the draft version and the archived survey independently citable."""

import json
import tomllib
from datetime import date
from pathlib import Path

import yaml

import fractiskills

ROOT = Path(__file__).resolve().parents[1]


def test_development_version() -> None:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert version == date.fromisoformat(version.replace(".", "-")).strftime("%Y.%m.%d")
    assert version == fractiskills.__version__
    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    assert [p["version"] for p in packages if p["name"] == "fractiskills"] == [
        ".".join(str(int(part)) for part in version.split("."))
    ]
    assert f"## [{version}] (planned)" in (ROOT / "CHANGELOG.md").read_text().splitlines()
    cff = yaml.safe_load((ROOT / "CITATION.cff").read_bytes())
    assert cff["version"] == version
    assert not {"doi", "date-released", "identifiers"}.intersection(cff)
    assert (ROOT / "LICENSE").read_text().splitlines()[0] == "MIT License"
    assert cff["license"] == "MIT"
    codemeta = json.loads((ROOT / "codemeta.json").read_bytes())
    assert codemeta["license"] == "https://spdx.org/licenses/MIT"
    assert "dateCreated" not in codemeta
    for name in ("codemeta.json", ".zenodo.json"):
        record = json.loads((ROOT / name).read_bytes())
        assert record["version"] == version
        assert not {"doi", "datePublished", "publication_date"}.intersection(record)
    config = yaml.safe_load((ROOT / "docs/manuscript/config.yaml").read_bytes())
    pub = config["publication"]
    assert config["paper"]["version"] == pub["intended_version"] == version
    assert pub["release_status"] == "unreleased"
    assert not {"doi", "version_doi", "version_record"}.intersection(pub)


def test_archived_citation() -> None:
    previous = ROOT / "docs/releases/v0.1.0"
    tagged = yaml.safe_load((previous / "CITATION.cff").read_bytes())
    cff = yaml.safe_load((previous / "deposit.cff").read_bytes())
    publication = yaml.safe_load((ROOT / "docs/manuscript/config.yaml").read_bytes())["publication"]
    last = publication["last_published"]
    assert cff == {**tagged, "doi": last["doi"]}
    assert cff["version"] == publication["last_published_version"] == "0.1.0"
    assert cff["date-released"] == "2026-09-10"
    assert last["doi"] == "10.5281/zenodo.22712650"
    assert last["version_doi"] == "10.5281/zenodo.22712651"
    assert last["version_record"] == "https://zenodo.org/records/22712651"
    assert json.loads((previous / ".zenodo.json").read_bytes())["title"] == cff["title"]
