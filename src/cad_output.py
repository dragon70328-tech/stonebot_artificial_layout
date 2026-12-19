"""Versioned CAD output profiles pinned into nesting requests and NOTES."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CadOutputProfile:
    name: str
    dxf_version: str
    codepage: str
    encoding: str
    notes_font: str


CAD_OUTPUT_PROFILES: dict[str, CadOutputProfile] = {
    "r1_ac1027_utf8": CadOutputProfile(
        name="r1_ac1027_utf8",
        dxf_version="AC1027",
        codepage="ANSI_1252",
        encoding="utf-8",
        notes_font="simsun.ttc",
    ),
    "autocad2023_chinese": CadOutputProfile(
        name="autocad2023_chinese",
        dxf_version="AC1032",
        codepage="ANSI_1252",
        encoding="utf-8",
        notes_font="simhei.ttf",
    ),
}


def resolve_cad_output_profile(name: str | None) -> CadOutputProfile:
    selected = (name or "r1_ac1027_utf8").strip()
    try:
        return CAD_OUTPUT_PROFILES[selected]
    except KeyError as exc:
        raise ValueError(
            "unknown cad_output_profile: "
            f"{selected}; expected one of "
            + ", ".join(sorted(CAD_OUTPUT_PROFILES))
        ) from exc
