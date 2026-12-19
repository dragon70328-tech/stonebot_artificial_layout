"""Read-only built-in profiles and writable per-user profile overlays."""

from __future__ import annotations

import os
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def builtin_profiles_dir() -> Path:
    return PROJECT_ROOT / "drawing_profiles"


def user_profiles_dir() -> Path:
    """Return the writable profile root used by installed/local runtimes."""
    explicit = os.environ.get("STONEBOT_PROFILES_ROOT", "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    local_root = os.environ.get("STONEBOT_LOCAL_ROOT", "").strip()
    if local_root:
        return (Path(local_root).expanduser().resolve() / "data" / "profiles")
    mcp_root = os.environ.get("STONEBOT_MCP_DATA_ROOT", "").strip()
    if mcp_root:
        return Path(mcp_root).expanduser().resolve() / "profiles"
    data_root = os.environ.get("STONEBOT_DATA_ROOT", "").strip()
    if data_root:
        return Path(data_root).expanduser().resolve() / "profiles"
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = (
            Path(local_app_data)
            if local_app_data
            else Path.home() / "AppData" / "Local"
        )
        return base / "StoneBot" / "data" / "profiles"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "stonebot" / "data" / "profiles"


def profile_roots() -> tuple[Path, ...]:
    """Built-in first, then user overlay (later roots win by profile name)."""
    builtin = builtin_profiles_dir()
    user = user_profiles_dir()
    if user.resolve() == builtin.resolve():
        return (builtin,)
    return (builtin, user)


def profile_cases_dirs() -> tuple[Path, ...]:
    return tuple(root / "validated_cases" for root in profile_roots())


def profile_templates_dirs() -> tuple[Path, ...]:
    return tuple(root / "validated_templates" for root in profile_roots())


def load_merged_profiles():
    """Load all built-in profiles and overlay user profiles by name."""
    import json

    from src.drawing_profile import DrawingProfile, load_profiles
    from src.protected_assets import (
        protected_asset_pack_path,
        protected_assets,
    )

    merged = {}
    if protected_asset_pack_path() is not None:
        for name, raw in sorted(
            protected_assets("drawing_profiles/").items()
        ):
            relative = name[len("drawing_profiles/") :]
            if "/" in relative or not name.lower().endswith(".json"):
                continue
            payload = json.loads(raw.decode("utf-8"))
            profile = DrawingProfile.from_dict(payload)
            merged[profile.name] = profile
    for root in profile_roots():
        if not root.is_dir():
            continue
        for profile in load_profiles(root):
            merged[profile.name] = profile
    return list(merged.values())


def load_merged_cases():
    """Load built-in and user validated cases, user cases taking precedence."""
    import json

    from src.case_library import CaseRecord, load_cases
    from src.protected_assets import (
        protected_asset_pack_path,
        protected_assets,
    )

    merged = {}
    if protected_asset_pack_path() is not None:
        prefix = "drawing_profiles/validated_cases/"
        for name, raw in sorted(protected_assets(prefix).items()):
            if not name.lower().endswith(".json"):
                continue
            case = CaseRecord.from_dict(json.loads(raw.decode("utf-8")))
            merged[case.case_id] = case
    for directory in profile_cases_dirs():
        if not directory.is_dir():
            continue
        for case in load_cases(directory):
            merged[case.case_id] = case
    return list(merged.values())
