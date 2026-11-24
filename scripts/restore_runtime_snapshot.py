"""Restore a verified snapshot into a new empty Runtime root."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.local_runtime import read_data_version  # noqa: E402
from src.runtime_snapshot import restore_runtime_snapshot  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Restore StoneBot data into a new empty Runtime root.",
    )
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--target-root", required=True, type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    layout = restore_runtime_snapshot(args.snapshot, args.target_root)
    payload = {
        "restored": True,
        "target_root": str(layout.root),
        "data_version": read_data_version(layout),
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
