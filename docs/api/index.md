# API index — FractiSkills

The maintained API contract is [`README.md`](README.md) in this directory. It
maps each public interface to its implementation module.

| Interface | Source module |
| --- | --- |
| CLI entry points (`discover`, `render`, `publish`, `analyze`, `figures`, `research`, `validate`, `run`) | `src/fractiskills/cli.py`, `src/fractiskills/__main__.py` |
| Typed models (`BindingSpec`, `SiteSpec`, `PageEntry`, `SiteInventory`) | `src/fractiskills/models.py` |
| Discovery and request policy | `src/fractiskills/discover.py`, `src/fractiskills/request_policy.py` |
| Skill generation and profiles | `src/fractiskills/generator.py`, `src/fractiskills/profiles.py` |
| Publication, analysis, figures | `src/fractiskills/publication.py`, `src/fractiskills/analysis.py`, `src/fractiskills/figures.py` |
| Pipeline orchestration | `src/fractiskills/pipeline.py` |

The generated package index is `skills/index.json`; architecture and
operations are documented in `docs/architecture.md` and `docs/operations.md`.
