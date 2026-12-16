"""Strict drawing-profile resolution shared by CLI and audit entrypoints.

This keeps the existing validated-case-first behavior while blocking strong
fingerprint near-ties as ``ambiguous_profile``.  ``src/workflow.py`` still
owns the legacy helper for callers that have not migrated yet.
"""

from __future__ import annotations

from pathlib import Path

from src.case_library import load_case_profile, load_cases, match_case
from src.drawing_profile import (
    AmbiguousProfileError,
    ambiguous_profile_candidates,
    analyze_drawing,
    load_profiles,
    rank_profiles,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MIN_PROFILE_SCORE = 30.0
MIN_CASE_SCORE = 75.0


def resolve_drawing_profile(
    dxf_path: str,
    *,
    use_case_library: bool = True,
):
    """Resolve a drawing profile, raising on strong-fingerprint ambiguity."""
    try:
        fingerprint = analyze_drawing(dxf_path)
        profiles = load_profiles(PROJECT_ROOT / "drawing_profiles")
        if use_case_library:
            cases = load_cases(
                PROJECT_ROOT / "drawing_profiles" / "validated_cases"
            )
            case_match = match_case(
                fingerprint,
                cases,
                min_score=MIN_CASE_SCORE,
            )
            if case_match is not None:
                case, case_score = case_match
                profile = load_case_profile(case, profiles)
                if profile is not None:
                    print(
                        f"matched validated case: {case.case_id} "
                        f"(score={case_score:.1f}, profile={profile.name})"
                    )
                    return profile
        ranked = rank_profiles(fingerprint, profiles)
    except Exception:
        return None
    if not ranked:
        return None

    ambiguity = ambiguous_profile_candidates(fingerprint, ranked)
    if ambiguity is not None:
        raise ambiguity

    top_score = ranked[0][1]
    if top_score > 0 and len(ranked) > 1:
        tied = [
            candidate.name
            for candidate, candidate_score in ranked
            if abs(candidate_score - top_score) < 1e-9
        ]
        if len(tied) > 1:
            print(
                f"警告：画像匹配并列（{top_score:.1f} 分）："
                f"{', '.join(tied)}；按排序取第一个，"
                "建议用 --layers 指定图层或补充画像指纹"
            )
    profile, score = ranked[0]
    if score < MIN_PROFILE_SCORE:
        return None
    return profile


def format_ambiguous_profile_error(exc: AmbiguousProfileError) -> str:
    lines = [f"错误：{exc}"]
    for candidate in exc.candidates:
        lines.append(
            "  - "
            f"{candidate['profile']}: "
            f"score={candidate['score']:.1f}, "
            f"fingerprint={candidate['fingerprint_similarity']:.1f}"
        )
    lines.append(
        "请使用 --drawing-profile 明确指定画像，或补充画像指纹/图层规则。"
    )
    return "\n".join(lines)
