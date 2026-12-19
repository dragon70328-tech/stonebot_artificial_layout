"""Reproduce the pinned Qide Hospital SiteA bridge nesting DXF."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.nesting_reproduction import reproduce_nesting_plan


DEFAULT_PLAN = PROJECT_ROOT / "scripts" / "qide_sitea_reproduction_plan.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "按固化板型方案复现启德医院SiteA排板DXF，并校验输入与输出哈希。"
        )
    )
    parser.add_argument("--input", required=True, help="原始仁霸排板数据 .xlsx")
    parser.add_argument("--output", required=True, help="复现输出的 .dxf 路径")
    parser.add_argument(
        "--plan",
        default=str(DEFAULT_PLAN),
        help="固化复现方案 JSON（默认 scripts/qide_sitea_reproduction_plan.json）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = reproduce_nesting_plan(
        input_path=Path(args.input),
        output_path=Path(args.output),
        plan_path=Path(args.plan),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
