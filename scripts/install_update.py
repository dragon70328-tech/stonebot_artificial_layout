"""Download, verify, stage and activate one signed StoneBot release."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urljoin, urlparse

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.local_runtime import (  # noqa: E402
    LocalRuntimeLayout,
    RuntimeAlreadyRunning,
    acquire_runtime_instance,
    read_data_version,
)
from src.release_manifest import public_key_from_base64  # noqa: E402
from src.release_selftest import staged_release_selftest  # noqa: E402
from src.runtime_snapshot import create_runtime_snapshot  # noqa: E402
from src.update_manager import (  # noqa: E402
    UpdateInstaller,
    candidate_for_update,
    download_release_artifact,
    fetch_release_manifest,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install one verified StoneBot update.",
    )
    parser.add_argument("--manifest-url", required=True)
    parser.add_argument("--public-key-file", required=True)
    parser.add_argument("--root")
    parser.add_argument("--current-data-version", type=int)
    parser.add_argument("--product", default="stonebot")
    parser.add_argument("--channel", default="stable")
    parser.add_argument(
        "--artifact-url",
        help="Defaults to the artifact filename beside the manifest URL.",
    )
    parser.add_argument(
        "--backup-dir",
        type=Path,
        help="User-selected directory for a pre-activation data snapshot.",
    )
    parser.add_argument(
        "--allow-no-data-backup",
        action="store_true",
        help="Explicitly allow activation without a data snapshot.",
    )
    parser.add_argument(
        "--wait-lock-seconds",
        type=float,
        default=0.0,
        help="How long to wait for the Runtime to stop before activation.",
    )
    args = parser.parse_args(argv)

    public_key = public_key_from_base64(
        Path(args.public_key_file).read_text(encoding="utf-8").strip()
    )
    layout = LocalRuntimeLayout.resolve(args.root).ensure()
    current_data_version = (
        args.current_data_version
        if args.current_data_version is not None
        else read_data_version(layout)
    )
    if current_data_version < 1:
        parser.error("--current-data-version must be positive")
    if args.backup_dir is None and not args.allow_no_data_backup:
        parser.error(
            "--backup-dir is required unless --allow-no-data-backup is set"
        )
    installer = UpdateInstaller(
        layout,
        product=args.product,
        channel=args.channel,
    )
    manifest = fetch_release_manifest(
        args.manifest_url,
        public_key,
        expected_product=args.product,
        expected_channel=args.channel,
    )
    current = installer.read_current()
    current_version = str(
        (current.get("active") or {}).get("version") or "0.0.0"
    )
    candidate = candidate_for_update(
        manifest,
        current_version=current_version,
        current_data_version=current_data_version,
        product=args.product,
        channel=args.channel,
    )
    if not candidate.update_available:
        print(
            json.dumps(
                {
                    "updated": False,
                    "reason": candidate.reason,
                    "current_version": current_version,
                    "available_version": manifest.version,
                },
                ensure_ascii=False,
            )
        )
        return 0

    artifact_url = args.artifact_url or urljoin(
        args.manifest_url,
        manifest.artifact.filename,
    )
    if (
        urlparse(artifact_url).scheme != "https"
        or urlparse(artifact_url).netloc
        != urlparse(args.manifest_url).netloc
    ):
        parser.error(
            "--artifact-url must use HTTPS and the same origin as the manifest"
        )
    artifact = download_release_artifact(manifest, artifact_url, layout)
    version_dir = installer.stage_release(
        manifest,
        artifact,
        public_key,
        self_test=staged_release_selftest,
    )
    try:
        with acquire_runtime_instance(
            layout,
            timeout_seconds=max(0.0, args.wait_lock_seconds),
        ):
            snapshot = (
                create_runtime_snapshot(
                    layout,
                    args.backup_dir,
                    label=f"pre-update-{manifest.version}",
                )
                if args.backup_dir is not None
                else None
            )
            pointer = installer.activate(manifest, public_key)
    except RuntimeAlreadyRunning:
        print(
            "StoneBot Runtime is still running; stop it before activation",
            file=sys.stderr,
        )
        return 2
    print(
        json.dumps(
            {
                "updated": True,
                "version": manifest.version,
                "version_directory": str(version_dir),
                "data_snapshot": (
                    str(snapshot.root) if snapshot is not None else None
                ),
                "data_version": current_data_version,
                "current": pointer,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
