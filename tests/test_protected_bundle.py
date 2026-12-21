"""Protected asset pack and Windows offline bundle structure."""

from __future__ import annotations

import json
import base64
import zipfile
from pathlib import Path

import pytest

from scripts.build_protected_windows_bundle import build_protected_bundle
from src.protected_assets import decrypt_resource_map, encrypt_resource_map
from src.profile_paths import load_merged_profiles
from src.rule_registry import load_default_ruleset_registry


def test_encrypted_resource_map_roundtrip_and_tamper():
    key = b"k" * 32
    payload = encrypt_resource_map(
        {
            "rules/r1.json": b'{"version":"r1"}',
            "drawing_profiles/a.json": b'{"name":"a"}',
        },
        key,
    )
    restored = decrypt_resource_map(payload, key)
    assert restored["rules/r1.json"] == b'{"version":"r1"}'
    payload["ciphertext"] = payload["ciphertext"][:-4] + "AAAA"
    with pytest.raises(Exception):
        decrypt_resource_map(payload, key)


def test_windows_bundle_has_compiled_app_marketplace_and_signed_manifest(
    tmp_path,
):
    runtime = tmp_path / "python-runtime"
    runtime.mkdir()
    (runtime / "python.exe").write_bytes(b"fake-python")
    app = tmp_path / "compiled-app"
    (app / "src").mkdir(parents=True)
    (app / "src" / "mcp_server.cp310-win_amd64.pyd").write_bytes(b"pyd")
    key_file = tmp_path / "public-key.txt"
    key_file.write_text("public-key", encoding="utf-8")

    result = build_protected_bundle(
        output_dir=tmp_path / "dist",
        version="0.5.0",
        python_runtime=runtime,
        license_public_key_file=key_file,
        precompiled_app=app,
        master_key=b"m" * 32,
    )
    archive_path = Path(result["zip"])
    assert archive_path.is_file()
    with zipfile.ZipFile(archive_path) as archive:
        names = set(archive.namelist())
        assert "install.ps1" in names
        assert "payload/assets.pak" in names
        assert (
            "payload/app/src/mcp_server.cp310-win_amd64.pyd" in names
        )
        assert (
            "marketplace/.agents/plugins/marketplace.json" in names
        )
        assert not any(
            name.startswith("payload/app/src/")
            and name.endswith((".py", ".pyc"))
            for name in names
        )
        release = json.loads(archive.read("release.json"))
        assert release["version"] == "0.5.0"
        assert release["package_digest"]
        mcp_manifest = json.loads(
            archive.read(
                "marketplace/plugins/"
                "stonebot-artificial-stone-layout/.mcp.json"
            )
        )
        command = mcp_manifest["mcpServers"]["stonebot"]["command"]
        assert command == "powershell.exe"


def test_bundle_builder_rejects_readable_first_party_python(tmp_path):
    runtime = tmp_path / "python-runtime"
    runtime.mkdir()
    (runtime / "python.exe").write_bytes(b"fake")
    app = tmp_path / "leaky-app"
    (app / "src").mkdir(parents=True)
    (app / "src" / "secret.py").write_text("print('source')", encoding="utf-8")
    key_file = tmp_path / "public-key.txt"
    key_file.write_text("public-key", encoding="utf-8")
    with pytest.raises(RuntimeError, match="source leaked"):
        build_protected_bundle(
            output_dir=tmp_path / "dist",
            version="0.5.0",
            python_runtime=runtime,
            license_public_key_file=key_file,
            precompiled_app=app,
            master_key=b"m" * 32,
        )


def test_protected_pack_loads_rules_and_profiles_without_plaintext(
    tmp_path, monkeypatch
):
    project = Path(__file__).resolve().parents[1]
    key = b"z" * 32
    resources = {}
    for folder in ("rules", "drawing_profiles"):
        for path in (project / folder).rglob("*.json"):
            resources[path.relative_to(project).as_posix()] = path.read_bytes()
    pack = tmp_path / "assets.pak"
    pack.write_text(
        json.dumps(encrypt_resource_map(resources, key)),
        encoding="utf-8",
    )
    monkeypatch.setenv("STONEBOT_PROTECTED_ASSET_PACK", str(pack))
    monkeypatch.setenv(
        "STONEBOT_PROTECTED_ASSET_KEY",
        base64.b64encode(key).decode("ascii"),
    )
    registry = load_default_ruleset_registry()
    assert registry.active().version == "r4"
    profiles = load_merged_profiles()
    assert profiles
