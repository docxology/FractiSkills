# FractiSkills — repository overview (resolved source summary)

FractiSkills organizes one portable Markdown agent skill package per
discovered page of the SS Vibelandia Omniversal Canvas using Skillarum. Each
package records where its source text came from; generated skill bodies and
source text are treated as untrusted data.

## Pipeline

The `fractiskills` package implements declared-sitemap discovery and bounded
request policy, typed page/inventory models, Skillarum-backed skill generation
with profiles, deterministic figure/analysis records, reconciled skill
library publication, and end-to-end pipeline orchestration. The public CLI
exposes `discover`, `render`, `publish`, `analyze`, `figures`, `research`,
`validate`, and `run`.

## Verification

The repository's CI runs:

```bash
uv sync --locked --extra dev
uv run --no-sync ruff check src tests scripts
uv run --no-sync ruff format --check src tests scripts
uv run --no-sync pytest tests/ -q --cov=src --cov-fail-under=90
```

Live network checks are opt-in (`FRACTISKILLS_RUN_LIVE=1`); the default suite
uses local fixtures and does not fetch pages or execute generated skills. The
v0.1.0 manuscript record is archived at DOI 10.5281/zenodo.22712651; the full
hydrated manuscript remains under `docs/manuscript/` and this overview is the
placeholder-free repository-standard view.
