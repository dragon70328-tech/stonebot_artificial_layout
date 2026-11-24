from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.local_runtime import (
    LocalRuntimeLayout,
    read_data_version,
    write_data_version,
)
from src.runtime_snapshot import (
    RuntimeSnapshotError,
    create_runtime_snapshot,
    restore_runtime_snapshot,
    verify_runtime_snapshot,
)
from src.state_db import StateDatabase


def _populate_runtime(layout: LocalRuntimeLayout) -> None:
    layout.ensure()
    write_data_version(layout, 7)
    database = StateDatabase(layout.data_dir / "state.sqlite3")
    with database.conn:
        database.conn.execute(
            """
            INSERT INTO tenant_projects
            (tenant_id, project_id, path, created_at)
            VALUES ('tenant', 'project', '/jobs/project', 1.0)
            """
        )
    database.close()
    (layout.config_dir / "settings.json").write_text(
        '{"profile": "bridge"}\n',
        encoding="utf-8",
    )
    layout.current_release_path.write_text(
        json.dumps({"active": {"version": "1.2.3"}}),
        encoding="utf-8",
    )
    (layout.data_dir / "input.bin").write_bytes(b"customer-bytes")


def test_snapshot_uses_sqlite_online_backup_and_hashes(tmp_path):
    layout = LocalRuntimeLayout.resolve(tmp_path / "runtime")
    _populate_runtime(layout)

    snapshot = create_runtime_snapshot(
        layout,
        tmp_path / "backups",
        label="pre-update",
    )
    manifest = verify_runtime_snapshot(snapshot.root)

    assert snapshot.data_version == 7
    assert snapshot.active_release == "1.2.3"
    copied_db = StateDatabase(
        snapshot.root / "files" / "data" / "state.sqlite3"
    )
    assert copied_db.conn.execute(
        "SELECT project_id FROM tenant_projects"
    ).fetchone()[0] == "project"
    copied_db.close()
    assert (snapshot.root / "files" / "data" / "input.bin").read_bytes() == (
        b"customer-bytes"
    )
    assert {item["path"] for item in manifest["files"]} >= {
        "data/version.json",
        "data/state.sqlite3",
        "config/settings.json",
        "current.json",
    }


def test_snapshot_detects_tampering(tmp_path):
    layout = LocalRuntimeLayout.resolve(tmp_path / "runtime")
    _populate_runtime(layout)
    snapshot = create_runtime_snapshot(layout, tmp_path / "backups")
    (snapshot.root / "files" / "data" / "input.bin").write_bytes(b"tampered")

    with pytest.raises(RuntimeSnapshotError, match="failed verification"):
        verify_runtime_snapshot(snapshot.root)


def test_restore_requires_new_empty_runtime_root(tmp_path):
    layout = LocalRuntimeLayout.resolve(tmp_path / "runtime")
    _populate_runtime(layout)
    snapshot = create_runtime_snapshot(layout, tmp_path / "backups")
    restored = LocalRuntimeLayout.resolve(tmp_path / "restored")

    result = restore_runtime_snapshot(snapshot.root, restored.root)

    assert result.root == restored.root
    assert read_data_version(restored) == 7
    assert (restored.data_dir / "input.bin").read_bytes() == b"customer-bytes"
    assert restored.current_release_path.is_file()

    with pytest.raises(RuntimeSnapshotError, match="not empty"):
        restore_runtime_snapshot(snapshot.root, restored.root)
