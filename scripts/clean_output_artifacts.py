# -*- coding: utf-8 -*-
"""Prune generated history while preserving explicit project anchors.

Default mode is a dry run.  Pass ``--apply`` to execute the plan.

The legacy mode scans ``output/`` conservatively:

* timestamped project runs keep the latest complete nesting run plus a newer
  numbered/audit run when one exists;
* ``output/analysis_yuefu`` keeps the highest version of each deliverable
  series;
* repeated smoke/seed/plugin/platinum experiment families keep the latest
  member;
* root logs, probe DXFs and the audit cache are treated as process files;
* duplicate MCP job directories keep the latest manifest per input file;
* ``api_jobs`` (SQLite-backed runtime state), ``host_acceptance`` and
  ``drawing_profiles`` are never touched.

Policy mode accepts an explicit JSON policy with relative ``delete``,
``backup_then_delete``, ``keep`` and ``duplicate_job_roots`` entries.  Backup
items are copied to ``--backup-root`` and every file is SHA-256 verified before
any source path is removed.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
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
_POLICY_KEYS = {
    "schema_version",
    "description",
    "delete",
    "backup_then_delete",
    "keep",
    "duplicate_job_roots",
}
_POLICY_SCHEMA_VERSION = "1.0.0"
_SHA_CHUNK_BYTES = 1024 * 1024


class CleanupError(ValueError):
    """Raised when a cleanup policy or backup operation is unsafe."""


@dataclass
class CleanupItem:
    path: str
    kind: str
    reason: str
    files: int = 0
    bytes: int = 0
    action: str = "delete"
    destination: str | None = None

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "path": self.path,
            "source": self.path,
            "kind": self.kind,
            "reason": self.reason,
            "files": self.files,
            "bytes": self.bytes,
            "action": self.action,
        }
        if self.destination is not None:
            payload["destination"] = self.destination
        return payload


@dataclass
class CleanupPlan:
    output_root: Path
    items: list[CleanupItem] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    project_root: Path | None = None
    backup_root: Path | None = None
    policy_path: str | None = None
    policy: dict[str, Any] | None = None

    @property
    def source_root(self) -> Path:
        return self.project_root or self.output_root

    def as_dict(self) -> dict[str, Any]:
        total_files = sum(item.files for item in self.items)
        total_bytes = sum(item.bytes for item in self.items)
        backup_items = [
            item for item in self.items
            if item.action == "backup_then_delete"
        ]
        direct_items = [
            item for item in self.items if item.action == "delete"
        ]
        payload: dict[str, Any] = {
            "output_root": str(self.output_root),
            "delete": [item.as_dict() for item in self.items],
            "kept": self.kept,
            "summary": {
                "delete_paths": len(self.items),
                "delete_files": total_files,
                "delete_bytes": total_bytes,
                "delete_mb": round(total_bytes / (1024 * 1024), 2),
                "direct_delete_paths": len(direct_items),
                "direct_delete_bytes": sum(
                    item.bytes for item in direct_items
                ),
                "backup_then_delete_paths": len(backup_items),
                "backup_then_delete_bytes": sum(
                    item.bytes for item in backup_items
                ),
            },
        }
        payload["totals"] = dict(payload["summary"])
        if self.project_root is not None:
            payload["project_root"] = str(self.project_root)
        if self.backup_root is not None:
            payload["backup_root"] = str(self.backup_root)
        if self.policy_path is not None:
            payload["policy"] = self.policy_path
        return payload


def _utc_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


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
        raise CleanupError("refusing to remove the cleanup root")
    if resolved_root not in resolved_path.parents:
        raise CleanupError(f"path escapes cleanup root: {resolved_path}")
    files, size = _measure(resolved_path)
    plan.items.append(
        CleanupItem(
            path=_relative(resolved_path, resolved_root),
            kind="dir" if resolved_path.is_dir() else "file",
            reason=reason,
            files=files,
            bytes=size,
            action="delete",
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
            _stamp, path = full_runs[-1]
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
            _stamp, path = entries[-1]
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


def _manifest_dxf_path(job_dir: Path) -> str | None:
    manifest_path = job_dir / "manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(
            manifest_path.read_text(encoding="utf-8-sig")
        )
    except (OSError, json.JSONDecodeError):
        return None
    value = str(manifest.get("dxf_path") or "").strip()
    return value or None


def _job_sort_key(path: Path) -> tuple[float, str]:
    manifest_path = path / "manifest.json"
    timestamp = 0.0
    if manifest_path.is_file():
        try:
            manifest = json.loads(
                manifest_path.read_text(encoding="utf-8-sig")
            )
            updated = manifest.get("updated_at")
            if updated is not None:
                timestamp = float(updated)
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass
    if timestamp == 0.0:
        timestamp = path.stat().st_mtime
    return timestamp, path.name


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
            dxf_path = _manifest_dxf_path(job_dir)
            if not dxf_path:
                continue
            host = str(jobs_dir.parent.relative_to(mcp_root))
            groups.setdefault((host, dxf_path), []).append(job_dir)

    for (_host, _dxf_path), jobs in groups.items():
        if len(jobs) <= 1:
            continue
        jobs.sort(key=_job_sort_key)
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
    plan = CleanupPlan(
        output_root=root,
        project_root=root,
    )
    _select_root_process_files(root, plan)
    _select_timestamped_runs(root, plan)
    _select_analysis_yuefu_versions(root, plan)
    _select_experiment_families(root, plan)
    _select_mcp_duplicate_jobs(root, plan)
    return plan


def load_cleanup_policy(
    policy: str | Path | dict[str, Any],
) -> dict[str, Any]:
    """Load and validate an explicit policy object."""
    policy_path: str | None = None
    if isinstance(policy, dict):
        raw = dict(policy)
    else:
        path = Path(policy).expanduser().resolve()
        policy_path = str(path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except OSError as exc:
            raise CleanupError(f"cannot read cleanup policy: {path}") from exc
        except json.JSONDecodeError as exc:
            raise CleanupError(
                f"cleanup policy is not valid JSON: {path}: {exc}"
            ) from exc
        if not isinstance(raw, dict):
            raise CleanupError("cleanup policy must be a JSON object")
        raw["_policy_path"] = policy_path
    unknown = sorted(set(raw) - _POLICY_KEYS - {"_policy_path"})
    if unknown:
        raise CleanupError(
            "unknown cleanup policy keys: " + ", ".join(unknown)
        )
    normalized: dict[str, Any] = {
        "schema_version": str(
            raw.get("schema_version") or _POLICY_SCHEMA_VERSION
        ),
        "description": str(raw.get("description") or ""),
        "_policy_path": policy_path,
    }
    for key in (
        "delete",
        "backup_then_delete",
        "keep",
        "duplicate_job_roots",
    ):
        values = raw.get(key, [])
        if not isinstance(values, list) or any(
            not isinstance(value, str) or not value.strip()
            for value in values
        ):
            raise CleanupError(
                f"cleanup policy {key} must be a list of non-empty strings"
            )
        normalized[key] = [value.strip() for value in values]
    return normalized


def _resolve_policy_pattern(
    root: Path,
    pattern: str,
    *,
    purpose: str,
) -> list[Path]:
    pattern_path = Path(pattern)
    if pattern_path.is_absolute() or ".." in pattern_path.parts:
        raise CleanupError(
            f"{purpose} pattern must stay inside project root: {pattern}"
        )
    matches = sorted(
        {
            path.resolve()
            for path in root.glob(pattern)
            if path.exists() or path.is_symlink()
        },
        key=lambda path: (len(path.parts), path.as_posix()),
    )
    for path in matches:
        if path == root or root not in path.parents:
            raise CleanupError(
                f"{purpose} path escapes project root: {path}"
            )
    return matches


def _paths_overlap(left: Path, right: Path) -> bool:
    return (
        left == right
        or left in right.parents
        or right in left.parents
    )


def _explicit_keep_paths(
    root: Path,
    patterns: list[str],
) -> list[Path]:
    kept: set[Path] = set()
    for pattern in patterns:
        pattern_path = Path(pattern)
        if pattern_path.is_absolute() or ".." in pattern_path.parts:
            raise CleanupError(
                f"keep pattern must stay inside project root: {pattern}"
            )
        resolved_exact = (root / pattern_path).resolve()
        kept.add(resolved_exact)
        for matched in root.glob(pattern):
            kept.add(matched.resolve())
    for path in kept:
        if path == root or root not in path.parents:
            raise CleanupError(
                f"keep path escapes project root: {path}"
            )
    return sorted(kept, key=lambda path: (len(path.parts), path.as_posix()))


def _is_explicitly_kept(
    path: Path,
    keep_paths: list[Path],
    keep_patterns: list[str],
    project_root: Path,
) -> bool:
    for kept in keep_paths:
        if _paths_overlap(path, kept):
            return True
    relative = _relative(path, project_root)
    return any(
        fnmatch.fnmatch(relative, pattern)
        or fnmatch.fnmatch(path.name, pattern)
        for pattern in keep_patterns
    )


def _add_policy_item(
    plan: CleanupPlan,
    root: Path,
    path: Path,
    *,
    action: str,
    reason: str,
    backup_root: Path | None,
) -> None:
    resolved = path.resolve()
    if resolved == root or root not in resolved.parents:
        raise CleanupError(f"policy path escapes project root: {resolved}")
    files, size = _measure(resolved)
    destination = None
    if action == "backup_then_delete":
        if backup_root is None:
            destination = None
        else:
            destination_path = backup_root / _relative(resolved, root)
            if backup_root not in destination_path.resolve().parents:
                raise CleanupError(
                    f"backup destination escapes backup root: {destination_path}"
                )
            destination = str(destination_path)
    plan.items.append(
        CleanupItem(
            path=_relative(resolved, root),
            kind="dir" if resolved.is_dir() else "file",
            reason=reason,
            files=files,
            bytes=size,
            action=action,
            destination=destination,
        )
    )


def _dedupe_nested_items(items: list[CleanupItem]) -> list[CleanupItem]:
    """Drop child entries subsumed by an explicitly selected parent."""
    selected: list[CleanupItem] = []
    for item in sorted(
        items,
        key=lambda entry: (
            len(Path(entry.path).parts),
            entry.path,
        ),
    ):
        current = Path(item.path)
        covered = False
        for parent in selected:
            parent_path = Path(parent.path)
            if current == parent_path or parent_path in current.parents:
                if parent.action != item.action:
                    raise CleanupError(
                        "policy actions overlap for "
                        f"{parent.path} and {item.path}"
                    )
                covered = True
                break
        if not covered:
            selected.append(item)
    return selected


def _policy_duplicate_jobs(
    root: Path,
    job_roots: list[str],
    keep_paths: list[Path],
    keep_patterns: list[str],
    backup_root: Path | None,
) -> tuple[list[CleanupItem], list[str]]:
    items: list[CleanupItem] = []
    kept: list[str] = []
    seen_jobs: set[Path] = set()
    for raw_root in job_roots:
        job_root = (root / raw_root).resolve()
        if job_root == root or root not in job_root.parents:
            raise CleanupError(
                f"duplicate_job_roots escapes project root: {raw_root}"
            )
        if not job_root.is_dir():
            continue
        if job_root.name == "jobs":
            jobs_dirs = [job_root]
        else:
            jobs_dirs = [
                path for path in job_root.rglob("jobs")
                if path.is_dir()
            ]
        for jobs_dir in jobs_dirs:
            resolved_jobs_dir = jobs_dir.resolve()
            jobs_dir_relative = _relative(resolved_jobs_dir, root)
            jobs_dir_kept = any(
                resolved_jobs_dir == kept
                or kept in resolved_jobs_dir.parents
                for kept in keep_paths
            ) or any(
                fnmatch.fnmatch(jobs_dir_relative, pattern)
                or fnmatch.fnmatch(resolved_jobs_dir.name, pattern)
                for pattern in keep_patterns
            )
            if jobs_dir_kept:
                kept.append(
                    f"{jobs_dir_relative} "
                    "(explicitly kept job root)"
                )
                continue
            groups: dict[tuple[str, str], list[Path]] = {}
            for job_dir in sorted(jobs_dir.iterdir()):
                if not job_dir.is_dir() or job_dir.resolve() in seen_jobs:
                    continue
                dxf_path = _manifest_dxf_path(job_dir)
                if not dxf_path:
                    continue
                groups.setdefault((str(jobs_dir), dxf_path), []).append(
                    job_dir
                )
            for (_jobs_dir, dxf_path), jobs in groups.items():
                if len(jobs) <= 1:
                    continue
                jobs.sort(key=_job_sort_key)
                explicit = [
                    job for job in jobs
                    if _is_explicitly_kept(
                        job.resolve(),
                        keep_paths,
                        keep_patterns,
                        root,
                    )
                ]
                keeper = explicit[-1] if explicit else jobs[-1]
                rel_keeper = _relative(keeper.resolve(), root)
                kept.append(
                    f"{rel_keeper} (latest/kept duplicate-job input: {dxf_path})"
                )
                seen_jobs.add(keeper.resolve())
                for job in jobs:
                    seen_jobs.add(job.resolve())
                    if job == keeper:
                        continue
                    temporary = CleanupPlan(
                        output_root=root,
                        project_root=root,
                    )
                    _add_policy_item(
                        temporary,
                        root,
                        job,
                        action="backup_then_delete",
                        reason=(
                            "older duplicate job for input " + dxf_path
                        ),
                        backup_root=backup_root,
                    )
                    items.append(temporary.items[-1])
    return items, kept


def build_policy_cleanup_plan(
    project_root: str | Path,
    policy: str | Path | dict[str, Any],
    *,
    backup_root: str | Path | None = None,
) -> CleanupPlan:
    root = Path(project_root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(root)
    normalized = load_cleanup_policy(policy)
    resolved_backup = (
        Path(backup_root).expanduser().resolve()
        if backup_root is not None
        else None
    )
    if resolved_backup is not None and (
        resolved_backup == root
        or root in resolved_backup.parents
        or resolved_backup in root.parents
    ):
        raise CleanupError(
            "backup_root must be outside the project workspace"
        )
    keep_patterns = list(normalized["keep"])
    keep_paths = _explicit_keep_paths(root, keep_patterns)
    plan = CleanupPlan(
        output_root=root,
        project_root=root,
        backup_root=resolved_backup,
        policy_path=normalized.get("_policy_path"),
        policy=normalized,
    )
    plan.kept.extend(str(path.relative_to(root).as_posix()) for path in keep_paths)

    candidates: list[CleanupItem] = []
    for key, action in (
        ("delete", "delete"),
        ("backup_then_delete", "backup_then_delete"),
    ):
        for pattern in normalized[key]:
            for matched in _resolve_policy_pattern(
                root,
                pattern,
                purpose=key,
            ):
                if _is_explicitly_kept(
                    matched,
                    keep_paths,
                    keep_patterns,
                    root,
                ):
                    raise CleanupError(
                        f"{key} pattern overlaps keep rule: {pattern}"
                    )
                temp = CleanupPlan(output_root=root, project_root=root)
                _add_policy_item(
                    temp,
                    root,
                    matched,
                    action=action,
                    reason=f"policy {key}",
                    backup_root=resolved_backup,
                )
                candidates.extend(temp.items)
    candidates = _dedupe_nested_items(candidates)
    plan.items.extend(candidates)

    duplicate_items, duplicate_kept = _policy_duplicate_jobs(
        root,
        normalized["duplicate_job_roots"],
        keep_paths,
        keep_patterns,
        resolved_backup,
    )
    for item in duplicate_items:
        item_path = Path(item.path)
        overlap = next(
            (
                entry for entry in plan.items
                if _paths_overlap(item_path, Path(entry.path))
            ),
            None,
        )
        if overlap is None:
            plan.items.append(item)
        else:
            existing = overlap
            if existing.action != item.action:
                raise CleanupError(
                    "duplicate-job policy action overlaps explicit "
                    f"policy action: {item.path}"
                )
    plan.kept.extend(duplicate_kept)
    plan.kept = list(dict.fromkeys(plan.kept))
    return plan


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_SHA_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _tree_manifest(path: Path) -> list[dict[str, Any]]:
    if path.is_symlink():
        raise CleanupError(f"symlink cleanup target is not allowed: {path}")
    files = [path] if path.is_file() else sorted(
        child for child in path.rglob("*") if child.is_file()
    )
    records = []
    for file_path in files:
        if file_path.is_symlink():
            raise CleanupError(
                f"symlink cleanup target is not allowed: {file_path}"
            )
        relative = (
            file_path.name
            if path.is_file()
            else file_path.relative_to(path).as_posix()
        )
        records.append(
            {
                "path": relative,
                "bytes": file_path.stat().st_size,
                "sha256": _sha256_file(file_path),
            }
        )
    return records


def _safe_target(root: Path, relative: str) -> Path:
    target = (root / relative).resolve()
    if target == root or root not in target.parents:
        raise CleanupError(f"target escapes root: {target}")
    return target


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _prepare_backup_root(backup_root: Path) -> None:
    if backup_root.exists():
        if not backup_root.is_dir():
            raise CleanupError(
                f"backup_root is not a directory: {backup_root}"
            )
        if any(backup_root.iterdir()):
            raise CleanupError(
                f"backup_root must be absent or empty: {backup_root}"
            )
    else:
        backup_root.mkdir(parents=True)


def execute_cleanup_plan(
    plan: CleanupPlan,
    *,
    backup_root: str | Path | None = None,
    manifest_path: str | Path | None = None,
) -> dict[str, Any]:
    """Execute a plan, verifying every backup before deleting sources."""
    project_root = plan.source_root.resolve()
    resolved_backup = (
        Path(backup_root).expanduser().resolve()
        if backup_root is not None
        else plan.backup_root
    )
    backup_items = [
        item for item in plan.items
        if item.action == "backup_then_delete"
    ]
    if backup_items:
        if resolved_backup is None:
            raise CleanupError(
                "backup_root is required for backup_then_delete items"
            )
        if (
            resolved_backup == project_root
            or project_root in resolved_backup.parents
            or resolved_backup in project_root.parents
        ):
            raise CleanupError(
                "backup_root must be outside the project workspace"
            )

    targets: list[tuple[CleanupItem, Path]] = []
    for item in plan.items:
        target = _safe_target(project_root, item.path)
        if not target.exists():
            continue
        targets.append((item, target))

    if manifest_path is not None:
        manifest_target: Path | None = (
            Path(manifest_path).expanduser().resolve()
        )
    elif backup_items and resolved_backup is not None:
        manifest_target = resolved_backup / "cleanup_manifest.json"
    else:
        manifest_target = None
    if manifest_target is not None:
        for _item, target in targets:
            if (
                target.resolve() == manifest_target
                or target.resolve() in manifest_target.parents
            ):
                raise CleanupError(
                    "manifest path must not be inside a cleanup target"
                )

    backup_records: list[dict[str, Any]] = []
    backup_manifest_error: str | None = None
    backup_root_prepared = False
    try:
        if backup_items:
            assert resolved_backup is not None
            _prepare_backup_root(resolved_backup)
            backup_root_prepared = True
            destinations = [
                _safe_target(resolved_backup, item.path)
                for item, _target in targets
                if item.action == "backup_then_delete"
            ]
            if len(destinations) != len(set(destinations)):
                raise CleanupError("duplicate backup destinations")
            for destination in destinations:
                if destination.exists():
                    raise CleanupError(
                        f"backup destination already exists: {destination}"
                    )

            for item, target in targets:
                if item.action != "backup_then_delete":
                    continue
                destination = _safe_target(resolved_backup, item.path)
                before = _tree_manifest(target)
                if target.is_dir():
                    shutil.copytree(target, destination, copy_function=shutil.copy2)
                else:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, destination)
                after = _tree_manifest(destination)
                if before != after:
                    raise CleanupError(
                        f"backup verification failed for {target}"
                    )
                backup_records.append(
                    {
                        "source": item.path,
                        "destination": _relative(
                            destination,
                            resolved_backup,
                        ),
                        "files": len(after),
                        "bytes": sum(record["bytes"] for record in after),
                        "file_manifest": after,
                    }
                )
        elif resolved_backup is not None:
            _prepare_backup_root(resolved_backup)
            backup_root_prepared = True
    except Exception as exc:
        backup_manifest_error = (
            f"{type(exc).__name__}: {exc}"
        )
        failure_payload = plan.as_dict()
        failure_payload.update(
            {
                "applied": False,
                "generated_at": _utc_now(),
                "backup_root": (
                    str(resolved_backup)
                    if resolved_backup is not None
                    else None
                ),
                "backup_files": backup_records,
                "error": backup_manifest_error,
                "manifest_path": (
                    str(manifest_target)
                    if manifest_target is not None
                    else None
                ),
            }
        )
        if (
            manifest_target is not None
            and resolved_backup is not None
            and backup_root_prepared
        ):
            _atomic_write_json(
                manifest_target,
                failure_payload,
            )
        raise

    payload = plan.as_dict()
    payload.update(
        {
            "applied": True,
            "generated_at": _utc_now(),
            "backup_root": (
                str(resolved_backup)
                if resolved_backup is not None
                else None
            ),
            "backup_files": backup_records,
            "manifest_path": (
                str(manifest_target)
                if manifest_target is not None
                else None
            ),
            "summary": {
                **payload["summary"],
                "deleted": True,
                "backup_verified_paths": len(backup_records),
                "backup_verified_files": sum(
                    record["files"] for record in backup_records
                ),
                "backup_verified_bytes": sum(
                    record["bytes"] for record in backup_records
                ),
            },
        }
    )
    payload["totals"] = dict(payload["summary"])
    if manifest_target is not None:
        _atomic_write_json(
            manifest_target,
            {**payload, "status": "backup_verified_pending_delete"},
        )

    for _item, target in targets:
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()

    payload["status"] = "completed"
    payload["deleted_at"] = _utc_now()
    if manifest_target is not None:
        _atomic_write_json(manifest_target, payload)
    return payload


def apply_cleanup_plan(plan: CleanupPlan) -> dict[str, Any]:
    """Backward-compatible legacy apply entry point (no backup items)."""
    if any(
        item.action == "backup_then_delete"
        for item in plan.items
    ):
        raise CleanupError(
            "backup_then_delete plan requires execute_cleanup_plan"
        )
    return execute_cleanup_plan(plan)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Prune generated history and optionally back up customer "
            "artifacts before deletion. Default is dry-run."
        ),
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=PROJECT_ROOT / "output",
        help="legacy output root (default: <project>/output)",
    )
    parser.add_argument(
        "--project-root",
        type=Path,
        default=PROJECT_ROOT,
        help="workspace root used with --policy (default: project root)",
    )
    parser.add_argument(
        "--policy",
        type=Path,
        help="explicit JSON cleanup policy",
    )
    parser.add_argument(
        "--backup-root",
        type=Path,
        help="absent or empty external directory for verified backups",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="execute the plan (default: dry-run only)",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        help="optional JSON report path",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.policy is not None:
        plan = build_policy_cleanup_plan(
            args.project_root,
            args.policy,
            backup_root=args.backup_root,
        )
    else:
        if args.backup_root is not None:
            raise CleanupError("--backup-root requires --policy")
        plan = build_cleanup_plan(args.root)

    if args.apply:
        payload = execute_cleanup_plan(
            plan,
            backup_root=args.backup_root,
            manifest_path=args.manifest,
        )
    else:
        payload = plan.as_dict()
        payload["applied"] = False
        payload["generated_at"] = _utc_now()
        payload["backup_root"] = (
            str(plan.backup_root)
            if plan.backup_root is not None
            else None
        )
        payload["summary"]["deleted"] = False
        payload["totals"] = dict(payload["summary"])
        if args.manifest is not None:
            _atomic_write_json(
                args.manifest.expanduser().resolve(),
                payload,
            )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
