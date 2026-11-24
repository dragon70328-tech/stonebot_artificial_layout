from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from scripts.fetch_fixtures import _safe_destination, sync_fixtures


def _manifest(path: Path, payload: bytes, *, expected_sha: str | None = None) -> Path:
    path.write_text(
        json.dumps(
            {
                "storage": {
                    "prefix": "fixtures/v1",
                    "object_key_template": "{prefix}/sha256/{sha256}.dxf",
                },
                "files": [
                    {
                        "file": "sample.dxf",
                        "sha256": expected_sha
                        or hashlib.sha256(payload).hexdigest(),
                        "bytes": len(payload),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_fetch_copies_and_verifies_private_fixture(tmp_path: Path) -> None:
    payload = b"DXF fixture bytes"
    manifest = _manifest(tmp_path / "manifest.json", payload)
    source = tmp_path / "private"
    source.mkdir()
    (source / "sample.dxf").write_bytes(payload)
    destination = tmp_path / "fixtures"

    results = sync_fixtures(
        manifest_path=manifest,
        destination=destination,
        source_dir=source,
        strict=True,
    )

    assert results[0].status == "downloaded"
    assert (destination / "sample.dxf").read_bytes() == payload


def test_bad_hash_does_not_replace_existing_fixture(tmp_path: Path) -> None:
    payload = b"trusted local fixture"
    manifest = _manifest(
        tmp_path / "manifest.json",
        payload,
        expected_sha="0" * 64,
    )
    source = tmp_path / "private"
    source.mkdir()
    (source / "sample.dxf").write_bytes(b"different bytes")
    destination = tmp_path / "fixtures"
    destination.mkdir()
    target = destination / "sample.dxf"
    target.write_bytes(payload)

    results = sync_fixtures(
        manifest_path=manifest,
        destination=destination,
        source_dir=source,
        force=True,
        strict=True,
    )

    assert results[0].status == "failed"
    assert target.read_bytes() == payload
    assert not list(destination.glob(".*.part"))


def test_missing_fixture_is_explicit_in_verify_only_mode(tmp_path: Path) -> None:
    payload = b"fixture"
    manifest = _manifest(tmp_path / "manifest.json", payload)

    results = sync_fixtures(
        manifest_path=manifest,
        destination=tmp_path / "fixtures",
        verify_only=True,
        strict=True,
    )

    assert results[0].status == "missing"


def test_fixture_filename_cannot_escape_destination(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="leaf name"):
        _safe_destination(tmp_path, "../customer.dxf")
