"""List or roll back verified StoneBot Runtime releases."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.local_runtime import LocalRuntimeLayout  # noqa: E402
from src.release_manifest import public_key_from_base64  # noqa: E402
from src.update_manager import UpdateInstaller  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="List or roll back signed StoneBot releases.",
    )
    parser.add_argument("--root")
    parser.add_argument("--public-key-file")
    parser.add_argument("--version")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--product", default="stonebot")
    parser.add_argument("--channel", default="stable")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    public_key = None
    if args.public_key_file:
        public_key = public_key_from_base64(
            Path(args.public_key_file).read_text(encoding="utf-8").strip()
        )

    layout = LocalRuntimeLayout.resolve(args.root).ensure()
    installer = UpdateInstaller(
        layout,
        product=args.product,
        channel=args.channel,
    )
    current = installer.read_current()

    if args.list:
        payload = {
            "current": current,
            "available": installer.available_releases(public_key),
        }
        if args.json is not None:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if public_key is None:
        parser.error("--public-key-file is required for rollback")
    pointer = installer.rollback(args.version, public_key=public_key)
    payload = {
        "rolled_back": True,
        "active_version": (pointer.get("active") or {}).get("version"),
        "previous_version": (pointer.get("previous") or {}).get("version"),
        "current": pointer,
    }
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
