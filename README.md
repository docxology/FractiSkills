# FractiSkills

Development version `2026.12.30` is [planned](CHANGELOG.md). The badges identify the published survey.

[![Version DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.22712651.svg)](https://doi.org/10.5281/zenodo.22712651)
[![Published version](https://img.shields.io/badge/published-0.1.0-blue)](https://github.com/docxology/FractiSkills/releases/tag/v0.1.0)

FractiSkills uses Skillarum to organize one portable Markdown package per
discovered page of the SS Vibelandia Omniversal Canvas. Each package records
where its source text came from. Treat the source text and generated skill
bodies as untrusted data.

![FractiSkills cover](cover/FractiSkills_cover.png)

- [Documentation index](docs/README.md)
- [Setup and offline fixture verification](docs/quickstart.md). The fixture prepares publication evidence from local files without fetching pages or executing generated skills.
- [Maintained manuscript](docs/manuscript/README.md)
- [Archived live evidence](docs/release_evidence.md)
- [Published package index](skills/index.json)

The [v0.1.0 manuscript](https://doi.org/10.5281/zenodo.22712651) records the
published live observation. Cite the series using its
[concept DOI](https://doi.org/10.5281/zenodo.22712650).
## Tests, license, and citation

Run the offline suite with `uv run --no-sync pytest tests/ -q --cov=src --cov-fail-under=90` after `uv sync --locked --extra dev`; lint with `ruff check src tests scripts` and `ruff format --check src tests scripts`. The code is released under the MIT License ([`LICENSE`](LICENSE)); citation metadata is in [`CITATION.cff`](CITATION.cff).
