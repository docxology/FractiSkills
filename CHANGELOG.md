# Changelog

All notable changes to this project are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
New development uses [calendar versions](docs/guides/versioning-and-releases.md).

## [Unreleased]

### Fixed

- Check that `fractiskills preflight` can write to the output directory
  in both text and `--json` modes. Create missing parent directories and
  exit with status 1 if the write check fails. The error goes to stderr.

### Security

- Raise the Python floor to 3.11.5 and refresh the lockfile to soupsieve 4.1.6,
  removing the vulnerable soupsieve 2.10 resolution used below Python 3.11.5.

## [2026.12.30] (planned)

### Fixed

- Give source URLs room in the skill catalog so the word count stays visible
  in the PDF. Preserve the complete addresses and the analyzed counts.
- Separate development metadata from the archived live survey citation.

- Publication checks packages against the inventory and render summary,
  then removes stale packages after a complete run. Rejected sitemaps,
  malformed locations, partial responses, missed seed traversals, and
  conflicting page results block ordinary publication. Explicit recovery
  requires a nonempty selection.
- Augmentation totals count only attempts from the latest render.
- Site specifications round-trip through YAML with `id` and `name`, and the
  results chapter labels the modal depth once.

### Changed

- Removed the unused `_resolve_evidence_origin` backward-compatibility alias
  from `cli.py`.
- Documentation corrections: README and architecture now report the thirteen
  rendered figures; README's CSV artifact path is `output/data/skills.csv`;
  the TODO ledger path is `data/claim_ledger.yaml`; dropped the completed
  Zenodo deposit item.
- Research-package and CLI end-to-end tests now build against disposable
  project copies, so the suite no longer overwrites the tracked
  `cover/FractiSkills_cover.png`.

### Added

- Zenodo publication: DOI [10.5281/zenodo.22712651](https://doi.org/10.5281/zenodo.22712651)
  (concept [10.5281/zenodo.22712650](https://doi.org/10.5281/zenodo.22712650)) via the
  engine's reserve-first flow — DOIs written to config/CITATION.cff before the
  DOI-bearing PDF was deposited and published; record carries MIT license,
  v0.1.0 metadata, FractiAI affiliation, and GitHub release/repo back-links.
- GitHub release v0.1.0 with the DOI-bearing PDF and structured release notes;
  repo description and homepage link the DOI; README carries DOI badge and
  Publication section.

### Added

- Cover artwork: deterministic generative cover (`src/fractiskills/cover.py`,
  committed asset `cover/FractiSkills_cover.png`, wired through
  `paper.cover.image`), rendered on the PDF title page.
- Reproduction-as-pages-added documentation: "Adding new pages" section in
  the reproducibility chapter and an expanded operator runbook.
- Author affiliation updated to "Active Inference Institute, FractiAI"
  across config, CITATION.cff, and .zenodo.json.
- Visualization upgrades: edge/target coloring + legends on the link graph,
  funnel legend, per-section colored Pareto markers and box faces, and
  richer captions on five figures.

### Changed

- Figure registry written in two shapes: the renderer-safe relative-path
  copy under output/figures/ and the absolute-path analysis copy under
  output/data/.

- Paper overhaul: compact 0.7-inch margins, red hyperlinks, thirteen
  auto-numbered cross-referenced figures, eight labeled formalisms
  (union, alias fixed point, request budget, both sitemap yields, modal
  depth, inbound score, augmentation ratio), labeled tables, and a formal
  coverage model; registry gains fig-labeled entries dual-written to
  output/figures/ for the parent validator.

### Changed

- Orchestration review pass: `section_for_path` moved to `profiles.py`
  (research layer no longer imports the acquisition module); `preflight`
  promoted to a CLI subcommand with thin scripts; `cmd_validate` dispatches
  to `pipeline.validate_skills_tree`; derived metrics (sitemap yield,
  augment ratio, mode depth, heavy/biggest section) computed once in the
  analysis record; dead code removed; every module, class, and function in
  `src/fractiskills/` documented.

## [0.1.0] - 2026-09-10

### Added

- Discovery stage: declared-sitemap enumeration plus one bounded,
  robots-respecting breadth-first crawl; redirect and canonical-duplicate
  alias resolution; mechanical section derivation from site paths.
- `AugmentedGenerator`: Skillarum deterministic skill bodies plus declared
  same-origin JSON document augmentation with per-attempt receipts.
- Render orchestration: one Skillarum profile per site section, one
  exact-page target per discovered page, loud per-section failure reporting.
- Tracked, reconciled skill library publication with harness discovery
  index.
- Research layer: aggregated analysis record, skills CSV, five deterministic
  figures with registry, manuscript token variables, and loud token binding.
- `fractiskills` CLI (`discover`, `render`, `publish`, `analyze`, `figures`,
  `research`, `validate`, `run`) and thin numbered scripts.
- Hermetic fixture-site test suite with a 90% branch-coverage gate on
  `src/`; opt-in live-site checks.