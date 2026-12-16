"""Runtime artifact-lineage recording for workflow jobs.

This module owns the mapping from job context outputs to immutable
``ArtifactRecord`` copies and provenance edges.  ``AgentRuntime`` stays a thin
orchestrator while HTTP, plugin and future worker write points can reuse the
same recorder.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from src.artifact_lineage import (
    ArtifactLineageGraph,
    artifact_record_from_file,
    artifact_record_from_ref,
    write_artifact_lineage_snapshot,
)
from src.artifact_store import ArtifactStore
from src.ontology_contracts import ArtifactRecord


_SAFE_COMPONENT = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_component(value: str, fallback: str) -> str:
    safe = _SAFE_COMPONENT.sub("_", value).strip("._")
    return safe or fallback


def record_runtime_artifact_lineage(
    *,
    session: Any,
    context: Any,
    dxf_path: str | Path,
    project_id: str,
    lineage_store: ArtifactStore,
    snapshot_path: str | Path,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Canonicalize current job outputs and return (validation, sync_errors)."""
    errors: list[dict[str, Any]] = []
    existing_records: list[ArtifactRecord] = []
    for raw in session.artifact_lineage:
        try:
            existing_records.append(ArtifactRecord.model_validate(raw))
        except Exception as exc:  # noqa: BLE001 - surface corrupt history
            errors.append(
                {
                    "artifact": "artifact_lineage",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    by_id = {record.artifact_id: record for record in existing_records}
    latest_by_key: dict[str, str] = {}
    previous_ids_by_key: dict[str, list[str]] = {}
    for record in existing_records:
        logical_key = str(
            (record.metadata or {}).get("logical_key") or ""
        )
        if not logical_key:
            continue
        latest_by_key[logical_key] = record.artifact_id
        ids = previous_ids_by_key.setdefault(logical_key, [])
        if record.artifact_id not in ids:
            ids.append(record.artifact_id)

    ordered_new: list[ArtifactRecord] = []
    project_name = (
        context.project_id
        or project_id
        or Path(dxf_path).stem
        or "adhoc"
    )
    project_slug = _safe_component(project_name, "adhoc")
    input_digest_by_key: dict[str, str] = {}

    def resolve_parents(
        logical_key: str,
        parent_keys: list[str],
        *,
        fallback_keys: list[str] | None = None,
        artifact_id: str = "",
    ) -> list[str]:
        parent_ids: list[str] = []
        keys = list(parent_keys)
        if fallback_keys and not any(
            latest_by_key.get(key) for key in parent_keys
        ):
            keys.extend(fallback_keys)
        for parent_key in keys:
            parent_id = latest_by_key.get(parent_key)
            if (
                parent_id
                and parent_id != artifact_id
                and parent_id not in parent_ids
            ):
                parent_ids.append(parent_id)
        previous = previous_ids_by_key.get(logical_key, [])
        if previous:
            parent_id = previous[-1]
            if parent_id != artifact_id and parent_id not in parent_ids:
                parent_ids.append(parent_id)
        return parent_ids

    def remember_key(logical_key: str, artifact_id: str) -> None:
        latest_by_key[logical_key] = artifact_id
        ids = previous_ids_by_key.setdefault(logical_key, [])
        if artifact_id not in ids:
            ids.append(artifact_id)

    def add_artifact(
        logical_key: str,
        raw_path: Any,
        *,
        stage: str,
        artifact_type: str,
        producer: str,
        stage_version: str = "r1",
        parent_keys: list[str] | None = None,
        fallback_keys: list[str] | None = None,
        canonical: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> ArtifactRecord | None:
        if not raw_path:
            return None
        path = Path(str(raw_path)).expanduser()
        if not path.is_file():
            return None
        try:
            resolved_path = path.resolve()
            safe_version = _safe_component(
                str(stage_version or "r1"),
                "r1",
            )
            metadata_payload = {
                "logical_key": logical_key,
                "original_path": str(resolved_path),
                "certified": bool(context.certified),
                **(metadata or {}),
            }
            if canonical:
                ref = lineage_store.put_bytes(
                    project_slug,
                    stage,
                    _safe_component(logical_key, "artifact"),
                    resolved_path.read_bytes(),
                    extension=resolved_path.suffix.lstrip("."),
                    stage_version=safe_version,
                )
                record = artifact_record_from_ref(
                    ref,
                    job_id=session.session_id,
                    artifact_type=artifact_type,
                    producer=producer,
                    producer_version="0.1.0",
                    input_digest=(
                        input_digest_by_key.get("source_dxf")
                        or context.confirmed_drawing_digest
                    ),
                    metadata=metadata_payload,
                )
            else:
                record = artifact_record_from_file(
                    resolved_path,
                    project_id=project_slug,
                    job_id=session.session_id,
                    stage=stage,
                    stage_version=safe_version,
                    artifact_type=artifact_type,
                    producer=producer,
                    producer_version="0.1.0",
                    input_digest=context.confirmed_drawing_digest,
                    metadata=metadata_payload,
                )
            existing = by_id.get(record.artifact_id)
            if existing is not None:
                remember_key(logical_key, existing.artifact_id)
                return existing

            record.parent_artifact_ids = resolve_parents(
                logical_key,
                list(parent_keys or []),
                fallback_keys=fallback_keys,
                artifact_id=record.artifact_id,
            )
            by_id[record.artifact_id] = record
            ordered_new.append(record)
            remember_key(logical_key, record.artifact_id)
            if logical_key == "source_dxf":
                input_digest_by_key["source_dxf"] = record.content_digest
            return record
        except Exception as exc:  # noqa: BLE001 - sync failure is observable
            errors.append(
                {
                    "artifact": logical_key,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            return None

    add_artifact(
        "source_dxf",
        context.dxf_path or str(dxf_path),
        stage="uploaded",
        artifact_type="source_dxf",
        producer="upload",
        canonical=False,
    )
    add_artifact(
        "numbered_dxf",
        context.numbered_dxf_path,
        stage="audited",
        artifact_type="numbered_dxf",
        producer="core.drawing_audit",
        stage_version="r0",
        parent_keys=["source_dxf"],
    )
    latest_numbered_key = "numbered_dxf"

    corrections = sorted(
        (
            item
            for item in (context.correction_history or [])
            if item.get("revision") is not None
        ),
        key=lambda item: int(item["revision"]),
    )
    for correction in corrections:
        revision = int(correction["revision"])
        numbered_key = f"numbered_dxf_r{revision}"
        add_artifact(
            numbered_key,
            correction.get("artifact_path"),
            stage="audited",
            artifact_type="numbered_dxf_revision",
            producer="core.drawing_corrections",
            stage_version=f"r{revision}",
            parent_keys=[latest_numbered_key],
            fallback_keys=["source_dxf"],
        )
        if latest_by_key.get(numbered_key):
            latest_numbered_key = numbered_key
        add_artifact(
            f"correction_diff_r{revision}",
            correction.get("diff_artifact_path"),
            stage="audited",
            artifact_type="correction_diff",
            producer="core.drawing_corrections",
            stage_version=f"r{revision}",
            parent_keys=[latest_numbered_key],
            fallback_keys=["source_dxf"],
        )
        add_artifact(
            f"recognition_feedback_r{revision}",
            correction.get("feedback_artifact_path"),
            stage="audited",
            artifact_type="recognition_feedback",
            producer="recognition.feedback",
            stage_version=f"r{revision}",
            parent_keys=[latest_numbered_key],
            fallback_keys=["source_dxf"],
        )

    confirmed = context.confirmed_drawing
    confirmed_key = ""
    if confirmed is not None:
        confirmed_key = "confirmed_drawing"
        add_artifact(
            confirmed_key,
            confirmed.artifact_path,
            stage="numbering_confirmed",
            artifact_type="confirmed_drawing",
            producer="numbering.confirm",
            stage_version=str(confirmed.revision_id or "r1"),
            parent_keys=[latest_numbered_key],
            fallback_keys=["source_dxf"],
            metadata={
                "confirmed_id": confirmed.confirmed_id,
                "confirmed_digest": confirmed.confirmed_digest,
                "revision_id": confirmed.revision_id,
            },
        )
    add_artifact(
        "recognition_confirmation",
        context.recognition_confirmation_artifact_path,
        stage="numbering_confirmed",
        artifact_type="recognition_confirmation",
        producer="recognition.confirmation",
        parent_keys=[latest_numbered_key, "source_dxf"],
        fallback_keys=["source_dxf"],
    )

    revision_by_id = {
        str(revision.revision_id): revision
        for revision in (context.nesting_revisions or [])
    }
    ordered_revisions = [
        str(revision.revision_id)
        for revision in (context.nesting_revisions or [])
    ]
    ordered_revisions.extend(
        revision_id
        for revision_id in (context.nesting_revision_paths or {})
        if revision_id not in revision_by_id
    )
    revision_parent_keys = (
        [confirmed_key]
        if confirmed_key
        else [latest_numbered_key, "source_dxf"]
    )
    active_revision_key = ""
    for revision_id in ordered_revisions:
        raw_path = (context.nesting_revision_paths or {}).get(revision_id)
        if not raw_path:
            continue
        revision = revision_by_id.get(revision_id)
        postprocessed = bool(
            revision is not None
            and (revision.layout.get("postprocess") or {}).get(
                "postprocessed"
            )
        )
        key = f"nesting_revision:{revision_id}"
        add_artifact(
            key,
            raw_path,
            stage=(
                "postprocess_confirmed"
                if postprocessed
                else "nested_reported"
            ),
            artifact_type="nesting_revision",
            producer=(
                f"nesting.{revision.algorithm}"
                if revision is not None
                else "core.nesting"
            ),
            stage_version=revision_id,
            parent_keys=revision_parent_keys,
            fallback_keys=["source_dxf"],
            metadata={
                "revision_id": revision_id,
                "postprocessed": postprocessed,
                "active": revision_id == context.active_revision_id,
            },
        )
        if latest_by_key.get(key):
            if revision_id == context.active_revision_id:
                active_revision_key = key
            if not confirmed_key:
                revision_parent_keys = [key]

    final_parent_keys = (
        [active_revision_key]
        if active_revision_key
        else revision_parent_keys
    )
    add_artifact(
        "nested_dxf",
        context.nested_dxf_path,
        stage="completed",
        artifact_type="nested_dxf",
        producer="core.nesting",
        stage_version=str(context.active_revision_id or "active"),
        parent_keys=final_parent_keys,
        fallback_keys=["source_dxf"],
        metadata={
            "active_revision_id": context.active_revision_id,
            "postprocess_revision_id": context.postprocess_revision_id,
        },
    )
    report_parent_keys = (
        ["nested_dxf"]
        if latest_by_key.get("nested_dxf")
        else final_parent_keys
    )
    for logical_key, raw_path, artifact_type, producer in (
        (
            "report",
            context.report_path,
            "nesting_report",
            "core.nesting_report",
        ),
        (
            "check",
            context.check_path,
            "quality_check",
            "core.quality_check",
        ),
    ):
        add_artifact(
            logical_key,
            raw_path,
            stage="completed",
            artifact_type=artifact_type,
            producer=producer,
            stage_version=str(context.active_revision_id or "active"),
            parent_keys=report_parent_keys,
            fallback_keys=["source_dxf"],
        )

    final_records = existing_records + ordered_new
    session.artifact_lineage = [
        record.model_dump(mode="json") for record in final_records
    ]
    pointers = {
        key: latest_by_key[key]
        for key in (
            "source_dxf",
            "numbered_dxf",
            latest_numbered_key,
            confirmed_key,
            active_revision_key,
            "nested_dxf",
            "report",
            "check",
        )
        if key and key in latest_by_key
    }
    pointers.update(
        {
            "active_revision_id": context.active_revision_id,
            "postprocess_revision_id": context.postprocess_revision_id,
        }
    )
    try:
        graph = ArtifactLineageGraph(final_records)
        validation = write_artifact_lineage_snapshot(
            snapshot_path,
            graph,
            job_id=session.session_id,
            pointers=pointers,
        )
    except Exception as exc:  # noqa: BLE001 - observable snapshot failure
        message = f"{type(exc).__name__}: {exc}"
        errors.append(
            {
                "artifact": "artifact_lineage",
                "error": message,
            }
        )
        validation = {
            "ok": False,
            "record_count": len(final_records),
            "errors": [message],
        }
    return validation, errors
