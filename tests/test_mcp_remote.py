from __future__ import annotations

from pathlib import Path

import pytest

from src.mcp_remote import TenantBoundPluginService
from src.plugin_service import StonebotProtocolError


class FakePluginService:
    def __init__(self, tenants: dict[str, str] | None = None):
        self.tenants = tenants or {}

    def job_tenant(self, job_id: str) -> str:
        return self.tenants.get(job_id, "acme")

    def analyze_drawing(self, args):
        return {"ok": True, "received": args}

    def generate_numbered_dxf(self, args):
        return {"ok": True, "received": args}

    def job_status(self, args):
        return {"ok": True, "received": args}

    def list_jobs(self, args):
        return {"ok": True, "received": args}

    def choose_output_directory(self, args):
        return {"ok": True, "received": args}

    def export_word_report(self, args):
        return {"ok": True, "received": args}

    def extract_spec_groups(self, args):
        return {"ok": True, "received": args}

    def export_capability_gap(self, args):
        return {"ok": True, "received": args}


def _scope(tmp_path: Path, tenants=None):
    tenant_root = tmp_path / "tenants" / "acme"
    service = FakePluginService(tenants)
    return TenantBoundPluginService(
        service,
        tenant_id="acme",
        tenant_root=tenant_root,
    )


def test_remote_scope_injects_tenant_and_accepts_tenant_input(tmp_path):
    scope = _scope(tmp_path)
    source = scope.tenant_root / "project" / "inputs" / "source.dxf"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"DXF")

    result = scope.analyze_drawing(
        {"dxf_path": "project/inputs/source.dxf"}
    )

    assert result["received"]["tenant_id"] == "acme"
    assert result["received"]["dxf_path"] == str(source.resolve())


def test_remote_scope_rejects_explicit_other_tenant(tmp_path):
    scope = _scope(tmp_path)

    with pytest.raises(StonebotProtocolError, match="不一致"):
        scope.analyze_drawing(
            {
                "dxf_path": "source.dxf",
                "tenant_id": "another-tenant",
            }
        )


def test_remote_scope_rejects_other_tenant_job(tmp_path):
    scope = _scope(tmp_path, {"job-other": "another-tenant"})

    with pytest.raises(StonebotProtocolError, match="不属于"):
        scope.job_status({"job_id": "job-other"})


def test_remote_scope_rejects_input_outside_tenant_root(tmp_path):
    scope = _scope(tmp_path)

    with pytest.raises(StonebotProtocolError, match="租户目录内"):
        scope.analyze_drawing({"dxf_path": str(tmp_path / "outside.dxf")})


def test_remote_scope_maps_output_to_tenant_controlled_root(tmp_path):
    scope = _scope(tmp_path)

    result = scope.export_word_report(
        {"job_id": "job-acme", "output_directory": "reports"}
    )

    assert (
        result["received"]["output_directory"]
        == "stonebot://remote-artifacts/reports"
    )


def test_remote_scope_rejects_output_outside_controlled_root(tmp_path):
    scope = _scope(tmp_path)

    with pytest.raises(StonebotProtocolError, match="受控输出目录"):
        scope.export_word_report(
            {
                "job_id": "job-acme",
                "output_directory": str(tmp_path / "outside"),
            }
        )


def test_remote_scope_binds_spec_group_output_path(tmp_path):
    scope = _scope(tmp_path)
    source = scope.tenant_root / "mcp_inputs" / "source.dxf"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"DXF")

    result = scope.extract_spec_groups(
        {
            "dxf_path": scope.remote_input_uri(source),
            "output_path": "selected/groups.dxf",
            "report_path": "selected/groups.json",
        }
    )

    assert result["received"]["dxf_path"] == scope.remote_input_uri(source)
    assert result["received"]["output_path"] == (
        "stonebot://remote-artifacts/selected/groups.dxf"
    )
    assert result["received"]["report_path"] == (
        "stonebot://remote-artifacts/selected/groups.json"
    )

    with pytest.raises(StonebotProtocolError, match="受控输出目录"):
        scope.extract_spec_groups(
            {
                "dxf_path": scope.remote_input_uri(source),
                "output_path": str(tmp_path / "outside.dxf"),
            }
        )


def test_remote_scope_binds_capability_gap_export_to_tenant(tmp_path):
    scope = _scope(tmp_path)

    result = scope.export_capability_gap(
        {
            "gap_id": "gap-123",
            "destination": "diagnostics/gap-123.zip",
        }
    )

    assert result["received"]["tenant_id"] == "acme"
    assert result["received"]["gap_id"] == "gap-123"
    assert result["received"]["destination"] == (
        "stonebot://remote-artifacts/diagnostics/gap-123.zip"
    )
    with pytest.raises(StonebotProtocolError, match="受控输出目录"):
        scope.export_capability_gap(
            {
                "gap_id": "gap-123",
                "destination": str(tmp_path / "outside.zip"),
            }
        )


def test_remote_scope_disables_server_directory_picker(tmp_path):
    scope = _scope(tmp_path)

    with pytest.raises(StonebotProtocolError, match="目录选择器"):
        scope.choose_output_directory({})


def test_remote_numbered_dxf_requires_tenant_output_directory(tmp_path):
    scope = _scope(tmp_path)
    source = scope.tenant_root / "mcp_inputs" / "source.dxf"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"DXF")

    with pytest.raises(StonebotProtocolError, match="目录选择器"):
        scope.generate_numbered_dxf(
            {"dxf_path": scope.remote_input_uri(source)}
        )

    result = scope.generate_numbered_dxf(
        {
            "dxf_path": scope.remote_input_uri(source),
            "output_directory": "numbered",
        }
    )
    assert result["received"]["tenant_id"] == "acme"
    assert result["received"]["dxf_path"] == scope.remote_input_uri(source)
    assert result["received"]["output_directory"] == (
        "stonebot://remote-artifacts/numbered"
    )


def test_remote_scope_injects_tenant_for_list_jobs(tmp_path):
    scope = _scope(tmp_path)

    result = scope.list_jobs({})

    assert result["received"]["tenant_id"] == "acme"


def test_remote_input_and_artifact_uris_round_trip(tmp_path):
    scope = _scope(tmp_path)
    source = scope.tenant_root / "mcp_inputs" / "digest" / "source.dxf"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"DXF")
    file_uri = scope.remote_input_uri(source)

    analyzed = scope.analyze_drawing({"dxf_path": file_uri})
    report_dir = scope.output_root / "reports"
    report_dir.mkdir(parents=True)
    exported = scope.export_word_report(
        {
            "job_id": "job-acme",
            "output_directory": scope.remote_artifact_uri(report_dir),
        }
    )

    assert analyzed["received"]["dxf_path"] == file_uri
    assert (
        exported["received"]["output_directory"]
        == "stonebot://remote-artifacts/reports"
    )
