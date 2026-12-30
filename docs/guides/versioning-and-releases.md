# Versioning and releases

The planned development version is `2026.12.30`. Use a calendar date
(`YYYY.MM.DD`) for each new development version and mark its numbered
changelog heading as planned until publication.

Keep `pyproject.toml`, `fractiskills.__version__`, `uv.lock`, `CITATION.cff`,
`codemeta.json`, `.zenodo.json`, and the manuscript's `paper.version` and
`publication.intended_version` aligned. The lockfile normalizes leading
zeroes. A planned version carries no publication date or new DOI.

The [v0.1.0 survey](../releases/v0.1.0.md) is the last published edition.
Its identifiers remain under `publication.last_published` in the manuscript
configuration. Keep its tagged metadata, post-deposit citation and archived
observations unchanged. Local fixture readings do not replace that survey.

Before publication, verify the actual deposit and release date, update the
metadata and its tests together, regenerate the readers, run the full test
suite and add release notes under `docs/releases/`. Create a tag or deposit
only with maintainer authorization. Preserve all earlier tags and DOIs.
