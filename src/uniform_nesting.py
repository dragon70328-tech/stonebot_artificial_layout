"""Exact-sheet-count balancing for an already legal nesting result."""

from __future__ import annotations

from src.models import NestingResult, Sheet
from src.nesting_policy import resolve_rule, result_compactness
from src.rule_contracts import RuleVersion


class FixedSheetCountError(RuntimeError):
    """The requested non-empty sheet count cannot be formed legally."""


def balance_nesting_result(
    result: NestingResult,
    target_sheet_count: int,
    *,
    rule: RuleVersion | None = None,
) -> NestingResult:
    """Split legal sheets into an exact, more uniform number of sheets.

    Subsets keep their already placed part geometry, so bounds, overlaps,
    rotation and process constraints remain untouched.  This operation never
    adds a sheet when the minimum legal count already exceeds the target.
    """
    active_rule = resolve_rule(rule)
    if target_sheet_count < 1:
        raise FixedSheetCountError("target_sheet_count must be positive")
    groups = [(sheet, list(sheet.parts)) for sheet in result.sheets]
    total_parts = sum(len(parts) for _source, parts in groups)
    if len(groups) > target_sheet_count:
        raise FixedSheetCountError(
            "固定板数不可满足：最少需要 "
            f"{len(groups)} 张，目标只有 {target_sheet_count} 张。"
        )
    if target_sheet_count > total_parts:
        raise FixedSheetCountError(
            "固定板数不可满足：目标 "
            f"{target_sheet_count} 张超过零件数 {total_parts}，会产生空板。"
        )
    def materialize(candidate: list[tuple[Sheet, list]]) -> NestingResult:
        sheets = [
            Sheet(
                index=index,
                width=source.width,
                height=source.height,
                thickness=source.thickness,
                parts=list(parts),
                remaining_area=(
                    source.width * source.height
                    - sum(part.area for part in parts)
                ),
            )
            for index, (source, parts) in enumerate(candidate, start=1)
        ]
        total_sheet_area = sum(sheet.total_area for sheet in sheets)
        return NestingResult(
            sheets=sheets,
            unit=result.unit,
            total_parts=sum(len(sheet.parts) for sheet in sheets),
            total_sheets=len(sheets),
            total_part_area=sum(part.area for sheet in sheets for part in sheet.parts),
            total_sheet_area=total_sheet_area,
        )

    def objective(candidate: list[tuple[Sheet, list]]) -> tuple:
        utilizations = [
            sum(float(part.area) for part in parts) / float(source.total_area)
            for source, parts in candidate
        ]
        counts = [len(parts) for _source, parts in candidate]
        candidate_result = materialize(candidate)
        return (
            round(max(utilizations) - min(utilizations), 12),
            max(counts) - min(counts),
            round(result_compactness(candidate_result), 12),
            tuple(
                sorted(str(part.number) for part in parts)
                for _source, parts in candidate
            ),
        )

    while len(groups) < target_sheet_count:
        best_candidate: list[list] | None = None
        best_key: tuple | None = None
        for index, (source, group) in enumerate(groups):
            if len(group) < 2:
                continue
            partitions: list[list] = []
            if len(group) <= 12:
                size = len(group)
                for mask in range(1, (1 << size) - 1):
                    left = [
                        group[pos] for pos in range(size) if mask & (1 << pos)
                    ]
                    right = [
                        group[pos]
                        for pos in range(size)
                        if not mask & (1 << pos)
                    ]
                    if left[0] is not group[0]:
                        partitions.append([left, right])
            else:
                ordered = sorted(
                    group,
                    key=lambda part: (-float(part.area), str(part.number)),
                )
                partitions.append([[ordered[0]], ordered[1:]])
                half = len(ordered) // 2
                partitions.append([ordered[:half], ordered[half:]])
            for split in partitions:
                if not split[0] or not split[1]:
                    continue
                candidate = [
                    *groups[:index],
                    (source, list(split[0])),
                    (source, list(split[1])),
                    *groups[index + 1 :],
                ]
                key = objective(candidate)
                if best_key is None or key < best_key:
                    best_key = key
                    best_candidate = candidate
        if best_candidate is None:
            raise FixedSheetCountError(
                f"无法把排板结果均匀拆分为 {target_sheet_count} 张非空大板。"
            )
        groups = best_candidate
    return materialize(groups)
