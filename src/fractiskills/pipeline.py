"""FractiSkills stage orchestration: discover, render sections, publish skills."""

from __future__ import annotations

import json
import shutil
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from skillarum.render import validate_skill_package, write_skill_index
from skillarum.utils import artifact_name, slugify

from .generator import AugmentedGenerator
from .models import (
    RenderSummary,
    SectionRun,
    SiteInventory,
    SiteSpec,
    load_json,
    write_json_atomic,
    write_text_atomic,
)
from .profiles import build_section_profiles, target_for_entry


def render_site(
    inventory: SiteInventory,
    spec: SiteSpec,
    *,
    output_dir: str,
    backend: str = "deterministic",
    evidence_origin: str = "live",
    refresh: bool = False,
    force_process: bool = False,
    allow_private_hosts: bool = False,
) -> RenderSummary:
    """Render one skill per inventory page via one Skillarum profile per
    section, isolating per-section failures into ``ok=False`` runs; writes
    ``data/render_summary.json`` atomically."""
    from skillarum.pipeline import run_profile

    profiles = build_section_profiles(inventory, spec, allow_private_hosts=allow_private_hosts)
    receipts_path = Path(output_dir) / "data" / "augmentation_receipts.jsonl"
    # All section generators append to the same invocation's ledger, even on failure.
    write_text_atomic(str(receipts_path), "")
    runs: list[SectionRun] = []
    for profile in profiles:
        generator = AugmentedGenerator(
            base_url=spec.base_url,
            bindings=spec.bindings,
            augment_timeout_seconds=spec.augment_timeout_seconds,
            max_response_bytes=spec.crawl_max_response_bytes,
            allow_private_hosts=allow_private_hosts,
            receipts_path=str(receipts_path),
            user_agent=spec.user_agent,
            min_delay_seconds=spec.crawl_min_delay_seconds,
        )
        try:
            rendered = run_profile(
                profile,
                output_dir=output_dir,
                backend=backend,
                refresh=refresh,
                force_process=force_process,
                generator=generator,
                evidence_origin=evidence_origin,
            )
            # The package records the exact run, even if an older directory
            # has a newer modification time. Publication checks every package.
            manifest = load_json(str(rendered[0].with_name("manifest.json")))
            runs.append(
                SectionRun(
                    section=profile.area,
                    profile_id=profile.id,
                    run_id=manifest["run_id"],
                    # A later publish may run from a different working directory.
                    rendered=tuple(str(path.absolute()) for path in rendered),
                    target_count=len(profile.targets),
                    ok=True,
                )
            )
        except Exception as exc:  # noqa: BLE001 - one failing section must not stop the others
            runs.append(
                SectionRun(
                    section=profile.area,
                    profile_id=profile.id,
                    run_id=_latest_failure_id(output_dir, profile.id),
                    target_count=len(profile.targets),
                    ok=False,
                    error=f"{type(exc).__name__}: {exc}"[:500],
                )
            )
    summary = RenderSummary(
        generated_at=datetime.now(UTC).isoformat(),
        backend=backend,
        evidence_origin=evidence_origin,
        runs=tuple(runs),
    )
    write_json_atomic(f"{output_dir}/data/render_summary.json", summary.to_dict())
    return summary


def _latest_failure_id(output_dir: str, profile_id: str) -> str:
    """Locate the most recent failure report when no package was returned."""
    reports = (Path(output_dir) / "runs").glob(f"{slugify(profile_id)}--*/failure.json")
    latest = max(reports, key=lambda report: report.stat().st_mtime, default=None)
    return latest.parent.name if latest is not None else ""


def validate_skills_tree(skills_dir: str) -> tuple[int, list[str]]:
    """Validate every ``<area>/<skill>/SKILL.md`` package under ``skills_dir``
    and rewrite the discovery index.

    Returns the validated count and one message per failed package; the
    index is rewritten from whatever complete packages remain.
    """
    count = 0
    failures: list[str] = []
    for skill_path in sorted(Path(skills_dir).glob("*/*/SKILL.md")):
        count += 1
        try:
            validate_skill_package(skill_path)
        except (ValueError, OSError) as exc:
            failures.append(f"{skill_path}: {exc}")
    write_skill_index(Path(skills_dir))
    return count, failures


def _publication_inputs(
    output_dir: str, allow_partial: bool
) -> tuple[RenderSummary | None, SiteInventory | None]:
    """Read the selection and the inventory required for ordinary publication."""
    summary_path = Path(output_dir) / "data" / "render_summary.json"
    if not summary_path.is_file():
        if allow_partial and not summary_path.exists() and not summary_path.is_symlink():
            return None, None
        raise ValueError(f"refusing to publish: render summary missing: {summary_path}")
    try:
        data = json.loads(summary_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("runs", []), list):
            raise ValueError("expected a list of section runs")
        for run in data.get("runs", []):
            if (
                not isinstance(run, dict)
                or not isinstance(run.get("ok"), bool)
                or not isinstance(run.get("rendered"), list)
            ):
                raise ValueError("expected an explicit section status and rendered paths")
        summary = RenderSummary.from_dict(data)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"refusing to publish: unreadable render summary: {exc}") from exc
    if allow_partial:
        return summary, None
    failed = [run.section or run.profile_id for run in summary.runs if not run.ok]
    if failed:
        raise ValueError("refusing to publish: render has failed sections: " + ", ".join(failed))
    inventory_path = Path(output_dir) / "data" / "inventory.json"
    if not inventory_path.is_file():
        raise ValueError(f"refusing to publish: inventory missing: {inventory_path}")
    try:
        data = json.loads(inventory_path.read_text(encoding="utf-8"))
        # The general reader supplies defaults for older research artifacts.
        # Reconciliation needs an explicit statement of discovery completeness.
        if not isinstance(data, dict) or not isinstance(data.get("incomplete"), bool):
            raise ValueError("expected a boolean incomplete flag")
        if not isinstance(data.get("entries"), list) or not data["entries"]:
            raise ValueError("expected a nonempty list of inventory entries")
        inventory = SiteInventory.from_dict(data)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"refusing to publish: unreadable inventory: {exc}") from exc
    if inventory.incomplete:
        raise ValueError("refusing to publish: discovery inventory is incomplete")
    sections = inventory.sections()
    expected_sections = set(sections)
    actual_sections = {run.section for run in summary.runs}
    if expected_sections != actual_sections:
        raise ValueError(
            "refusing to publish: render sections do not match inventory "
            f"(render={sorted(actual_sections)}, inventory={sorted(expected_sections)})"
        )
    rendered_total = sum(len(run.rendered) for run in summary.runs)
    if rendered_total != len(inventory.entries) or any(
        len(run.rendered) != len(sections[run.section]) or run.target_count != len(run.rendered)
        for run in summary.runs
    ):
        raise ValueError(
            "refusing to publish: rendered count does not match inventory "
            f"({rendered_total} rendered, {len(inventory.entries)} in inventory)"
        )
    return summary, inventory


def _selected_packages(source_root: Path, summary: RenderSummary | None) -> list[Path]:
    """Select current packages by their recorded paths, never by old directory contents."""
    if summary is None:
        # Explicit recovery without a summary is the only directory-based import.
        return sorted(
            path
            for path in source_root.glob("*/*")
            if path.is_dir()
            and not path.name.startswith(".")
            and not path.parent.name.startswith(".")
        )

    selected: set[Path] = set()
    for run in summary.runs:
        if not run.ok:
            continue
        for recorded in run.rendered:
            path = Path(recorded)
            area = source_root / artifact_name(run.section)
            candidate = area / path.parent.name
            if (
                path.name != "SKILL.md"
                or not path.parent.name
                or path.parent.name.startswith(".")
                or area.is_symlink()
                or candidate.is_symlink()
                or path.parent.resolve() != candidate.resolve()
                or not path.is_file()
            ):
                raise ValueError(f"refusing to publish: invalid rendered package: {recorded}")
            if candidate in selected:
                raise ValueError(f"refusing to publish: duplicate rendered package: {recorded}")
            selected.add(candidate)
    return sorted(selected)


def publish_skills(
    output_dir: str,
    skills_dir: str,
    *,
    allow_partial: bool = False,
) -> dict:
    """Validate and copy rendered packages into the tracked skills tree.

    Require a complete inventory and matching successful render by default.
    Recovery (``allow_partial=True``) requires at least one selected package
    and imports the render directory only when the summary is missing.
    Reconciliation removes packages absent from the selection.
    Writes ``data/publish_receipt.json``. Returns the receipt.
    """
    summary, inventory = _publication_inputs(output_dir, allow_partial)
    source_root = Path(output_dir) / "skills"
    destination_root = Path(skills_dir)
    if not source_root.is_dir():
        raise ValueError(f"no rendered skills directory: {source_root}")
    published: list[dict] = []
    staged: set[tuple[str, str]] = set()
    # Check the entire selection before replacing any previously published package.
    packages = _selected_packages(source_root, summary)
    if allow_partial and not packages:
        raise ValueError("refusing to publish: no packages selected for recovery")
    actual = Counter()
    for skill_dir in packages:
        validate_skill_package(skill_dir / "SKILL.md")
        manifest = load_json(str(skill_dir / "manifest.json"))
        if inventory is not None:
            # The slug alone can match a different URL, including a case variant.
            requested = tuple(page["requested_url"] for page in manifest["pages"])
            key = (
                skill_dir.parent.name,
                manifest["target_id"],
                requested,
                manifest["profile_id"],
                manifest.get("run_id"),
            )
            actual[key] += 1
        published.append(
            {
                "area": skill_dir.parent.name,
                "skill": skill_dir.name,
                "skill_name": manifest.get("skill_name"),
                "target_id": manifest.get("target_id"),
                "source_urls": manifest.get("source_urls", []),
                "generator": manifest.get("generator"),
            }
        )
    if inventory is not None and summary is not None:
        runs = {run.section: run for run in summary.runs}
        expected = Counter(
            (
                artifact_name(entry.section),
                target_for_entry(entry).id,
                (entry.url,),
                runs[entry.section].profile_id,
                runs[entry.section].run_id,
            )
            for entry in inventory.entries
        )
        if actual != expected:
            raise ValueError("refusing to publish: rendered targets do not match inventory")
    for skill_dir in packages:
        area = skill_dir.parent.name
        destination = destination_root / area / skill_dir.name
        if destination.exists():
            shutil.rmtree(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(skill_dir, destination)
        staged.add((area, skill_dir.name))
    # Reconcile stale packages that a previous publish left behind.
    if destination_root.exists():
        for area_dir in sorted(destination_root.iterdir()):
            if not area_dir.is_dir():
                continue
            for skill_dir in sorted(area_dir.iterdir()):
                if skill_dir.is_dir() and (area_dir.name, skill_dir.name) not in staged:
                    shutil.rmtree(skill_dir)
    index_path = write_skill_index(destination_root)
    receipt = {
        "published_at": datetime.now(UTC).isoformat(),
        "skills_dir": str(destination_root),
        "index_path": str(index_path),
        "count": len(published),
        "skills": sorted(published, key=lambda item: (item["area"], item["skill"])),
    }
    write_json_atomic(f"{output_dir}/data/publish_receipt.json", receipt)
    return receipt
