"""Capability gap persistence and portable reproduction-bundle tests."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from src.capability_gap_store import (
    CapabilityGapError,
    CapabilityGapStore,
    capability_gap_id,
    inspect_capability_gap_bundle,
)
from src.ontology_contracts import (
    CapabilityGap,
    EvidenceRecord,
    FailureCode,
)


def _gap(source: Path) -> tuple[CapabilityGap, list[dict]]:
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    evidence = EvidenceRecord(
        evidence_id="ev-1",
        kind="profile_ambiguity",
        description="alpha and beta are too close",
        metadata={
            "candidates": [
                {"profile": "alpha", "score": 120.0},
                {"profile": "beta", "score": 115.0},
            ]
        },
    )
    candidates = [
        {
            "name": "alpha",
            "version": "1.0.0",
            "score": 120.0,
            "profile": {"name": "alpha", "version": "1.0.0"},
        },
        {
            "name": "beta",
            "version": "1.0.0",
            "score": 115.0,
            "profile": {"name": "beta", "version": "1.0.0"},
        },
    ]
    gap_id = capability_gap_id(
        FailureCode.AMBIGUOUS_PROFILE,
        digest,
        [evidence],
        candidate_profiles=candidates,
    )
    gap = CapabilityGap(
        gap_id=gap_id,
        drawing_id=f"drawing-{digest[:16]}",
        failure_code=FailureCode.AMBIGUOUS_PROFILE,
        message="ambiguous_profile",
        capability_kind="profile",
        evidence=[evidence],
        input_digest=digest,
        next_actions=["inspect_candidate_profiles"],
    )
    return gap, candidates


def test_record_gap_is_idempotent_and_exports_verified_bundle(tmp_path):
    source = tmp_path / "sample.dxf"
    source.write_bytes(b"DXF-sample-bytes")
    gap, candidates = _gap(source)
    store = CapabilityGapStore(tmp_path / "gaps")

    first = store.record_gap(
        gap,
        source_path=source,
        candidate_profiles=candidates,
        environment={"plugin_version": "test"},
        reproduction_steps=["reproduce locally"],
    )
    second = store.record_gap(
        gap.model_copy(update={"message": "ignored refresh"}),
        source_path=source,
        candidate_profiles=candidates,
        environment={"plugin_version": "test"},
    )

    assert first["gap_path"].is_file()
    assert first["reproduction_path"].is_file()
    assert second["gap"].created_at == gap.created_at
    assert second["gap"].message == "ambiguous_profile"
    assert store.list_gaps()[0]["gap_id"] == gap.gap_id

    destination = tmp_path / "exports" / "repro.zip"
    exported = store.export_bundle(gap.gap_id, destination)

    inspected = inspect_capability_gap_bundle(destination)
    assert inspected["ok"] is True
    assert inspected["gap_id"] == gap.gap_id
    assert exported["file_count"] == 3
    with zipfile.ZipFile(destination) as archive:
        assert set(archive.namelist()) == {
            "manifest.json",
            "gap.json",
            "reproduction.json",
            "input/sample.dxf",
        }
        reproduction = json.loads(
            archive.read("reproduction.json").decode("utf-8")
        )
    assert reproduction["source"]["path"] == "input/sample.dxf"
    assert reproduction["candidate_profiles"][0]["name"] == "alpha"
    assert str(source) not in json.dumps(reproduction, ensure_ascii=False)


def test_bundle_export_refuses_existing_path_and_source_drift(tmp_path):
    source = tmp_path / "sample.dxf"
    source.write_bytes(b"original")
    gap, candidates = _gap(source)
    store = CapabilityGapStore(tmp_path / "gaps")
    store.record_gap(gap, source_path=source, candidate_profiles=candidates)
    destination = tmp_path / "repro.zip"
    destination.write_bytes(b"occupied")

    with pytest.raises(FileExistsError):
        store.export_bundle(gap.gap_id, destination)

    source.write_bytes(b"changed")
    with pytest.raises(CapabilityGapError, match="digest no longer matches"):
        store.export_bundle(gap.gap_id, destination, overwrite=True)


def test_bundle_inspection_detects_payload_tampering(tmp_path):
    source = tmp_path / "sample.dxf"
    source.write_bytes(b"source")
    gap, candidates = _gap(source)
    store = CapabilityGapStore(tmp_path / "gaps")
    store.record_gap(gap, source_path=source, candidate_profiles=candidates)
    original = tmp_path / "repro.zip"
    store.export_bundle(gap.gap_id, original)
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(original) as source_zip, zipfile.ZipFile(
        tampered,
        "w",
    ) as target_zip:
        for info in source_zip.infolist():
            data = source_zip.read(info.filename)
            if info.filename.endswith("sample.dxf"):
                data = b"tamper"
            target_zip.writestr(info, data)

    with pytest.raises(CapabilityGapError, match="hash mismatch"):
        inspect_capability_gap_bundle(tampered)
