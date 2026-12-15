# -*- coding: utf-8 -*-
"""Prune generated history under ``output/`` while keeping latest deliverables.

Default mode is a dry run.  Pass ``--apply`` to delete the planned paths.
The cleanup is intentionally conservative:

* timestamps project runs keep the latest complete nesting run plus a newer
  numbered/audit run when one exists;
* ``output/analysis_yuefu`` keeps the highest version of each deliverable
  series;
* repeated smoke/seed/plugin/platinum experiment families keep the latest
  member;
* root logs, probe DXFs and the audit cache are treated as process files;
* duplicate MCP job directories keep the latest manifest per input file;
* ``api_jobs`` (SQLite-backed runtime state), ``host_acceptance`` and
  ``drawing_profiles`` are never touched.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

_TIMESTAMPED_RUN = re.compile(r"^(\d{8}_\d{6})_(.+)$")
_VERSION_SUFFIX = re.compile(r"^(?P<base>.+?)(?:_v(?P<version>\d+))?$")
_PROTECTED_DIRS = {"api_jobs", "host_acceptance"}


@dataclass
class CleanupItem:
    path: str
    kind: str
    reason: str
    files: int = 0
    bytes: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "kind": self.kind,
            "reason": self.reason,
            "files": self.files,
            "bytes": self.bytes,
        }


@dataclass
class CleanupPlan:
    output_root: Path
    items: list[CleanupItem] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        total_files = sum(item.files for item in self.items)
        total_bytes = sum(item.bytes for item in self.items)
        return {
            "output_root": str(self.output_root),
            "delete": [item.as_dict() for item in self.items],
            "kept": self.kept,
            "summary": {
                "delete_paths": len(self.items),
                "delete_files": total_files,
                "delete_bytes": total_bytes,
                "delete_mb": round(total_bytes / (1024 * 1024), 2),
            },
        }


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _measure(path: Path) -> tuple[int, int]:
    if path.is_file():
        return 1, path.stat().st_size
    files = 0
    total = 0
    for child in path.rglob("*"):
        if child.is_file():
            files += 1
            total += child.stat().st_size
    return files, total


def _add_delete(
    plan: CleanupPlan,
    root: Path,
    path: Path,
    reason: str,
) -> None:
    resolved_root = root.resolve()
    resolved_path = path.resolve()
    if resolved_path == resolved_root:
        raise ValueError("refusing to remove the output root")
    if resolved_root not in resolved_path.parents:
        raise ValueError(f"path escapes output root: {resolved_path}")
    files, size = _measure(resolved_path)
    plan.items.append(
        CleanupItem(
            path=_relative(resolved_path, resolved_root),
            kind="dir" if resolved_path.is_dir() else "file",
            reason=reason,
            files=files,
            bytes=size,
        )
    )


def _has_nested_dxf(directory: Path) -> bool:
    return any(
        path.is_file()
        and "_nested_" in path.name
        and path.suffix.lower() == ".dxf"
        for path in directory.rglob("*")
    )


def _has_numbered_dxf(directory: Path) -> bool:
    return any(
        path.is_file()
        and path.name.endswith("_numbered_原位.dxf")
        for path in directory.rglob("*")
    )


def _select_timestamped_runs(root: Path, plan: CleanupPlan) -> None:
    groups: dict[str, list[tuple[str, Path]]] = {}
    for child in root.iterdir():
        if not child.is_dir() or child.name in _PROTECTED_DIRS:
            continue
        match = _TIMESTAMPED_RUN.match(child.name)
        if not match:
            continue
        groups.setdefault(match.group(2), []).append(
            (match.group(1), child)
        )

    for project, entries in sorted(groups.items()):
        entries.sort(key=lambda item: item[0])
        full_runs = [
            (stamp, path)
            for stamp, path in entries
            if _has_nested_dxf(path)
        ]
        numbered_runs = [
            (stamp, path)
            for stamp, path in entries
            if _has_numbered_dxf(path)
        ]
        keep: dict[Path, str] = {}
        if full_runs:
            stamp, path = full_runs[-1]
            keep[path] = "latest_complete_nesting"
        if numbered_runs:
            stamp, path = numbered_runs[-1]
            if not keep:
                keep[path] = "latest_numbered_or_audit"
            else:
                kept_stamp = max(
                    entry[0] for entry in entries if entry[1] in keep
                )
                if stamp > kept_stamp:
                    keep[path] = "newer_numbered_or_audit"
        if not keep:
            stamp, path = entries[-1]
            keep[path] = "only_remaining_run"

        for _stamp, path in entries:
            if path in keep:
                plan.kept.append(
                    f"{_relative(path, root)} ({keep[path]})"
                )
            else:
                _add_delete(
                    plan,
                    root,
                    path,
                    f"older timestamped run for project {project}",
                )


def _version_key(path: Path) -> tuple[str, str, int]:
    match = _VERSION_SUFFIX.match(path.stem)
    if not match:
        return path.stem, path.suffix.lower(), 1
    base = match.group("base").replace("_完整", "")
    version = int(match.group("version") or 1)
    return base, path.suffix.lower(), version


def _select_analysis_yuefu_versions(root: Path, plan: CleanupPlan) -> None:
    analysis = root / "analysis_yuefu"
    if not analysis.is_dir():
        return
    groups: dict[tuple[str, str], list[tuple[int, float, Path]]] = {}
    for path in analysis.iterdir():
        if not path.is_file():
            continue
        base, suffix, version = _version_key(path)
        groups.setdefault((base, suffix), []).append(
            (version, path.stat().st_mtime, path)
        )

    for entries in groups.values():
        entries.sort(key=lambda item: (item[0], item[1], item[2].name))
        keep_path = entries[-1][2]
        plan.kept.append(
            f"{_relative(keep_path, root)} (latest version)"
        )
        for _version, _mtime, path in entries[:-1]:
            _add_delete(
                plan,
                root,
                path,
                "older analysis_yuefu version",
            )


def _is_in_family(name: str, family: str) -> bool:
    if family == "saw":
        return name.startswith("saw_")
    if family == "dsh_plugin":
        return name.startswith("dsh_plugin_local_")
    if family == "riva_lh_buh":
        return name == "riva_lh_buh_nesting" or name.startswith(
            "riva_cut_seed"
        )
    if family == "platinum":
        return name in {"platinum_nesting", "platinum_min_sheets"}
    return False


def _select_experiment_families(root: Path, plan: CleanupPlan) -> None:
    families = ("saw", "dsh_plugin", "riva_lh_buh", "platinum")
    for family in families:
        members = [
            path
            for path in root.iterdir()
            if path.is_dir() and _is_in_family(path.name, family)
        ]
        if len(members) <= 1:
            if members:
                plan.kept.append(
                    f"{_relative(members[0], root)} (experiment family {family})"
                )
            continue
        members.sort(
            key=lambda path: (
                path.stat().st_mtime,
                "ready" in path.name,
                path.name,
            )
        )
        keep_path = members[-1]
        plan.kept.append(
            f"{_relative(keep_path, root)} (latest {family} experiment)"
        )
        for path in members[:-1]:
            _add_delete(
                plan,
                root,
                path,
                f"older {family} experiment",
            )


def _select_mcp_duplicate_jobs(root: Path, plan: CleanupPlan) -> None:
    mcp_root = root / "mcp_jobs"
    if not mcp_root.is_dir():
        return
    groups: dict[tuple[str, str], list[Path]] = {}
    for jobs_dir in mcp_root.rglob("jobs"):
        if not jobs_dir.is_dir():
            continue
        for job_dir in jobs_dir.iterdir():
            if not job_dir.is_dir():
                continue
            manifest_path = job_dir / "manifest.json"
            if not manifest_path.is_file():
                continue
            try:
                manifest = json.loads(
                    manifest_path.read_text(encoding="utf-8-sig")
                )
            except (OSError, json.JSONDecodeError):
                continue
            dxf_path = str(manifest.get("dxf_path") or "").strip()
            if not dxf_path:
                continue
            host = str(jobs_dir.parent.relative_to(mcp_root))
            groups.setdefault((host, dxf_path), []).append(job_dir)

    for (_host, _dxf_path), jobs in groups.items():
        if len(jobs) <= 1:
            continue
        jobs.sort(key=lambda path: (path.stat().st_mtime, path.name))
        keep_path = jobs[-1]
        plan.kept.append(
            f"{_relative(keep_path, root)} (latest MCP job for input)"
        )
        for job_dir in jobs[:-1]:
            _add_delete(
                plan,
                root,
                job_dir,
                "older duplicate MCP job for the same input",
            )


def _select_root_process_files(root: Path, plan: CleanupPlan) -> None:
    for path in root.iterdir():
        if path.is_file() and path.suffix.lower() == ".log":
            _add_delete(plan, root, path, "root process log")
        elif (
            path.is_file()
            and path.suffix.lower() == ".dxf"
            and path.name.startswith("_")
            and "probe" in path.name.lower()
        ):
            _add_delete(plan, root, path, "root probe DXF")
    cache_dir = root / ".cache"
    if cache_dir.is_dir():
        _add_delete(plan, root, cache_dir, "regenerable audit cache")


def build_cleanup_plan(output_root: str | Path) -> CleanupPlan:
    root = Path(output_root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(root)
    plan = CleanupPlan(output_root=root)
    _select_root_process_files(root, plan)
    _select_timestamped_runs(root, plan)
    _select_analysis_yuefu_versions(root, plan)
    _select_experiment_families(root, plan)
    _select_mcp_duplicate_jobs(root, plan)
    return plan


def apply_cleanup_plan(plan: CleanupPlan) -> None:
    root = plan.output_root.resolve()
    for item in plan.items:
        target = (root / item.path).resolve()
        if target == root or root not in target.parents:
            raise ValueError(f"refusing to delete outside output root: {target}")
        if not target.exists():
            continue
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Prune older generated output history while keeping latest "
            "deliverables per project. Default is dry-run."
        ),
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=PROJECT_ROOT / "output",
        help="output directory (default: <project>/output)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="actually delete planned paths (default: dry-run only)",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        help="optional JSON report path",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    plan = build_cleanup_plan(args.root)
    payload = plan.as_dict()
    payload["applied"] = bool(args.apply)
    payload["generated_at"] = datetime.now().isoformat(timespec="seconds")
    if args.apply:
        apply_cleanup_plan(plan)
        payload["summary"]["deleted"] = True
    else:
        payload["summary"]["deleted"] = False
    if args.manifest:
        manifest_path = args.manifest.expanduser().resolve()
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
