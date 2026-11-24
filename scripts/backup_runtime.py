"""Create a verified local Runtime data snapshot."""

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
from src.runtime_snapshot import create_runtime_snapshot  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Back up StoneBot Runtime data with verified file hashes.",
    )
    parser.add_argument("--root")
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--label", default="manual")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    layout = LocalRuntimeLayout.resolve(args.root)
    snapshot = create_runtime_snapshot(
        layout,
        args.destination,
        label=args.label,
    )
    payload = {
        **asdict(snapshot),
        "root": str(snapshot.root),
        "manifest_path": str(snapshot.manifest_path),
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
