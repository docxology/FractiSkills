"""FractiSkills stage orchestration: discover, render sections, publish skills."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

from skillarum.render import validate_skill_package, write_skill_index

from .generator import AugmentedGenerator
from .models import (
    RenderSummary,
    SectionRun,
    SiteInventory,
    SiteSpec,
    write_json_atomic,
)
from .profiles import build_section_profiles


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
            runs.append(
                SectionRun(
                    section=profile.area,
                    profile_id=profile.id,
                    run_id=_latest_run_id(output_dir, profile.id),
                    rendered=tuple(str(path) for path in rendered),
                    target_count=len(profile.targets),
                    ok=True,
                )
            )
        except Exception as exc:  # noqa: BLE001 - one failing section must not stop the others
            runs.append(
                SectionRun(
                    section=profile.area,
                    profile_id=profile.id,
                    run_id=_latest_run_id(output_dir, profile.id, failed=True),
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


def _latest_run_id(output_dir: str, profile_id: str, *, failed: bool = False) -> str:
    """Newest (mtime) run-directory name for ``profile_id`` containing
    ``manifest.json`` (or ``failure.json`` when ``failed``); ``""`` if none."""
    runs_root = Path(output_dir) / "runs"
    if not runs_root.is_dir():
        return ""
    prefix = profile_id
    candidates = [
        run_dir
        for run_dir in runs_root.iterdir()
        if run_dir.name.startswith(prefix) and run_dir.is_dir()
    ]
    if failed:
        candidates = [run_dir for run_dir in candidates if (run_dir / "failure.json").exists()]
    else:
        candidates = [run_dir for run_dir in candidates if (run_dir / "manifest.json").exists()]
    if not candidates:
        return ""
    return max(candidates, key=lambda run_dir: run_dir.stat().st_mtime).name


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


def _assert_render_complete(output_dir: str) -> None:
    """Raise ``ValueError`` unless ``render_summary.json`` shows a complete,
    healthy render whose sections and rendered count match the inventory."""
    summary_path = Path(output_dir) / "data" / "render_summary.json"
    if not summary_path.is_file():
        raise ValueError(f"refusing to publish: render summary missing: {summary_path}")
    try:
        summary = RenderSummary.from_dict(json.loads(summary_path.read_text(encoding="utf-8")))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"refusing to publish: unreadable render summary: {exc}") from exc
    failed = [run.section or run.profile_id for run in summary.runs if not run.ok]
    if failed:
        raise ValueError("refusing to publish: render has failed sections: " + ", ".join(failed))
    inventory_path = Path(output_dir) / "data" / "inventory.json"
    if not inventory_path.is_file():
        raise ValueError(f"refusing to publish: inventory missing: {inventory_path}")
    try:
        inventory = SiteInventory.from_dict(json.loads(inventory_path.read_text(encoding="utf-8")))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"refusing to publish: unreadable inventory: {exc}") from exc
    expected_sections = set(inventory.sections())
    actual_sections = {run.section for run in summary.runs}
    if expected_sections != actual_sections:
        raise ValueError(
            "refusing to publish: render sections do not match inventory "
            f"(render={sorted(actual_sections)}, inventory={sorted(expected_sections)})"
        )
    rendered_total = sum(len(run.rendered) for run in summary.runs)
    if rendered_total != len(inventory.entries):
        raise ValueError(
            "refusing to publish: rendered count does not match inventory "
            f"({rendered_total} rendered, {len(inventory.entries)} in inventory)"
        )


def publish_skills(
    output_dir: str,
    skills_dir: str,
    *,
    allow_partial: bool = False,
) -> dict:
    """Validate and copy rendered packages into the tracked skills tree.

    Refuses to reconcile unless ``render_summary.json`` shows a complete,
    healthy render matching the inventory (pass ``allow_partial=True`` to
    override). Reconciles: packages absent from the current render are
    removed so the tracked tree is always a clean cut of the latest run.
    Writes ``data/publish_receipt.json``. Returns the receipt.
    """
    if not allow_partial:
        _assert_render_complete(output_dir)
    source_root = Path(output_dir) / "skills"
    destination_root = Path(skills_dir)
    if not source_root.is_dir():
        raise ValueError(f"no rendered skills directory: {source_root}")
    published: list[dict] = []
    staged: set[tuple[str, str]] = set()
    for area_dir in sorted(source_root.iterdir()):
        if not area_dir.is_dir() or area_dir.name.startswith("."):
            continue
        for skill_dir in sorted(area_dir.iterdir()):
            if not skill_dir.is_dir() or skill_dir.name.startswith("."):
                continue
            validate_skill_package(skill_dir / "SKILL.md")
            manifest = json.loads((skill_dir / "manifest.json").read_text(encoding="utf-8"))
            destination = destination_root / area_dir.name / skill_dir.name
            if destination.exists():
                shutil.rmtree(destination)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(skill_dir, destination)
            staged.add((area_dir.name, skill_dir.name))
            published.append(
                {
                    "area": area_dir.name,
                    "skill": skill_dir.name,
                    "skill_name": manifest.get("skill_name"),
                    "target_id": manifest.get("target_id"),
                    "source_urls": manifest.get("source_urls", []),
                    "generator": manifest.get("generator"),
                }
            )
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
