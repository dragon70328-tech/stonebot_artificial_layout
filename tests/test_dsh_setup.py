"""Tests for the one-command StoneBot profile installer."""

from __future__ import annotations

import json
import sys

import pytest

from scripts.setup_dsh_profile import (
    PLUGIN_PACKAGE,
    build_model_patch,
    build_profile_package,
    install_profile,
)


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
    assert plugin_manifest["version"] == "0.2.5"
    assert (plugin_root / "prompts" / "stonebot.md").read_text(
        encoding="utf-8"
    ).startswith("# StoneBot")
    patch = (plugin_root / "cordis.patch.yml").read_text(encoding="utf-8")
    assert "default: stonebot" in patch
    assert '"workflow"' in patch
    assert "--data-root" in patch
    assert str(data_root.resolve()).replace("\\", "/") in patch
    assert "tool-pwsh" not in patch
    assert "tool-fs" not in patch
    assert "failOnStartupError: true" in patch
    assert "deepseek-official" in (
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
