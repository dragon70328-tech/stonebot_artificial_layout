"""Tests for ArtifactRecord creation and lineage graph validation."""

from __future__ import annotations

import hashlib
from pathlib import Path

from src.artifact_lineage import (
    ArtifactLineageGraph,
    artifact_record_from_file,
    artifact_record_from_ref,
)
from src.artifact_store import ArtifactStore
from src.ontology_contracts import ArtifactRecord


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_lineage_graph_records_full_chain_and_trace(tmp_path):
    source_file = _write(tmp_path / "drawing.dxf", "source-dxf")
    drawing_file = _write(tmp_path / "recognized.json", "recognized")
    confirmed_file = _write(tmp_path / "confirmed.json", "confirmed")
    nested_file = _write(tmp_path / "nested.dxf", "nested")

    source = artifact_record_from_file(
        source_file,
        project_id="p1",
        job_id="j1",
        stage="uploaded",
        artifact_type="source_dxf",
        producer="upload",
    )
    recognized = artifact_record_from_file(
        drawing_file,
        project_id="p1",
        job_id="j1",
        stage="read",
        artifact_type="recognized",
        producer="drawing_profile",
        parent_artifact_ids=[source.artifact_id],
    )
    confirmed = artifact_record_from_file(
        confirmed_file,
        project_id="p1",
        job_id="j1",
        stage="numbering_confirmed",
        artifact_type="confirmed_drawing",
        producer="confirmed_drawing",
        parent_artifact_ids=[recognized.artifact_id],
    )
    nested = artifact_record_from_file(
        nested_file,
        project_id="p1",
        job_id="j1",
        stage="nested_reported",
        artifact_type="nested_dxf",
        producer="nesting.bridge",
        parent_artifact_ids=[confirmed.artifact_id],
    )
    graph = ArtifactLineageGraph([source, recognized, confirmed, nested])

    report = graph.validate()
    assert report == {"ok": True, "record_count": 4, "errors": []}
    assert set(graph.ancestors(nested.artifact_id)) == {
        source.artifact_id,
        recognized.artifact_id,
        confirmed.artifact_id,
    }
    assert set(graph.descendants(source.artifact_id)) == {
        recognized.artifact_id,
        confirmed.artifact_id,
        nested.artifact_id,
    }
    trace = graph.trace(nested.artifact_id)
    assert trace["artifact"]["artifact_type"] == "nested_dxf"
    assert source.artifact_id in trace["ancestors"]


def test_artifact_store_ref_can_be_recorded_with_lineage(tmp_path):
    store = ArtifactStore(tmp_path / "artifacts")
    ref = store.put_text(
        "p1",
        "read",
        "recognized",
        '{"panels": 2}',
        extension="json",
        stage_version="r1",
    )
    record = artifact_record_from_ref(
        ref,
        job_id="j1",
        artifact_type="recognized",
        producer="drawing_profile",
        producer_version="0.1.0",
    )

    assert record.artifact_id == ref.artifact_id
    assert record.content_digest == ref.digest == hashlib.sha256(
        ref.path.read_bytes()
    ).hexdigest()
    assert ArtifactLineageGraph([record]).validate()["ok"] is True


def test_lineage_graph_reports_missing_parent_and_file_drift(tmp_path):
    file_path = _write(tmp_path / "artifact.json", "original")
    record = artifact_record_from_file(
        file_path,
        project_id="p1",
        stage="read",
        parent_artifact_ids=["missing-parent"],
    )
    graph = ArtifactLineageGraph([record])
    report = graph.validate()
    assert report["ok"] is False
    assert any("missing parent" in error for error in report["errors"])

    _write(file_path, "changed")
    report = graph.validate()
    assert report["ok"] is False
    assert any("digest mismatch" in error for error in report["errors"])


def test_lineage_graph_detects_cycle():
    first = ArtifactRecord(
        artifact_id="a1",
        project_id="p1",
        stage="a",
        content_digest="d1",
        parent_artifact_ids=["a2"],
    )
    second = ArtifactRecord(
        artifact_id="a2",
        project_id="p1",
        stage="b",
        content_digest="d2",
        parent_artifact_ids=["a1"],
    )
    graph = ArtifactLineageGraph([first, second])

    report = graph.validate(verify_files=False)
    assert report["ok"] is False
    assert any("lineage cycle" in error for error in report["errors"])
