"""Vendor-only key generation and offline license issuance.

This script and its private keys must never be copied into a client bundle.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.offline_license import (  # noqa: E402
    OfflineLicenseRequest,
    issue_offline_license,
    private_key_base64,
    private_key_from_base64,
    public_key_base64,
)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate offline-license keys or issue a device license."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    keygen = sub.add_parser("keygen")
    keygen.add_argument("--private-out", required=True)
    keygen.add_argument("--public-out", required=True)

    issue = sub.add_parser("issue")
    issue.add_argument("--request", required=True)
    issue.add_argument("--private-key", required=True)
    issue.add_argument("--key-id", required=True)
    issue.add_argument("--output", required=True)
    issue.add_argument("--account-id", default="stonebot-owner")
    issue.add_argument(
        "--plan",
        choices=("perpetual", "subscription"),
        default="perpetual",
    )
    issue.add_argument("--not-before")
    issue.add_argument("--expires-at")
    issue.add_argument("--features", default="all_features")

    args = parser.parse_args(argv)
    if args.command == "keygen":
        private_key = Ed25519PrivateKey.generate()
        public_key = private_key.public_key()
        private_path = Path(args.private_out).expanduser().resolve()
        public_path = Path(args.public_out).expanduser().resolve()
        private_path.parent.mkdir(parents=True, exist_ok=True)
        public_path.parent.mkdir(parents=True, exist_ok=True)
        private_path.write_text(
            private_key_base64(private_key) + "\n",
            encoding="utf-8",
        )
        public_path.write_text(
            public_key_base64(public_key) + "\n",
            encoding="utf-8",
        )
        print(
            json.dumps(
                {
                    "ok": True,
                    "private_key": str(private_path),
                    "public_key": str(public_path),
                },
                ensure_ascii=False,
            )
        )
        return 0
    request = OfflineLicenseRequest.model_validate_json(
        Path(args.request).read_text(encoding="utf-8")
    )
    private_key = private_key_from_base64(
        Path(args.private_key).read_text(encoding="utf-8").strip()
    )
    features = [
        item.strip() for item in args.features.split(",") if item.strip()
    ]
    token = issue_offline_license(
        request,
        private_key,
        key_id=args.key_id,
        account_id=args.account_id,
        plan=args.plan,
        not_before=_parse_time(args.not_before),
        expires_at=_parse_time(args.expires_at),
        features=features,
    )
    output = Path(args.output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        token.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "ok": True,
                "license": str(output),
                "installation_id": token.installation_id,
                "license_id": token.license_id,
                "key_id": token.key_id,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
