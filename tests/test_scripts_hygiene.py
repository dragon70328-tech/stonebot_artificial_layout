"""Static hygiene checks for the thin CLI scripts under ``scripts/``.

These tests protect the boundary between production entrypoints and exploratory
analysis code:

* every script is valid Python and safe to import;
* scripts do not embed user-home absolute paths;
* every script is catalogued in ``scripts/README.md``.
"""

from __future__ import annotations

import re
from pathlib import Path

import ezdxf

from scripts.extract_elevation_panels import (
    build_parser as build_elevation_parser,
    extract_elevation_panels,
)
from scripts.run_recognition_model_ops import (
    build_parser as build_recognition_ops_parser,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
USER_HOME_PATH = re.compile(r"(?i)(?:[A-Z]:[\\/]Users[\\/]|/Users/|/home/)")
MAIN_GUARD = re.compile(
    r"""if\s+__name__\s*==\s*["']__main__["']\s*:""",
)
README_SCRIPT_REFERENCE = re.compile(r"`([a-z0-9_]+\.py)`")


def _script_files() -> list[Path]:
    return sorted(SCRIPTS_DIR.glob("*.py"))


def test_scripts_compile_and_do_not_embed_user_home_paths():
    scripts = _script_files()
    assert scripts, "scripts/ must contain Python entrypoints"

    for script in scripts:
        source = script.read_text(encoding="utf-8-sig")
        compile(source, str(script), "exec")
        assert not USER_HOME_PATH.search(source), (
            f"{script.name} embeds a user-home absolute path; "
            "use CLI arguments or Runtime configuration instead"
        )


def test_every_script_has_an_import_safe_main_guard():
    missing = []
    for script in _script_files():
        source = script.read_text(encoding="utf-8-sig")
        if not MAIN_GUARD.search(source):
            missing.append(script.name)

    assert missing == [], (
        "scripts must guard top-level side effects with "
        f"if __name__ == '__main__': {missing}"
    )


def test_scripts_readme_catalogues_every_python_script():
    readme = (SCRIPTS_DIR / "README.md").read_text(encoding="utf-8")
    missing = [
        script.name
        for script in _script_files()
        if script.name not in readme
    ]

    assert missing == [], (
        f"scripts/README.md is missing script entries: {missing}"
    )

    missing_targets = sorted(
        name
        for name in README_SCRIPT_REFERENCE.findall(readme)
        if not (SCRIPTS_DIR / name).is_file()
    )
    assert missing_targets == [], (
        f"scripts/README.md references missing scripts: {missing_targets}"
    )


def test_refactored_scripts_expose_explicit_cli_parsers():
    elevation_help = build_elevation_parser().format_help()
    assert "dxf" in elevation_help
    assert "--out-dir" in elevation_help

    recognition_help = build_recognition_ops_parser().format_help()
    assert "--feedback-dir" in recognition_help
    assert "--output-dir" in recognition_help


def test_extract_elevation_panels_accepts_explicit_paths(tmp_path):
    source = tmp_path / "elevation.dxf"
    output_dir = tmp_path / "out"

    doc = ezdxf.new("R2010")
    doc.units = 4
    msp = doc.modelspace()
    msp.add_text(
        "A立面",
        height=100,
        dxfattribs={"insert": (0, 0)},
    )
    msp.add_text(
        "材料：ST-1",
        height=80,
        dxfattribs={"insert": (0, -100)},
    )
    msp.add_lwpolyline(
        [(0, 500), (1000, 500), (1000, 1500), (0, 1500)],
        close=True,
    )
    doc.saveas(source)

    result = extract_elevation_panels(source, output_dir)

    assert result["stone_panels"] == 1
    assert result["niches"] == 0
    assert result["doors"] == 0
    assert Path(result["dxf_path"]).is_file()
    assert Path(result["csv_path"]).is_file()
    assert result["rows"][0]["类型"] == "石材板"
    assert result["rows"][0]["材料"] == "材料：ST-1"

    output_doc = ezdxf.readfile(result["dxf_path"])
    layers = {entity.dxf.layer for entity in output_doc.modelspace()}
    assert {"ELEV", "MATERIAL", "OUTER", "NUMBERS"} <= layers
