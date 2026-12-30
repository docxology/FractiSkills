# Operations

The [local verification guide](quickstart.md) exercises the same stage
contracts with a benign synthetic site. The [source policy](policies.md)
defines the requirements for a separately authorized live observation.

## Configuration and artifacts

The reviewed [site specification](../data/sources/ssvibelandia.yaml) declares
the origin, sitemap, acquisition budgets, and same-origin bindings. The package
stage commands accept an alternate spec and output directory. Use their
`--help` output for exact options. The
[manuscript configuration](manuscript/config.yaml) supplies paper metadata,
publication identifiers, and render formats.

| Stage | Output |
| --- | --- |
| Discovery | `output/data/inventory.json`, including aliases and sitemap/crawl provenance |
| Rendering | `output/skills/`, run manifests, and augmentation receipts |
| Publication | Validated packages and an index under the selected skills directory, plus a publish receipt |
| Research | `output/data/fractiskills_analysis.json`, `skills.csv`, figure registry, variables, and manuscript receipt |
| Template | `output/manuscript/`, generated figures, combined PDF and HTML, and validation reports |

Fixture publication uses `output/fixture-skills/`. A project-native CLI
invocation can set a different skills directory explicitly. The default
tracked `skills/` tree belongs to the published corpus.

## Reusing an output directory

Each render starts a fresh `output/data/augmentation_receipts.jsonl`. All
sections append to it. A cached skill keeps its provenance in its manifest
without adding an attempt to the new run. Archive previous receipts before
rendering again if you need a history.

Publication selects packages from successful sections in
`output/data/render_summary.json`. Render records absolute package paths,
so publication can run from another working directory. Ordinary publication
requires a nonempty inventory with `incomplete` set to `false`. It checks
section status and counts, then compares package target IDs, requested URLs,
profiles, and run IDs with the inventory and render summary. A complete run
removes stale packages from the tree and index even if they remain in the
render directory.

Discovery marks the inventory incomplete if the sitemap exceeds the byte
budget, fails request policy, or contains malformed or relative locations.
Crawl limits, blocked fetches, and unresolved pages also block ordinary
publication. Discovery requires nonblank HTTP 200 page responses and flags
partial content (HTTP 206) even when it contains valid HTML. The crawler
flags rejected non-page responses, including linked PDF or JSON downloads.
These block publication too, since they may have replaced an HTML page.

The original crawl must reach each retained sitemap identity at depth zero.
If a sitemap URL returns HTTP 404 or 410, only a second 404 or 410 from
its exact retry can confirm removal. A failed retry such as HTTP 403
leaves discovery incomplete. A retry or a deeper redirect can recover
the page while skipping its descendants. Discovery also flags any URL
that appears both present and absent, in either order, including redirect
hops and declared canonical URLs. Links observed on a duplicate or retry
also require a visit during the original crawl at the expected depth or
shallower, within the configured depth limit.

An incomplete discovery stops the full run. A separate render can still
succeed, but ordinary publication preserves the tree, index, and prior receipt.
Inspect `crawl_warnings` in `output/data/inventory.json`, resolve the
acquisition problem, then repeat discovery and rendering. A valid empty
sitemap, filtered off-site or unsupported-scheme entries, and consistent
HTTP 404 or 410 page removals do not by themselves make discovery incomplete.
A link found only by the crawl gets no separate sitemap retry.

Older inventories may omit warnings for partial responses or skipped links,
or record a sitemap rejection only as a warning. Repeat discovery and
rendering before publishing from those outputs.

Use `publish --allow-partial-publish` only for intentional recovery. It
skips inventory checks, selects successful sections, and removes published
packages outside that selection. If the summary is missing, this override
imports every package in the render directory, so review its contents
first. Recovery refuses an empty selection in either case.

## Recovery

Keep inventory, render summary, receipts, and skill packages from the same
run. The offline research step reads these persisted inputs. Check
`output/data/render_summary.json` for failed sections and the corresponding
`output/runs/<run-id>/failure.json` for diagnostics. An incomplete run can be
investigated before performing any publication reconciliation.

Retain old observation receipts independently of a fresh run. The archived
[version evidence](release_evidence.md) documents which inputs are publicly
available for the existing release. A local fixture run cannot regenerate
the original live observation.
