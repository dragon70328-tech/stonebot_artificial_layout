"""Verify a running release and optionally roll back on health failure."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.local_runtime import LocalRuntimeLayout  # noqa: E402
from src.release_health import probe_release_health  # noqa: E402
from src.release_manifest import public_key_from_base64  # noqa: E402
from src.update_manager import UpdateInstaller  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check the running StoneBot release and roll back on failure.",
    )
    parser.add_argument("--root")
    parser.add_argument("--health-url", required=True)
    parser.add_argument("--public-key-file")
    parser.add_argument("--expected-version")
    parser.add_argument("--attempts", type=int, default=10)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--auto-rollback", action="store_true")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    layout = LocalRuntimeLayout.resolve(args.root).ensure()
    installer = UpdateInstaller(layout)
    current = installer.read_current()
    expected_version = args.expected_version or str(
        (current.get("active") or {}).get("version") or ""
    )
    result = probe_release_health(
        args.health_url,
        expected_version,
        attempts=args.attempts,
        interval_seconds=args.interval,
        timeout_seconds=args.timeout,
    )
    payload = {
        "health": asdict(result),
        "rolled_back": False,
        "restart_required": False,
    }
    exit_code = 0 if result.healthy else 1
    if result.healthy:
        installer.acknowledge_health(expected_version)
    elif args.auto_rollback:
        if not args.public_key_file:
            parser.error("--public-key-file is required with --auto-rollback")
        public_key = public_key_from_base64(
            Path(args.public_key_file)
            .read_text(encoding="utf-8")
            .strip()
        )
        pointer = installer.rollback(public_key=public_key)
        payload.update(
            {
                "rolled_back": True,
                "restart_required": True,
                "active_version": (
                    pointer.get("active") or {}
                ).get("version"),
                "previous_version": (
                    pointer.get("previous") or {}
                ).get("version"),
            }
        )
        exit_code = 2

    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text, encoding="utf-8")
    print(text, end="")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
