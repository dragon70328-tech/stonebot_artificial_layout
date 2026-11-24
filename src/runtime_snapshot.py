"""Consistent, hash-verified snapshots of local Runtime data."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from src.local_runtime import LocalRuntimeLayout, read_data_version


SNAPSHOT_SCHEMA_VERSION = 1
SQLITE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}


class RuntimeSnapshotError(RuntimeError):
    """Raised when a Runtime snapshot cannot be created or restored."""


@dataclass(frozen=True)
class RuntimeSnapshot:
    root: Path
    manifest_path: Path
    files: int
    bytes: int
    data_version: int
    active_release: str | None


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            size += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size


def _atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _active_release(layout: LocalRuntimeLayout) -> str | None:
    path = layout.current_release_path
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return str((payload.get("active") or {}).get("version") or "") or None
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def _snapshot_sources(layout: LocalRuntimeLayout) -> list[tuple[str, Path]]:
    sources: list[tuple[str, Path]] = []
    for prefix, root in (
        ("data", layout.data_dir),
        ("config", layout.config_dir),
    ):
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_symlink():
                raise RuntimeSnapshotError(
                    f"snapshot source contains a symlink: {path}"
                )
            if path.name.lower().endswith(("-wal", "-shm", "-journal")):
                continue
            if path.is_file():
                sources.append(
                    (f"{prefix}/{path.relative_to(root).as_posix()}", path)
                )
    current = layout.current_release_path
    if current.is_file():
        sources.append(("current.json", current))
    return sources


def _copy_sqlite(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_connection = sqlite3.connect(
        f"{source.as_uri()}?mode=ro",
        uri=True,
    )
    destination_connection = sqlite3.connect(str(destination))
    try:
        source_connection.backup(destination_connection)
        destination_connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        destination_connection.commit()
    finally:
        destination_connection.close()
        source_connection.close()


def create_runtime_snapshot(
    layout: LocalRuntimeLayout,
    destination_root: str | Path,
    *,
    label: str | None = None,
) -> RuntimeSnapshot:
    """Create a directory snapshot with per-file hashes and data version."""
    layout = layout.ensure()
    destination_root = Path(destination_root).expanduser().resolve()
    for protected in (layout.data_dir.resolve(), layout.config_dir.resolve()):
        if destination_root == protected or protected in destination_root.parents:
            raise RuntimeSnapshotError(
                "snapshot destination must not be inside data or config"
            )
    destination_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    safe_label = "".join(
        char if char.isalnum() or char in {"-", "_"} else "_"
        for char in (label or "manual")
    )[:48]
    final_root = destination_root / f"{stamp}_{safe_label}"
    staging = destination_root / f".{final_root.name}.staging"
    if final_root.exists() or staging.exists():
        raise RuntimeSnapshotError("snapshot destination already exists")
    staging.mkdir()
    manifest_files: list[dict] = []
    total_bytes = 0
    data_version = read_data_version(layout)
    try:
        for relative, source in _snapshot_sources(layout):
            target = staging / "files" / Path(relative)
            if source.suffix.lower() in SQLITE_SUFFIXES:
                _copy_sqlite(source, target)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            digest, size = _sha256_file(target)
            total_bytes += size
            manifest_files.append(
                {
                    "path": relative,
                    "sha256": digest,
                    "bytes": size,
                    "kind": (
                        "sqlite-online-backup"
                        if source.suffix.lower() in SQLITE_SUFFIXES
                        else "file"
                    ),
                }
            )
        manifest = {
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "data_version": data_version,
            "active_release": _active_release(layout),
            "source_root": str(layout.root),
            "files": manifest_files,
        }
        _atomic_json(staging / "manifest.json", manifest)
        os.replace(staging, final_root)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return RuntimeSnapshot(
        root=final_root,
        manifest_path=final_root / "manifest.json",
        files=len(manifest_files),
        bytes=total_bytes,
        data_version=data_version,
        active_release=manifest["active_release"],
    )


def verify_runtime_snapshot(snapshot_root: str | Path) -> dict:
    root = Path(snapshot_root).expanduser().resolve()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise RuntimeSnapshotError("snapshot manifest is missing")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeSnapshotError(f"invalid snapshot manifest: {exc}") from exc
    if int(manifest.get("schema_version", 0)) != SNAPSHOT_SCHEMA_VERSION:
        raise RuntimeSnapshotError("unsupported snapshot schema version")
    for entry in manifest.get("files") or []:
        relative = str(entry.get("path") or "")
        if not relative or relative.startswith("/") or ".." in Path(relative).parts:
            raise RuntimeSnapshotError(f"unsafe snapshot path: {relative!r}")
        path = root / "files" / Path(relative)
        if not path.is_file():
            raise RuntimeSnapshotError(f"snapshot file is missing: {relative}")
        digest, size = _sha256_file(path)
        if size != int(entry.get("bytes", -1)) or digest != entry.get("sha256"):
            raise RuntimeSnapshotError(
                f"snapshot file failed verification: {relative}"
            )
    return manifest


def restore_runtime_snapshot(
    snapshot_root: str | Path,
    target_root: str | Path,
) -> LocalRuntimeLayout:
    """Restore into a new empty Runtime root without overwriting live data."""
    root = Path(snapshot_root).expanduser().resolve()
    manifest = verify_runtime_snapshot(root)
    layout = LocalRuntimeLayout.resolve(target_root)
    if layout.data_dir.exists() and any(layout.data_dir.iterdir()):
        raise RuntimeSnapshotError("target data directory is not empty")
    if layout.config_dir.exists() and any(layout.config_dir.iterdir()):
        raise RuntimeSnapshotError("target config directory is not empty")
    if layout.current_release_path.exists():
        raise RuntimeSnapshotError("target current.json already exists")
    layout.ensure()
    for entry in manifest.get("files") or []:
        relative = Path(str(entry["path"]))
        source = root / "files" / relative
        target = (
            layout.root / relative
            if relative.parts[0] == "current.json"
            else (
                layout.data_dir / Path(*relative.parts[1:])
                if relative.parts[0] == "data"
                else layout.config_dir / Path(*relative.parts[1:])
            )
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    return layout
