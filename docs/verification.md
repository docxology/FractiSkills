# Verification — FractiSkills

Run from a clean checkout with uv:

```bash
uv sync --locked --extra dev
uv run --no-sync ruff check src tests scripts
uv run --no-sync ruff format --check src tests scripts
uv run --no-sync pytest tests/ -q --cov=src --cov-fail-under=90
```

| Surface | Verified by |
| --- | --- |
| Tests | `uv run --no-sync pytest tests/ -q --cov=src --cov-fail-under=90` (90% coverage floor) |
| Lint/format | `ruff check` and `ruff format --check` on `src tests scripts` |
| Manuscript | `docs/manuscript/config.yaml` lists `repository_overview.md`; full template manuscript retained under `docs/manuscript/` |
| Versioning | [Planned version](guides/versioning-and-releases.md) and [published citation](releases/v0.1.0.md) checked by `tests/test_development_version.py` |
| CI | `.github/workflows/ci.yml` runs the same sync, lint, format, and pytest commands |

## Expected results

All lint and test commands exit 0. With
[`template_docxology_public`](https://github.com/docxology/template_docxology_public)
checked out alongside FractiSkills, run the public standard checker from the
FractiSkills root. All required checks must pass.

```bash
uv run --no-sync python ../template_docxology_public/scripts/check_compliance.py --root .
```
