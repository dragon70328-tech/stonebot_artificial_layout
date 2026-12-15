"""Compatibility checks for the ``drawing_profile`` -> ``drawing_audit`` split."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import src.drawing_audit as drawing_audit
import src.drawing_profile as drawing_profile

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_drawing_profile_keeps_legacy_audit_reexports():
    assert drawing_profile.audit_drawing is drawing_audit.audit_drawing
    assert drawing_profile.write_audit_json is drawing_audit.write_audit_json
    assert drawing_profile.write_audit_dxf is drawing_audit.write_audit_dxf
    assert (
        drawing_profile.curve_fidelity_issues
        is drawing_audit.curve_fidelity_issues
    )
    assert "audit_drawing" in dir(drawing_profile)


def test_drawing_audit_can_be_imported_before_drawing_profile():
    code = (
        "import src.drawing_audit; "
        "import src.drawing_profile; "
        "assert src.drawing_profile.audit_drawing "
        "is src.drawing_audit.audit_drawing"
    )
    completed = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert completed.returncode == 0, completed.stderr
