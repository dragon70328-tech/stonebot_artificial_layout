"""Persist and export structured capability gaps for offline development.

The store is deliberately data-only.  It never creates a production job or
executes code from a bundle; it packages the failed input, the structured
gap/evidence and the candidate configuration needed to reproduce the block in
an isolated development environment.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from src.ontology_contracts import (
    CapabilityGap,
    EvidenceRecord,
    FailureCode,
)


GAP_DIRECTORY_VERSION = "0.1.0"
GAP_BUNDLE_SCHEMA_VERSION = "0.1.0"
GAP_MANIFEST_NAME = "manifest.json"
GAP_FILE_NAME = "gap.json"
REPRODUCTION_FILE_NAME = "reproduction.json"
_SAFE_ID = re.compile(r"[^A-Za-z0-9._-]+")


class CapabilityGapError(ValueError):
    """Raised when a gap record or reproduction bundle is invalid."""


def _safe_id(value: str, *, fallback: str = "") -> str:
    safe = _SAFE_ID.sub("_", str(value)).strip("._")
    result = safe or fallback
    if not result or result in {".", ".."}:
        raise CapabilityGapError(f"invalid capability gap id: {value!r}")
    return result


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_bytes(payload: Any) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        )
        + "\n"
    ).encode("utf-8")


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def capability_gap_id(
    failure_code: FailureCode | str,
    input_digest: str,
    evidence: Iterable[EvidenceRecord],
    *,
    candidate_profiles: Iterable[dict[str, Any]] = (),
) -> str:
    """Return a deterministic id for one reproducible capability gap."""
    code = (
        failure_code.value
        if isinstance(failure_code, FailureCode)
        else str(failure_code)
    )
    evidence_payload = [
        item.model_dump(
            mode="json",
            exclude={"evidence_id", "created_at"},
        )
        for item in evidence
    ]
    candidate_identity = [
        {
            "name": item.get("name"),
            "version": item.get("version"),
        }
        for item in candidate_profiles
    ]
    canonical = json.dumps(
        {
            "failure_code": code,
            "input_digest": input_digest,
            "evidence": evidence_payload,
            "candidate_profiles": candidate_identity,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]
    return f"gap-{digest}"


def build_development_environment() -> dict[str, Any]:
    """Capture the minimum environment fingerprint for reproducibility notes."""
    return {
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "machine": platform.machine(),
    }


class CapabilityGapStore:
    """Tenant-scoped directory store for ``CapabilityGap`` records."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()

    def gap_dir(self, gap_id: str) -> Path:
        return self.root / _safe_id(gap_id, fallback="gap")

    def gap_path(self, gap_id: str) -> Path:
        return self.gap_dir(gap_id) / GAP_FILE_NAME

    def reproduction_path(self, gap_id: str) -> Path:
        return self.gap_dir(gap_id) / REPRODUCTION_FILE_NAME

    def record_gap(
        self,
        gap: CapabilityGap,
        *,
        source_path: str | Path,
        candidate_profiles: Iterable[dict[str, Any]] = (),
        environment: dict[str, Any] | None = None,
        reproduction_steps: Iterable[str] = (),
    ) -> dict[str, Any]:
        """Atomically persist a gap and its reproduction context.

        Re-recording the same deterministic gap id keeps the original
        ``CapabilityGap`` creation time while refreshing the rejected input's
        current local path in the reproduction sidecar.
        """
        source = Path(source_path).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(source)
        source_digest = file_sha256(source)
        if gap.input_digest and gap.input_digest != source_digest:
            raise CapabilityGapError(
                "source digest changed before capability gap was persisted"
            )

        directory = self.gap_dir(gap.gap_id)
        directory.mkdir(parents=True, exist_ok=True)
        gap_file = directory / GAP_FILE_NAME
        stored_gap = gap
        if gap_file.is_file():
            try:
                stored_gap = CapabilityGap.from_json(
                    gap_file.read_text(encoding="utf-8")
                )
            except Exception as exc:  # noqa: BLE001 - corrupt store boundary
                raise CapabilityGapError(
                    f"existing capability gap is invalid: {gap_file}"
                ) from exc
        else:
            self._atomic_write(gap_file, _json_bytes(stored_gap.model_dump(mode="json")))

        reproduction_payload = {
            "schema_version": GAP_DIRECTORY_VERSION,
            "gap_id": stored_gap.gap_id,
            "created_at": stored_gap.created_at.isoformat(),
            "source": {
                "path": str(source),
                "filename": source.name,
                "sha256": source_digest,
                "bytes": source.stat().st_size,
            },
            "candidate_profiles": list(candidate_profiles),
            "environment": (
                dict(environment)
                if environment is not None
                else build_development_environment()
            ),
            "reproduction_steps": list(reproduction_steps),
        }
        repro_file = directory / REPRODUCTION_FILE_NAME
        self._atomic_write(repro_file, _json_bytes(reproduction_payload))
        return {
            "gap": stored_gap,
            "gap_path": gap_file,
            "reproduction_path": repro_file,
            "source_path": source,
            "source_sha256": source_digest,
        }

    def load_gap(
        self,
        gap_id: str,
    ) -> tuple[CapabilityGap, dict[str, Any], Path, Path]:
        directory = self.gap_dir(gap_id)
        gap_file = directory / GAP_FILE_NAME
        repro_file = directory / REPRODUCTION_FILE_NAME
        if not gap_file.is_file() or not repro_file.is_file():
            raise FileNotFoundError(f"capability gap not found: {gap_id}")
        try:
            gap = CapabilityGap.from_json(
                gap_file.read_text(encoding="utf-8")
            )
            reproduction = json.loads(
                repro_file.read_text(encoding="utf-8")
            )
        except Exception as exc:  # noqa: BLE001 - corrupt store boundary
            raise CapabilityGapError(
                f"capability gap is invalid: {gap_id}"
            ) from exc
        if gap.gap_id != gap_id:
            raise CapabilityGapError(
                f"capability gap id mismatch: {gap_id}"
            )
        return gap, reproduction, gap_file, repro_file

    def list_gaps(self, *, limit: int = 100) -> list[dict[str, Any]]:
        if not self.root.is_dir():
            return []
        items: list[dict[str, Any]] = []
        for gap_file in sorted(
            self.root.glob(f"*/{GAP_FILE_NAME}"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        ):
            try:
                gap = CapabilityGap.from_json(
                    gap_file.read_text(encoding="utf-8")
                )
            except Exception:  # noqa: BLE001 - skip corrupt records in listing
                continue
            items.append(gap.model_dump(mode="json"))
            if len(items) >= limit:
                break
        return items

    def export_bundle(
        self,
        gap_id: str,
        destination: str | Path,
        *,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Export a checksummed, code-free reproduction bundle."""
        gap, reproduction, gap_file, repro_file = self.load_gap(gap_id)
        output = Path(destination).expanduser()
        if output.exists() and not overwrite:
            raise FileExistsError(output)
        source_info = reproduction.get("source") or {}
        source = Path(str(source_info.get("path") or "")).expanduser()
        if not source.is_file():
            raise FileNotFoundError(f"source drawing is missing: {source}")
        if output.resolve() == source.resolve():
            raise CapabilityGapError(
                "reproduction bundle destination must not overwrite source"
            )
        actual_digest = file_sha256(source)
        expected_digest = str(
            gap.input_digest or source_info.get("sha256") or ""
        )
        if actual_digest != expected_digest:
            raise CapabilityGapError(
                "source drawing digest no longer matches capability gap"
            )

        safe_source_name = _safe_id(
            source.name,
            fallback="source.dxf",
        )
        source_archive_path = f"input/{safe_source_name}"
        bundle_reproduction = {
            **reproduction,
            "source": {
                **source_info,
                "path": source_archive_path,
            },
        }
        entries = [
            (
                GAP_FILE_NAME,
                "capability_gap",
                gap_file.read_bytes(),
            ),
            (
                REPRODUCTION_FILE_NAME,
                "reproduction_context",
                _json_bytes(bundle_reproduction),
            ),
            (
                source_archive_path,
                "source_dxf",
                source.read_bytes(),
            ),
        ]
        manifest_entries = [
            {
                "path": name,
                "role": role,
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
            }
            for name, role, data in entries
        ]
        manifest = {
            "schema_version": GAP_BUNDLE_SCHEMA_VERSION,
            "bundle_id": f"gb-{uuid.uuid4().hex}",
            "gap_id": gap.gap_id,
            "failure_code": gap.failure_code,
            "created_at": _utc_now(),
            "entries": manifest_entries,
            "total_bytes": sum(len(data) for _n, _r, data in entries),
        }
        manifest["bundle_digest"] = hashlib.sha256(
            _json_bytes(manifest)
        ).hexdigest()

        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(
            f".{output.name}.{uuid.uuid4().hex}.tmp"
        )
        try:
            with zipfile.ZipFile(
                temporary,
                "w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=9,
            ) as archive:
                archive.writestr(GAP_MANIFEST_NAME, _json_bytes(manifest))
                for name, _role, data in entries:
                    archive.writestr(name, data)
            os.replace(temporary, output)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        return {
            "bundle_path": str(output),
            "bundle_id": manifest["bundle_id"],
            "bundle_digest": manifest["bundle_digest"],
            "bundle_sha256": file_sha256(output),
            "gap_id": gap.gap_id,
            "source_sha256": actual_digest,
            "file_count": len(entries),
            "total_bytes": manifest["total_bytes"],
            "entries": manifest_entries,
        }

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(
            f".{path.name}.{uuid.uuid4().hex}.tmp"
        )
        try:
            temporary.write_bytes(data)
            os.replace(temporary, path)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise


def inspect_capability_gap_bundle(path: str | Path) -> dict[str, Any]:
    """Verify a gap bundle without extracting or executing its payload."""
    bundle = Path(path)
    try:
        archive = zipfile.ZipFile(bundle, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise CapabilityGapError(f"invalid capability gap bundle: {bundle}") from exc
    with archive:
        names = [info.filename for info in archive.infolist() if not info.is_dir()]
        if len(names) != len(set(names)):
            raise CapabilityGapError("capability gap bundle has duplicate paths")
        if GAP_MANIFEST_NAME not in names:
            raise CapabilityGapError("capability gap manifest is missing")
        try:
            manifest = json.loads(
                archive.read(GAP_MANIFEST_NAME).decode("utf-8")
            )
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CapabilityGapError("capability gap manifest is invalid") from exc
        expected_digest = str(manifest.get("bundle_digest") or "")
        unsigned = dict(manifest)
        unsigned.pop("bundle_digest", None)
        actual_digest = hashlib.sha256(_json_bytes(unsigned)).hexdigest()
        if not expected_digest or expected_digest != actual_digest:
            raise CapabilityGapError("capability gap manifest digest mismatch")
        entries = manifest.get("entries") or []
        if not isinstance(entries, list):
            raise CapabilityGapError("capability gap manifest entries are invalid")
        listed: set[str] = set()
        total_bytes = 0
        for entry in entries:
            name = str((entry or {}).get("path") or "")
            if not name or name not in names or name in listed:
                raise CapabilityGapError(
                    f"capability gap entry is missing or duplicated: {name}"
                )
            listed.add(name)
            data = archive.read(name)
            if len(data) != int((entry or {}).get("bytes", -1)):
                raise CapabilityGapError(f"capability gap entry size mismatch: {name}")
            if hashlib.sha256(data).hexdigest() != str(
                (entry or {}).get("sha256") or ""
            ):
                raise CapabilityGapError(f"capability gap entry hash mismatch: {name}")
            total_bytes += len(data)
        if listed | {GAP_MANIFEST_NAME} != set(names):
            raise CapabilityGapError("capability gap bundle has unlisted entries")
        if total_bytes != int(manifest.get("total_bytes", -1)):
            raise CapabilityGapError("capability gap bundle total size mismatch")
    return {
        "ok": True,
        "gap_id": manifest.get("gap_id"),
        "bundle_id": manifest.get("bundle_id"),
        "bundle_digest": expected_digest,
        "bundle_sha256": file_sha256(bundle),
        "file_count": len(entries),
        "total_bytes": total_bytes,
    }
