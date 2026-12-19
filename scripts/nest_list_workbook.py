"""Optimize or replay a configured workbook-list bridge nesting job."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.nesting_reproduction import (  # noqa: E402
    create_plan_from_workbook,
    load_workbook_nesting_config,
    reproduce_nesting_plan,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "按项目配置对工作簿清单执行多尺寸矩形桥切优化，"
            "或从固化板型方案逐字节回放。"
        )
    )
    parser.add_argument("--input", required=True, help="输入 .xlsx 工作簿")
    parser.add_argument("--output", required=True, help="输出排板 .dxf")
    parser.add_argument(
        "--config",
        help="工作簿排板配置 JSON；优化模式必填，回放模式使用方案快照",
    )
    parser.add_argument(
        "--plan-out",
        help="优化后保存板型方案的 JSON 路径",
    )
    parser.add_argument(
        "--replay-plan",
        help="载入已固化的板型方案做确定性回放，不重新运行优化器",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    input_path = Path(args.input)
    output_path = Path(args.output)

    if args.replay_plan:
        result = reproduce_nesting_plan(
            input_path,
            output_path,
            Path(args.replay_plan),
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if not args.config:
        raise SystemExit("优化模式必须提供 --config")
    config = load_workbook_nesting_config(Path(args.config))
    plan = create_plan_from_workbook(input_path, config)
    plan_path = (
        Path(args.plan_out)
        if args.plan_out
        else output_path.with_name(output_path.stem + "_plan.json")
    )
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(
        json.dumps(plan, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    result = reproduce_nesting_plan(input_path, output_path, plan_path)
    profile_id = str(
        config["output"].get("profile_id", "autocad2023_chinese")
    )
    plan["expected"]["outputs"][profile_id] = {
        "dxf_version": str(config["output"]["dxf_version"]),
        "encoding": str(config["output"].get("text_encoding", "utf-8")),
        "notes_font": str(config["output"].get("notes_font", "simhei.ttf")),
        "sha256": result["output_sha256"],
        "size_bytes": result["output_size_bytes"],
    }
    plan_path.write_text(
        json.dumps(plan, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    result["hash_matches_plan"] = True
    result["plan_out"] = str(plan_path)
    result["optimization"] = plan.get("optimization", {})
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
