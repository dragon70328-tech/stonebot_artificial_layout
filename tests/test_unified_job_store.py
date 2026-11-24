from __future__ import annotations

from pathlib import Path

import ezdxf

from src.plugin_service import PluginJobService
from src.unified_job_store import UnifiedJobStore


def test_unified_job_store_lists_by_tenant(tmp_path: Path):
    store = UnifiedJobStore(tmp_path / "jobs.sqlite3")
    for job_id, tenant, source in (
        ("rest-1", "alpha", "rest"),
        ("mcp-1", "alpha", "mcp"),
        ("other-1", "beta", "rest"),
    ):
        store.upsert(
            job_id=job_id,
            tenant_id=tenant,
            project_id="project",
            source=source,
            stage="audited",
            completed=False,
            blocked=False,
            confirmation_required=True,
            updated_at="2026-11-24T00:00:00+00:00",
            state_path=tmp_path / job_id,
            manifest={"job_id": job_id, "tenant_id": tenant},
        )

    jobs = store.list_jobs("alpha")

    assert {item["job_id"] for item in jobs} == {"rest-1", "mcp-1"}
    assert {item["source"] for item in jobs} == {"rest", "mcp"}


def test_plugin_service_updates_unified_store(tmp_path: Path):
    source = tmp_path / "parts.dxf"
    doc = ezdxf.new("R2010")
    doc.layers.add("PANEL")
    doc.layers.add("NUM")
    model = doc.modelspace()
    for x, number in ((0.0, "P-1"), (500.0, "P-2")):
        model.add_lwpolyline(
            [(x, 0), (x + 400, 0), (x + 400, 300), (x, 300)],
            close=True,
            dxfattribs={"layer": "PANEL"},
        )
        label = model.add_text(number, dxfattribs={"layer": "NUM"})
        label.set_placement((x + 200, 150))
    doc.saveas(source)
    store = UnifiedJobStore(tmp_path / "jobs.sqlite3")
    service = PluginJobService(
        tmp_path / "mcp",
        unified_job_store=store,
    )

    analyzed = service.analyze_drawing(
        {
            "dxf_path": str(source),
            "tenant_id": "alpha",
            "project_id": "project",
        }
    )
    stored = store.get(analyzed["job_id"])

    assert stored is not None
    assert stored["source"] == "mcp"
    assert stored["tenant_id"] == "alpha"
    assert stored["stage"] == "audited"
