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

    def job_status(self, args):
        return {"ok": True, "received": args}

    def list_jobs(self, args):
        return {"ok": True, "received": args}

    def choose_output_directory(self, args):
        return {"ok": True, "received": args}

    def export_word_report(self, args):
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

    expected = (scope.output_root / "reports").resolve()
    assert result["received"]["output_directory"] == str(expected)


def test_remote_scope_rejects_output_outside_controlled_root(tmp_path):
    scope = _scope(tmp_path)

    with pytest.raises(StonebotProtocolError, match="受控输出目录"):
        scope.export_word_report(
            {
                "job_id": "job-acme",
                "output_directory": str(tmp_path / "outside"),
            }
        )


def test_remote_scope_disables_server_directory_picker(tmp_path):
    scope = _scope(tmp_path)

    with pytest.raises(StonebotProtocolError, match="目录选择器"):
        scope.choose_output_directory({})


def test_remote_scope_injects_tenant_for_list_jobs(tmp_path):
    scope = _scope(tmp_path)

    result = scope.list_jobs({})

    assert result["received"]["tenant_id"] == "acme"
