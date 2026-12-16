"""Artifact lineage records and graph validation for ontology milestone A3."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from src.artifact_store import ArtifactRef
from src.ontology_contracts import ArtifactRecord

LINEAGE_SNAPSHOT_SCHEMA_VERSION = "0.1.0"


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def artifact_record_from_file(
    artifact_path: str | Path,
    *,
    project_id: str,
    stage: str,
    artifact_type: str = "",
    job_id: str | None = None,
    stage_version: str = "",
    producer: str | None = None,
    producer_version: str | None = None,
    input_digest: str | None = None,
    parent_artifact_ids: Iterable[str] = (),
    media_type: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> ArtifactRecord:
    """Create an ``ArtifactRecord`` from an existing local file."""
    path = Path(artifact_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    content_digest = _file_sha256(path)
    artifact_id = (
        f"{stage}:{content_digest[:24]}"
        if stage
        else f"artifact:{content_digest[:24]}"
    )
    return ArtifactRecord(
        artifact_id=artifact_id,
        project_id=project_id,
        job_id=job_id,
        stage=stage,
        stage_version=stage_version,
        artifact_type=artifact_type,
        content_digest=content_digest,
        path=str(path),
        media_type=media_type,
        producer=producer,
        producer_version=producer_version,
        input_digest=input_digest,
        parent_artifact_ids=list(parent_artifact_ids),
        metadata=dict(metadata or {}),
    )


def artifact_record_from_ref(
    ref: ArtifactRef,
    *,
    job_id: str | None = None,
    artifact_type: str = "",
    producer: str | None = None,
    producer_version: str | None = None,
    input_digest: str | None = None,
    parent_artifact_ids: Iterable[str] = (),
    media_type: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> ArtifactRecord:
    """Convert an ``ArtifactStore`` reference into an ontology record."""
    return ArtifactRecord(
        artifact_id=ref.artifact_id,
        project_id=ref.project_id,
        job_id=job_id,
        stage=ref.stage,
        stage_version=ref.stage_version,
        artifact_type=artifact_type or ref.extension,
        content_digest=ref.digest,
        path=str(ref.path),
        media_type=media_type,
        producer=producer,
        producer_version=producer_version,
        input_digest=input_digest,
        parent_artifact_ids=list(parent_artifact_ids),
        metadata=dict(metadata or {}),
    )


class ArtifactLineageGraph:
    """In-memory artifact lineage graph with integrity and cycle checks."""

    def __init__(self, records: Iterable[ArtifactRecord] = ()) -> None:
        self._records: dict[str, ArtifactRecord] = {}
        for record in records:
            self.add(record)

    def add(self, record: ArtifactRecord) -> ArtifactRecord:
        if record.artifact_id in self._records:
            raise ValueError(f"duplicate artifact id: {record.artifact_id}")
        self._records[record.artifact_id] = record
        return record

    def get(self, artifact_id: str) -> ArtifactRecord:
        try:
            return self._records[artifact_id]
        except KeyError as exc:
            raise KeyError(f"unknown artifact: {artifact_id}") from exc

    def records(self) -> list[ArtifactRecord]:
        return list(self._records.values())

    def parents(self, artifact_id: str) -> list[ArtifactRecord]:
        record = self.get(artifact_id)
        return [
            self.get(parent_id)
            for parent_id in record.parent_artifact_ids
            if parent_id in self._records
        ]

    def children(self, artifact_id: str) -> list[ArtifactRecord]:
        self.get(artifact_id)
        return [
            record
            for record in self._records.values()
            if artifact_id in record.parent_artifact_ids
        ]

    def ancestors(self, artifact_id: str) -> list[str]:
        self.get(artifact_id)
        visited: list[str] = []
        stack = list(self.get(artifact_id).parent_artifact_ids)
        seen: set[str] = set()
        while stack:
            parent_id = stack.pop()
            if parent_id in seen:
                continue
            seen.add(parent_id)
            visited.append(parent_id)
            parent = self._records.get(parent_id)
            if parent is not None:
                stack.extend(parent.parent_artifact_ids)
        return visited

    def descendants(self, artifact_id: str) -> list[str]:
        self.get(artifact_id)
        visited: list[str] = []
        stack = [
            child.artifact_id for child in self.children(artifact_id)
        ]
        seen: set[str] = set()
        while stack:
            child_id = stack.pop()
            if child_id in seen:
                continue
            seen.add(child_id)
            visited.append(child_id)
            stack.extend(
                child.artifact_id
                for child in self.children(child_id)
            )
        return visited

    def validate(self, *, verify_files: bool = True) -> dict[str, Any]:
        errors: list[str] = []
        for record in self._records.values():
            for parent_id in record.parent_artifact_ids:
                if parent_id not in self._records:
                    errors.append(
                        f"{record.artifact_id}: missing parent {parent_id}"
                    )
            if record.content_digest == "":
                errors.append(
                    f"{record.artifact_id}: empty content_digest"
                )
            if verify_files and record.path:
                path_text = str(record.path)
                if "://" in path_text:
                    continue
                path = Path(path_text)
                if not path.is_file():
                    errors.append(
                        f"{record.artifact_id}: file missing: {path}"
                    )
                    continue
                actual = _file_sha256(path)
                if record.content_digest and actual != record.content_digest:
                    errors.append(
                        f"{record.artifact_id}: digest mismatch "
                        f"({record.content_digest} != {actual})"
                    )

        state: dict[str, int] = {}

        def visit(artifact_id: str, trail: list[str]) -> None:
            if state.get(artifact_id) == 1:
                cycle_start = trail.index(artifact_id)
                cycle = " -> ".join(trail[cycle_start:] + [artifact_id])
                errors.append(f"lineage cycle: {cycle}")
                return
            if state.get(artifact_id) == 2:
                return
            state[artifact_id] = 1
            record = self._records[artifact_id]
            for parent_id in record.parent_artifact_ids:
                if parent_id in self._records:
                    visit(parent_id, trail + [artifact_id])
            state[artifact_id] = 2

        for artifact_id in sorted(self._records):
            if state.get(artifact_id, 0) == 0:
                visit(artifact_id, [])

        return {
            "ok": not errors,
            "record_count": len(self._records),
            "errors": errors,
        }

    def trace(self, artifact_id: str) -> dict[str, Any]:
        record = self.get(artifact_id)
        return {
            "artifact": record.model_dump(mode="json"),
            "ancestors": sorted(self.ancestors(artifact_id)),
            "descendants": sorted(self.descendants(artifact_id)),
        }


def write_artifact_lineage_snapshot(
    snapshot_path: str | Path,
    graph: ArtifactLineageGraph,
    *,
    job_id: str | None = None,
    pointers: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and atomically persist a portable lineage snapshot.

    File verification is deliberately part of writing the snapshot: a
    snapshot that already disagrees with the bytes on disk must be visible as
    invalid rather than becoming trusted history on the next restart.
    """
    validation = graph.validate(verify_files=True)
    payload = {
        "schema_version": LINEAGE_SNAPSHOT_SCHEMA_VERSION,
        "job_id": job_id,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "pointers": dict(pointers or {}),
        "validation": validation,
        "records": [
            record.model_dump(mode="json")
            for record in sorted(
                graph.records(),
                key=lambda item: item.artifact_id,
            )
        ],
    }
    destination = Path(snapshot_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return validation
