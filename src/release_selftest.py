"""Trusted, side-effect-bounded self-test for a staged Runtime release."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def run_release_selftest(work_dir: str | Path | None = None) -> dict:
    """Exercise read, confirm, nest, revision, postprocess and DXF write paths."""
    import ezdxf
    from shapely.geometry import Polygon

    from src.constraints import PROFILE_QUICK
    from src.contracts import SCHEMA_VERSION
    from src.drawing_profile import DrawingProfile, read_dxf_with_profile
    from src.job_context import JobContext
    from src.models import Part
    from src.nesting import ALGORITHM_VERSION
    from src.plugin_protocol import PLUGIN_VERSION
    from src.tool_handlers import build_tool_handlers
    from src.units import UnitSystem

    with tempfile.TemporaryDirectory(
        prefix="stonebot-release-selftest-",
        dir=str(work_dir) if work_dir is not None else None,
    ) as temporary:
        root = Path(temporary)
        source = root / "synthetic.dxf"
        doc = ezdxf.new("R2010")
        doc.layers.add("PANEL")
        doc.layers.add("NUM")
        model = doc.modelspace()
        for x, number in ((0.0, "T-1"), (500.0, "T-2")):
            model.add_lwpolyline(
                [
                    (x, 0),
                    (x + 400, 0),
                    (x + 400, 300),
                    (x, 300),
                ],
                close=True,
                dxfattribs={"layer": "PANEL"},
            )
            label = model.add_text(number, dxfattribs={"layer": "NUM"})
            label.set_placement((x + 200, 150))
        doc.saveas(source)

        profile = DrawingProfile(
            name="release_selftest",
            version="1.0.0",
            panel_layer="PANEL",
            number_layers=["NUM"],
            label_pattern=r"^T-\d+$",
            use_hatch=False,
            build_hierarchy=False,
            exclude_entity_types=[],
            exclude_linetypes=[],
        )
        recognized, _source_doc = read_dxf_with_profile(source, profile)
        if len(recognized) != 2:
            raise AssertionError(
                f"synthetic DXF read returned {len(recognized)} parts"
            )
        recognized_numbers = {
            part.get("original_number") or part.get("number")
            for part in recognized
        }
        if recognized_numbers != {"T-1", "T-2"}:
            raise AssertionError(
                f"synthetic DXF numbering changed: {recognized_numbers}"
            )

        parts: list[Part] = []
        for index, (width, height) in enumerate(
            ((400.0, 300.0), (300.0, 200.0)),
            start=1,
        ):
            polygon = Polygon(
                [(0, 0), (width, 0), (width, height), (0, height)]
            )
            parts.append(
                Part(
                    id=index,
                    number=f"T-{index}",
                    original_number=f"T-{index}",
                    polygon=polygon,
                    outer_polygon=polygon,
                )
            )

        context = JobContext(
            nesting_profile=PROFILE_QUICK,
            parts=parts,
            unit=UnitSystem.METRIC,
            output_dir=root / "out",
        )
        handlers = build_tool_handlers(context)
        handlers["confirm_numbering"]({"decision": "confirmed"})
        nested = handlers["nest_parts"](
            {
                "sheet_width": 1000,
                "sheet_height": 800,
                "budget": 0,
                "quick": True,
            }
        )
        if nested.get("total_parts") != 2:
            raise AssertionError("self-test nesting lost parts")
        if not context.nesting_revisions or not context.active_revision_id:
            raise AssertionError("self-test did not persist a nesting revision")
        handlers["postprocess"]({"result": {}})
        output = root / "selftest_nested.dxf"
        handlers["write_dxf"]({"path": str(output)})
        if not output.is_file() or output.stat().st_size == 0:
            raise AssertionError("self-test did not write a DXF")
        readback = ezdxf.readfile(output)
        if len(list(readback.modelspace())) == 0:
            raise AssertionError("self-test DXF readback is empty")
        json.dumps(context.snapshot(), ensure_ascii=False)

    return {
        "ok": True,
        "checks": [
            "dxf_read",
            "confirmed_drawing",
            "nesting",
            "nesting_revision",
            "postprocess",
            "dxf_write",
            "dxf_readback",
            "context_serialization",
        ],
        "versions": {
            "schema": SCHEMA_VERSION,
            "algorithm": ALGORITHM_VERSION,
            "plugin": PLUGIN_VERSION,
        },
    }


def staged_release_selftest(staged_root: str | Path) -> bool:
    """Run the staged release's own trusted selftest in an isolated cwd."""
    root = Path(staged_root).resolve()
    module = root / "src" / "release_selftest.py"
    if not module.is_file():
        return False
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(root)
    environment["PYTHONNOUSERSITE"] = "1"
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                "-m",
                "src.release_selftest",
            ],
            cwd=root,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="StoneBot release self-test")
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    try:
        payload = run_release_selftest(args.work_dir)
    except Exception as exc:  # noqa: BLE001 - machine-readable failure
        payload = {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
        }
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
