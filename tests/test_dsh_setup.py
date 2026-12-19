"""Tests for the one-command StoneBot profile installer."""

from __future__ import annotations

import json
import sys
import tarfile
from pathlib import Path

import pytest
from PIL import Image

from scripts.setup_dsh_profile import (
    PLUGIN_PACKAGE,
    build_model_patch,
    build_profile_package,
    install_profile,
)
from scripts.build_dsh_plugin import build_plugin_tarball


def test_profile_manifest_selects_stonebot_bundle_for_web_and_headless():
    web = build_profile_package("stonebot", mode="web")
    headless = build_profile_package("stonebot_headless", mode="headless")

    assert web["dsh"]["profile"]["bundles"] == [
        "@deepseek-ai/dsh-base",
        "@deepseek-ai/dsh-web-app",
        PLUGIN_PACKAGE,
    ]
    assert headless["dsh"]["profile"]["bundles"] == [
        "@deepseek-ai/dsh-base",
        "@deepseek-ai/dsh-headless",
        PLUGIN_PACKAGE,
    ]
    with pytest.raises(ValueError):
        build_profile_package("stonebot", mode="invalid")
    assert "provider: deepseek-account" in build_model_patch("web")
    assert "provider: deepseek-official" in build_model_patch("headless")
    assert "default: stonebot" in build_model_patch("web")


def test_install_profile_is_self_contained_and_mcp_only(tmp_path):
    dsh_home = tmp_path / "dsh-home"
    data_root = tmp_path / "stonebot-data"

    profile_dir = install_profile(
        dsh_home=dsh_home,
        profile_name="stonebot_low_model",
        python=sys.executable,
        mode="headless",
        data_root=data_root,
    )

    manifest = json.loads(
        (profile_dir / "package.json").read_text(encoding="utf-8")
    )
    assert manifest["name"] == "dsh-profile-stonebot_low_model"
    assert manifest["dsh"]["profile"]["bundles"] == [
        "@deepseek-ai/dsh-base",
        "@deepseek-ai/dsh-headless",
        PLUGIN_PACKAGE,
    ]
    plugin_root = profile_dir / "node_modules" / PLUGIN_PACKAGE
    plugin_manifest = json.loads(
        (plugin_root / "package.json").read_text(encoding="utf-8")
    )
    assert plugin_manifest["version"] == "0.5.0"
    assert (plugin_root / "prompts" / "stonebot.md").read_text(
        encoding="utf-8"
    ).startswith("# StoneBot")
    patch = (plugin_root / "cordis.patch.yml").read_text(encoding="utf-8")
    assert "default: stonebot" not in patch
    assert "preset-stonebot" in patch
    assert '"workflow"' in patch
    assert "--data-root" in patch
    assert str(data_root.resolve()).replace("\\", "/") in patch
    assert "tool-pwsh" not in patch
    assert "tool-fs" not in patch
    assert "failOnStartupError: true" in patch
    assert "deepseek-official" in (
        profile_dir / "cordis.patch.yml"
    ).read_text(encoding="utf-8")
    assert "default: stonebot" in (
        profile_dir / "cordis.patch.yml"
    ).read_text(encoding="utf-8")

    with pytest.raises(FileExistsError):
        install_profile(
            dsh_home=dsh_home,
            profile_name="stonebot_low_model",
            python=sys.executable,
        )

    updated = install_profile(
        dsh_home=dsh_home,
        profile_name="stonebot_low_model",
        python=sys.executable,
        mode="web",
        force=True,
    )
    assert updated == profile_dir
    assert json.loads((profile_dir / "package.json").read_text())["dsh"][
        "profile"
    ]["bundles"][1] == "@deepseek-ai/dsh-web-app"


def test_install_profile_rejects_unsafe_name(tmp_path):
    with pytest.raises(ValueError):
        install_profile(
            dsh_home=tmp_path,
            profile_name="../escape",
            python=sys.executable,
        )


def test_build_plugin_tarball_is_downloadable_and_self_contained(tmp_path):
    from integrations.deepseek_harness.make_local_plugin import (
        PROJECT_ROOT_PLACEHOLDER,
        ICON_URL_PLACEHOLDER,
    )
    project_root = Path(__file__).resolve().parents[1]

    tarball, expanded = build_plugin_tarball(
        project_root=project_root,
        python=sys.executable,
        data_root=tmp_path / "data",
        logo=project_root
        / "integrations"
        / "deepseek_harness"
        / "dsh_plugin"
        / "assets"
        / "stonebot_logo.png",
        output_dir=tmp_path / "dist",
    )

    assert tarball.is_file()
    assert expanded.is_dir()
    with tarfile.open(tarball, "r:gz") as archive:
        names = set(archive.getnames())
        assert "package/package.json" in names
        assert "package/client/client.js" in names
        assert "package/lib/preset.js" in names
        assert "package/assets/stonebot_icon.png" in names
        client = archive.extractfile(
            "package/client/client.js"
        ).read().decode("utf-8")
        patch = archive.extractfile(
            "package/cordis.patch.yml"
        ).read().decode("utf-8")
        icon_bytes = archive.extractfile(
            "package/assets/stonebot_icon.png"
        ).read()
    assert PROJECT_ROOT_PLACEHOLDER not in client
    assert ICON_URL_PLACEHOLDER not in client
    assert "agentPreset: \"stonebot\"" in client
    assert "uiWorkspace.openWorkspace" in client
    assert "workspaces.create" in client
    assert "sidebar.panellist" in client
    assert "stonebot_artificial_layout" in client
    assert "powershell" not in client.lower()
    assert "child_process" not in client
    assert "stonebot-artificial-layout" in patch
    assert "preset-stonebot" in patch
    assert "mcp-stonebot" in patch
    assert "default: stonebot" not in patch
    assert len(icon_bytes) < 256 * 1024
    with Image.open(Path(expanded) / "assets" / "stonebot_icon.png") as icon:
        assert icon.size == (128, 128)
