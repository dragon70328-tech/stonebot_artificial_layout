"""Fetch customer-derived DXF fixtures from private object storage.

The repository stores only fixture metadata and SHA-256 hashes. Customer DXF
bytes live in an S3-compatible bucket or a private mounted fixture directory.
Downloads are content-addressed, verified before publication, and atomically
installed so a failed fetch never replaces a known-good local fixture.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.object_store import S3ObjectStore  # noqa: E402


DEFAULT_MANIFEST = PROJECT_ROOT / "tests" / "fixtures" / "dxf" / "manifest.json"
DEFAULT_DESTINATION = PROJECT_ROOT / "tests" / "fixtures" / "dxf"
DEFAULT_TEMPLATE = "{prefix}/sha256/{sha256}.dxf"


@dataclass(frozen=True)
class FixtureResult:
    file: str
    sha256: str
    object_key: str
    status: str
    bytes: int | None = None
    actual_sha256: str | None = None
    message: str = ""


def _sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_destination(root: Path, filename: str) -> Path:
    if not filename or filename in {".", ".."}:
        raise ValueError(f"invalid fixture filename: {filename!r}")
    if Path(filename).name != filename or "/" in filename or "\\" in filename:
        raise ValueError(f"fixture filename must be a leaf name: {filename!r}")
    root = root.resolve()
    target = (root / filename).resolve()
    if target.parent != root:
        raise ValueError(f"fixture path escapes destination: {filename!r}")
    return target


def _object_key(entry: dict, prefix: str, template: str) -> str:
    sha256 = str(entry.get("sha256") or "").strip().lower()
    if len(sha256) != 64 or any(char not in "0123456789abcdef" for char in sha256):
        raise ValueError(f"invalid sha256 for {entry.get('file')}: {sha256!r}")
    key = template.format(prefix=prefix.strip("/"), sha256=sha256)
    clean = key.replace("\\", "/").lstrip("/")
    if not clean or clean == ".." or clean.startswith("../") or "/../" in clean:
        raise ValueError(f"invalid object key: {key!r}")
    return clean


def _write_verified_temp(
    destination: Path,
    expected_sha256: str,
    expected_bytes: int | None,
    reader: Callable[[Path], None],
) -> tuple[Path, int, str]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="wb",
        prefix=f".{destination.name}.",
        suffix=".part",
        dir=destination.parent,
        delete=False,
    )
    temp_path = Path(handle.name)
    handle.close()
    try:
        reader(temp_path)
        size = temp_path.stat().st_size
        if expected_bytes is not None and size != expected_bytes:
            raise ValueError(
                f"size mismatch: expected {expected_bytes}, received {size}"
            )
        actual_sha256 = _sha256_file(temp_path)
        if actual_sha256 != expected_sha256:
            raise ValueError(
                "sha256 mismatch: "
                f"expected {expected_sha256}, received {actual_sha256}"
            )
        return temp_path, size, actual_sha256
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def _copy_file(source: Path, target: Path) -> None:
    with source.open("rb") as source_handle, target.open("wb") as target_handle:
        shutil.copyfileobj(source_handle, target_handle, length=1024 * 1024)


def load_manifest(path: Path) -> tuple[dict, list[dict]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    files = payload.get("files")
    if not isinstance(files, list):
        raise ValueError("fixture manifest must contain a files array")
    return payload, [item for item in files if isinstance(item, dict)]


def selected_entries(
    entries: list[dict],
    only: set[str] | None = None,
) -> list[dict]:
    if not only:
        return entries
    selected = [item for item in entries if str(item.get("file")) in only]
    missing = sorted(only - {str(item.get("file")) for item in selected})
    if missing:
        raise ValueError(f"fixtures not present in manifest: {missing}")
    return selected


def sync_fixtures(
    *,
    manifest_path: Path = DEFAULT_MANIFEST,
    destination: Path = DEFAULT_DESTINATION,
    source_dir: Path | None = None,
    bucket: str | None = None,
    prefix: str | None = None,
    endpoint_url: str | None = None,
    region: str | None = None,
    access_key_id: str | None = None,
    secret_access_key: str | None = None,
    only: set[str] | None = None,
    verify_only: bool = False,
    force: bool = False,
    strict: bool = False,
) -> list[FixtureResult]:
    manifest, entries = load_manifest(manifest_path)
    storage = manifest.get("storage") or {}
    resolved_prefix = (
        prefix
        if prefix is not None
        else os.environ.get("STONEBOT_FIXTURE_PREFIX")
        or str(storage.get("prefix") or "fixtures")
    )
    template = str(storage.get("object_key_template") or DEFAULT_TEMPLATE)
    store = None
    if source_dir is None and bucket:
        store = S3ObjectStore(
            bucket,
            endpoint_url=endpoint_url,
            region=region,
            prefix="",
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
        )

    results: list[FixtureResult] = []
    for entry in selected_entries(entries, only):
        filename = str(entry.get("file") or "")
        expected_sha256 = str(entry.get("sha256") or "").strip().lower()
        expected_bytes = entry.get("bytes")
        expected_bytes = int(expected_bytes) if expected_bytes is not None else None
        key = _object_key(entry, resolved_prefix, template)
        try:
            target = _safe_destination(destination, filename)
        except ValueError as exc:
            results.append(
                FixtureResult(
                    file=filename,
                    sha256=expected_sha256,
                    object_key=key,
                    status="failed",
                    bytes=expected_bytes,
                    message=str(exc),
                )
            )
            continue

        if target.is_file() and not force:
            actual_sha256 = _sha256_file(target)
            size = target.stat().st_size
            if actual_sha256 == expected_sha256 and (
                expected_bytes is None or size == expected_bytes
            ):
                results.append(
                    FixtureResult(
                        file=filename,
                        sha256=expected_sha256,
                        object_key=key,
                        status="present",
                        bytes=size,
                        actual_sha256=actual_sha256,
                    )
                )
                continue
            results.append(
                FixtureResult(
                    file=filename,
                    sha256=expected_sha256,
                    object_key=key,
                    status="mismatch",
                    bytes=size,
                    actual_sha256=actual_sha256,
                    message="existing file does not match manifest; not overwritten",
                )
            )
            continue

        if verify_only:
            results.append(
                FixtureResult(
                    file=filename,
                    sha256=expected_sha256,
                    object_key=key,
                    status="missing",
                    bytes=expected_bytes,
                    message="file is absent",
                )
            )
            continue

        try:
            if source_dir is not None:
                candidates = [
                    source_dir / filename,
                    source_dir / key,
                ]
                source = next((path for path in candidates if path.is_file()), None)
                if source is None:
                    raise FileNotFoundError(
                        f"source file not found under {source_dir}"
                    )
                reader = lambda temp: _copy_file(source, temp)
            elif store is not None:
                reader = lambda temp: temp.write_bytes(store.get_bytes(key))
            else:
                raise RuntimeError(
                    "no fixture source configured; set --source-dir or "
                    "--s3-bucket/STONEBOT_FIXTURE_BUCKET"
                )

            temp_path, size, actual_sha256 = _write_verified_temp(
                target,
                expected_sha256,
                expected_bytes,
                reader,
            )
            os.replace(temp_path, target)
            results.append(
                FixtureResult(
                    file=filename,
                    sha256=expected_sha256,
                    object_key=key,
                    status="downloaded",
                    bytes=size,
                    actual_sha256=actual_sha256,
                )
            )
        except Exception as exc:  # noqa: BLE001 - return structured status
            results.append(
                FixtureResult(
                    file=filename,
                    sha256=expected_sha256,
                    object_key=key,
                    status="failed",
                    bytes=expected_bytes,
                    message=f"{type(exc).__name__}: {exc}",
                )
            )
    return results


def _truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fetch and verify private StoneBot DXF fixtures"
    )
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--destination", type=Path, default=DEFAULT_DESTINATION)
    parser.add_argument(
        "--source-dir",
        type=Path,
        help="private mounted fixture directory; filenames or hash object keys",
    )
    parser.add_argument(
        "--s3-bucket",
        default=os.environ.get("STONEBOT_FIXTURE_BUCKET")
        or os.environ.get("STONEBOT_S3_BUCKET"),
    )
    parser.add_argument("--s3-endpoint-url", default=os.environ.get("STONEBOT_S3_ENDPOINT_URL"))
    parser.add_argument("--s3-region", default=os.environ.get("STONEBOT_S3_REGION"))
    parser.add_argument(
        "--s3-access-key-id",
        default=os.environ.get("STONEBOT_S3_ACCESS_KEY_ID"),
    )
    parser.add_argument(
        "--s3-secret-access-key",
        default=os.environ.get("STONEBOT_S3_SECRET_ACCESS_KEY"),
    )
    parser.add_argument("--prefix", default=None)
    parser.add_argument("--only", default="", help="comma-separated fixture filenames")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--list-keys", action="store_true")
    parser.add_argument("--json", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    only = {item.strip() for item in args.only.split(",") if item.strip()}
    manifest, entries = load_manifest(args.manifest)
    storage = manifest.get("storage") or {}
    prefix = (
        args.prefix
        if args.prefix is not None
        else os.environ.get("STONEBOT_FIXTURE_PREFIX")
        or str(storage.get("prefix") or "fixtures")
    )
    template = str(storage.get("object_key_template") or DEFAULT_TEMPLATE)

    if args.list_keys:
        for entry in selected_entries(entries, only or None):
            print(_object_key(entry, prefix, template))
        return 0

    try:
        results = sync_fixtures(
            manifest_path=args.manifest,
            destination=args.destination,
            source_dir=args.source_dir,
            bucket=args.s3_bucket,
            prefix=prefix,
            endpoint_url=args.s3_endpoint_url,
            region=args.s3_region,
            access_key_id=args.s3_access_key_id,
            secret_access_key=args.s3_secret_access_key,
            only=only or None,
            verify_only=args.verify_only,
            force=args.force,
            strict=args.strict or _truthy(os.environ.get("STONEBOT_REQUIRE_FIXTURES")),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"fixture sync failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    for item in results:
        suffix = f" {item.message}" if item.message else ""
        print(f"[{item.status.upper()}] {item.file}{suffix}")

    failures = [item for item in results if item.status in {"failed", "mismatch"}]
    missing = [item for item in results if item.status == "missing"]
    report = {
        "schema_version": 1,
        "summary": {
            "total": len(results),
            "present": sum(item.status == "present" for item in results),
            "downloaded": sum(item.status == "downloaded" for item in results),
            "missing": len(missing),
            "failed": len(failures),
        },
        "files": [asdict(item) for item in results],
    }
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    strict = args.strict or _truthy(os.environ.get("STONEBOT_REQUIRE_FIXTURES"))
    return 1 if failures or (strict and missing) else 0


if __name__ == "__main__":
    raise SystemExit(main())
