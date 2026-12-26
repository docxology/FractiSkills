# FractiSkills API reference

This directory indexes the public Python and command-line interfaces of the
`fractiskills` package. Source modules live under
[`src/fractiskills/`](../../src/fractiskills/).

| Interface | Module | Contract |
| --- | --- | --- |
| CLI | [`src/fractiskills/cli.py`](../../src/fractiskills/cli.py), [`__main__.py`](../../src/fractiskills/__main__.py) | `fractiskills <discover|render|publish|analyze|figures|research|validate|run>` entry points and fixtures |
| Typed models | [`src/fractiskills/models.py`](../../src/fractiskills/models.py) | `BindingSpec`, `SiteSpec`, `PageEntry`, `SiteInventory`, and bounded response handling |
| Discovery and requests | [`discover.py`](../../src/fractiskills/discover.py), [`request_policy.py`](../../src/fractiskills/request_policy.py) | Declared-sitemap enumeration, bounded crawl, canonical alias resolution and robots/request policy |
| Generation | [`generator.py`](../../src/fractiskills/generator.py), [`profiles.py`](../../src/fractiskills/profiles.py) | Skillarum-backed skill rendering and profile construction |
| Publication and analysis | [`publication.py`](../../src/fractiskills/publication.py), [`analysis.py`](../../src/fractiskills/analysis.py), [`figures.py`](../../src/fractiskills/figures.py) | Reconciled skill library publication, analysis record and deterministic figure registry |
| Pipeline | [`src/fractiskills/pipeline.py`](../../src/fractiskills/pipeline.py) | End-to-end orchestration across sections with loud per-section failures |

See the [architecture guide](../architecture.md), [operations guide](../operations.md),
and [reference fixtures](../reference/README.md). The generated package index
is [`skills/index.json`](../../skills/index.json).

See [`AGENTS.md`](AGENTS.md) before editing API documentation.
