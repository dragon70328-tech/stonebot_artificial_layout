"""Authenticated encrypted resource pack for packaged StoneBot assets."""

from __future__ import annotations

import base64
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


ASSET_PACK_ENV = "STONEBOT_PROTECTED_ASSET_PACK"


class ProtectedAssetError(RuntimeError):
    pass


def _derive_key(master_key: bytes, salt: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        info=b"stonebot-protected-assets-v1",
    ).derive(master_key)


def encrypt_resource_map(
    resources: dict[str, bytes],
    master_key: bytes,
    *,
    nonce: bytes | None = None,
    salt: bytes | None = None,
) -> dict[str, Any]:
    if len(master_key) != 32:
        raise ValueError("master key must be 32 bytes")
    nonce = nonce or os.urandom(12)
    salt = salt or os.urandom(16)
    normalized = {
        str(key).replace("\\", "/"): base64.b64encode(value).decode("ascii")
        for key, value in sorted(resources.items())
    }
    plaintext = json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    ciphertext = AESGCM(_derive_key(master_key, salt)).encrypt(
        nonce,
        plaintext,
        b"stonebot-protected-assets-v1",
    )
    return {
        "schema_version": 1,
        "algorithm": "aes-256-gcm",
        "kdf": "hkdf-sha256",
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
    }


def decrypt_resource_map(
    payload: dict[str, Any],
    master_key: bytes,
) -> dict[str, bytes]:
    if payload.get("schema_version") != 1:
        raise ProtectedAssetError("unsupported protected asset pack version")
    if payload.get("algorithm") != "aes-256-gcm":
        raise ProtectedAssetError("unsupported protected asset cipher")
    try:
        salt = base64.b64decode(payload["salt"], validate=True)
        nonce = base64.b64decode(payload["nonce"], validate=True)
        ciphertext = base64.b64decode(payload["ciphertext"], validate=True)
        plaintext = AESGCM(_derive_key(master_key, salt)).decrypt(
            nonce,
            ciphertext,
            b"stonebot-protected-assets-v1",
        )
        encoded = json.loads(plaintext.decode("utf-8"))
        return {
            str(key): base64.b64decode(value, validate=True)
            for key, value in encoded.items()
        }
    except Exception as exc:
        raise ProtectedAssetError(
            f"protected asset pack verification failed: {exc}"
        ) from exc


def _runtime_master_key() -> bytes:
    try:
        from src._offline_asset_key import RUNTIME_ASSET_KEY

        if isinstance(RUNTIME_ASSET_KEY, str):
            return base64.b64decode(RUNTIME_ASSET_KEY)
        return bytes(RUNTIME_ASSET_KEY)
    except ImportError:
        value = os.environ.get("STONEBOT_PROTECTED_ASSET_KEY", "").strip()
        if value:
            return base64.b64decode(value)
        raise ProtectedAssetError(
            "protected assets requested but runtime asset key is unavailable"
        )


@lru_cache(maxsize=8)
def _load_pack(path_text: str) -> dict[str, bytes]:
    path = Path(path_text)
    if not path.is_file():
        raise ProtectedAssetError(f"protected asset pack is missing: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    return decrypt_resource_map(payload, _runtime_master_key())


def protected_asset_pack_path() -> Path | None:
    value = os.environ.get(ASSET_PACK_ENV, "").strip()
    return Path(value).expanduser().resolve() if value else None


def load_protected_asset(relative_path: str) -> bytes:
    pack = protected_asset_pack_path()
    if pack is None:
        raise ProtectedAssetError("no protected asset pack configured")
    key = str(relative_path).replace("\\", "/").lstrip("/")
    resources = _load_pack(str(pack))
    try:
        return resources[key]
    except KeyError as exc:
        raise ProtectedAssetError(f"protected asset not found: {key}") from exc


def protected_assets(prefix: str = "") -> dict[str, bytes]:
    pack = protected_asset_pack_path()
    if pack is None:
        return {}
    normalized = str(prefix).replace("\\", "/").lstrip("/")
    return {
        key: value
        for key, value in _load_pack(str(pack)).items()
        if key.startswith(normalized)
    }
