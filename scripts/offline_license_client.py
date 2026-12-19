"""Client-side activation helper for protected offline packages."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.local_runtime import LocalRuntimeLayout  # noqa: E402
from src.offline_license import (  # noqa: E402
    OfflineLicenseGuard,
    create_license_request,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Create an offline license request or import a signed license."
    )
    parser.add_argument("--root", help="StoneBot local root")
    sub = parser.add_subparsers(dest="command", required=True)

    request = sub.add_parser("request")
    request.add_argument("--name", help="Display name for this PC")
    request.add_argument("--output", required=True)

    import_cmd = sub.add_parser("import")
    import_cmd.add_argument("--public-key-file", required=True)
    import_cmd.add_argument("--license", required=True)
    import_cmd.add_argument("--name")

    status = sub.add_parser("status")
    status.add_argument("--public-key-file", required=True)
    status.add_argument("--name")

    args = parser.parse_args(argv)
    layout = LocalRuntimeLayout.resolve(args.root).ensure()
    if args.command == "request":
        payload = create_license_request(
            layout,
            display_name=args.name,
        ).model_dump(mode="json")
        output = Path(args.output).expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        result = {
            "ok": True,
            "request_path": str(output),
            "installation_id": payload["installation_id"],
        }
    else:
        guard = OfflineLicenseGuard(
            layout,
            Path(args.public_key_file)
            .read_text(encoding="utf-8")
            .strip(),
            display_name=args.name,
        )
        if args.command == "import":
            result = {
                "ok": True,
                "license": guard.import_license(args.license).to_dict(),
            }
        else:
            status_model = guard.status()
            result = {
                "ok": status_model.valid,
                "license": status_model.to_dict(),
            }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
