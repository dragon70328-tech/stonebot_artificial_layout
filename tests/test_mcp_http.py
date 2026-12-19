from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import ezdxf
import pytest
from fastapi.testclient import TestClient

from src import http_api
from src.mcp_executor import RemoteToolExecutor
from src.mcp_sessions import RemoteMCPSessionStore


@pytest.fixture
def remote_client(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        http_api,
        "manager",
        http_api.JobManager(tmp_path / "api-jobs"),
    )
    monkeypatch.setenv(
        "STONEBOT_TENANT_API_KEYS",
        json.dumps(
            {
                "alpha": {
                    "key": "alpha-key",
                    "roles": ["operator"],
                },
                "beta": {
                    "key": "beta-key",
                    "roles": ["viewer"],
                },
            }
        ),
    )
    with TestClient(http_api.app) as client:
        yield client


def _headers(tenant: str = "alpha", profile: str = "minimal") -> dict[str, str]:
    key = "alpha-key" if tenant == "alpha" else "beta-key"
    return {
        "X-API-Key": key,
        "X-Tenant-ID": tenant,
        "X-StoneBot-Tool-Profile": profile,
    }


def _initialize(
    client: TestClient,
    tenant: str = "alpha",
    profile: str = "minimal",
) -> str:
    response = client.post(
        "/mcp",
        headers=_headers(tenant, profile),
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["protocolVersion"] == "2025-06-18"
    return response.headers["Mcp-Session-Id"]


def _mcp_call(
    client: TestClient,
    session_id: str,
    request_id: int,
    name: str,
    arguments: dict,
    tenant: str = "alpha",
    profile: str = "minimal",
) -> dict:
    response = client.post(
        "/mcp",
        headers={
            **_headers(tenant, profile),
            "Mcp-Session-Id": session_id,
        },
        json={
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {
                "name": name,
                "arguments": arguments,
            },
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()["result"]
    assert payload["isError"] is False, payload
    return payload["structuredContent"]


def test_remote_mcp_initializes_tenant_session(remote_client):
    session_id = _initialize(remote_client)
    response = remote_client.post(
        "/mcp",
        headers={
            **_headers(),
            "Mcp-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-06-18",
        },
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {},
        },
    )

    assert response.status_code == 200
    tools = response.json()["result"]["tools"]
    assert len(tools) == 18
    assert any(
        tool["name"] == "stonebot_advance_until_gate"
        for tool in tools
    )


def test_remote_mcp_requires_initialize_and_authentication(remote_client):
    response = remote_client.post(
        "/mcp",
        headers=_headers(),
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/list",
            "params": {},
        },
    )
    assert response.status_code == 400

    unauthorized = remote_client.post(
        "/mcp",
        headers={
            "X-API-Key": "wrong",
            "X-Tenant-ID": "alpha",
        },
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": {},
        },
    )
    assert unauthorized.status_code == 401


def test_remote_mcp_session_cannot_cross_tenant(remote_client):
    session_id = _initialize(remote_client, "alpha")

    response = remote_client.post(
        "/mcp",
        headers={
            **_headers("beta"),
            "Mcp-Session-Id": session_id,
        },
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/list",
            "params": {},
        },
    )

    assert response.status_code == 403


def test_remote_mcp_mutating_tool_requires_operator(remote_client):
    session_id = _initialize(remote_client, "beta")

    response = remote_client.post(
        "/mcp",
        headers={
            **_headers("beta"),
            "Mcp-Session-Id": session_id,
        },
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "stonebot_configure_nesting",
                "arguments": {
                    "job_id": "job-1",
                    "width_mm": 3200,
                    "height_mm": 1600,
                },
            },
        },
    )

    assert response.status_code == 403
    assert "operator" in response.json()["detail"]


def test_remote_mcp_rejects_tenant_and_path_escape(remote_client, tmp_path):
    session_id = _initialize(remote_client)
    headers = {
        **_headers(),
        "Mcp-Session-Id": session_id,
    }

    tenant_escape = remote_client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "stonebot_analyze_drawing",
                "arguments": {
                    "dxf_path": "input.dxf",
                    "tenant_id": "beta",
                },
            },
        },
    )
    assert tenant_escape.json()["result"]["isError"] is True
    assert (
        tenant_escape.json()["result"]["structuredContent"]["error"]["code"]
        == "TENANT_MISMATCH"
    )

    path_escape = remote_client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "stonebot_analyze_drawing",
                "arguments": {
                    "dxf_path": str(tmp_path / "outside.dxf"),
                },
            },
        },
    )
    assert path_escape.json()["result"]["isError"] is True
    assert (
        path_escape.json()["result"]["structuredContent"]["error"]["code"]
        == "PATH_OUTSIDE_TENANT"
    )


def test_remote_mcp_disables_server_directory_picker(remote_client):
    session_id = _initialize(remote_client)
    response = remote_client.post(
        "/mcp",
        headers={
            **_headers(),
            "Mcp-Session-Id": session_id,
        },
        json={
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "stonebot_choose_output_directory",
                "arguments": {},
            },
        },
    )

    assert response.json()["result"]["isError"] is True
    assert (
        response.json()["result"]["structuredContent"]["error"]["code"]
        == "REMOTE_PICKER_UNAVAILABLE"
    )


def test_remote_mcp_session_delete(remote_client):
    session_id = _initialize(remote_client)
    response = remote_client.delete(
        "/mcp",
        headers={
            **_headers(),
            "Mcp-Session-Id": session_id,
        },
    )

    assert response.status_code == 204


def test_remote_mcp_session_survives_store_reopen(remote_client):
    session_id = _initialize(remote_client)
    session_path = (
        http_api.manager.root / "mcp_sessions" / f"{session_id}.json"
    )

    assert session_path.is_file()
    reopened = RemoteMCPSessionStore(http_api.manager.root / "mcp_sessions")
    session = reopened.load(session_id)
    assert session is not None
    assert session.tenant_id == "alpha"
    assert session.tool_profile == "minimal"

    response = remote_client.post(
        "/mcp",
        headers={
            **_headers(),
            "Mcp-Session-Id": session_id,
        },
        json={
            "jsonrpc": "2.0",
            "id": 30,
            "method": "tools/list",
            "params": {},
        },
    )
    assert response.status_code == 200


def test_remote_mcp_artifacts_are_tenant_isolated(remote_client):
    root = http_api._remote_output_root("alpha")
    root.mkdir(parents=True, exist_ok=True)
    artifact = root / "delivery" / "nested.dxf"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"DXF delivery")

    listed = remote_client.get("/mcp/artifacts", headers=_headers())
    downloaded = remote_client.get(
        "/mcp/artifacts/delivery/nested.dxf",
        headers=_headers(),
    )
    other_tenant = remote_client.get(
        "/mcp/artifacts/delivery/nested.dxf",
        headers=_headers("beta"),
    )

    assert listed.status_code == 200
    assert listed.json()["files"][0]["path"] == "delivery/nested.dxf"
    assert downloaded.status_code == 200
    assert downloaded.content == b"DXF delivery"
    assert other_tenant.status_code == 404


def test_remote_mcp_idempotency_replays_and_audits(remote_client):
    session_id = _initialize(remote_client)
    request = {
        "jsonrpc": "2.0",
        "id": 8,
        "method": "tools/call",
        "params": {
            "name": "stonebot_get_agent_contract",
            "arguments": {"profile": "minimal"},
            "_meta": {
                "stonebot/idempotencyKey": "list-jobs-once",
            },
        },
    }
    first = remote_client.post(
        "/mcp",
        headers={
            **_headers(),
            "Mcp-Session-Id": session_id,
        },
        json=request,
    )
    second = remote_client.post(
        "/mcp",
        headers={
            **_headers(),
            "Mcp-Session-Id": session_id,
        },
        json=request,
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["result"]["isError"] is False, first.text
    assert (
        first.json()["result"]["structuredContent"]
        == second.json()["result"]["structuredContent"]
    )
    assert second.json()["result"]["_meta"]["stonebot/replayed"] is True

    audit_path = (
        http_api._remote_tenant_root("alpha")
        / "mcp_audit"
        / "tool_calls.jsonl"
    )
    records = [
        json.loads(line)
        for line in audit_path.read_text(encoding="utf-8").splitlines()
    ]
    assert len(records) == 2
    assert records[0]["replayed"] is False
    assert records[1]["replayed"] is True


def test_remote_mcp_input_upload_returns_tenant_uri(remote_client, tmp_path):
    source = tmp_path / "input.dxf"
    doc = ezdxf.new("R2010")
    doc.modelspace().add_lwpolyline(
        [(0, 0), (100, 0), (100, 50), (0, 50)],
        close=True,
    )
    doc.saveas(source)

    response = remote_client.post(
        "/mcp/inputs/input.dxf",
        headers=_headers(),
        content=source.read_bytes(),
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["file_uri"].startswith("stonebot://remote-input/")
    assert "dxf_path" not in payload


def test_spec_group_preview_and_artifact_are_shared_over_remote_mcp(
    remote_client, tmp_path
):
    source = tmp_path / "spec_groups.dxf"
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    msp.add_lwpolyline(
        [(0, 0), (3000, 0), (3000, 2000), (0, 2000)],
        close=True,
    )
    msp.add_lwpolyline(
        [(100, 500), (500, 500), (500, 800), (100, 800)],
        close=True,
    )
    msp.add_lwpolyline(
        [(600, 500), (1000, 500), (1000, 800), (600, 800)],
        close=True,
    )
    msp.add_text("LH+BUH", dxfattribs={"insert": (100, 100)})
    msp.add_text("材料：ST-1", dxfattribs={"insert": (120, 100)})
    doc.saveas(source)

    uploaded = remote_client.post(
        "/mcp/inputs/spec_groups.dxf",
        headers=_headers(profile="full"),
        content=source.read_bytes(),
    )
    assert uploaded.status_code == 201
    dxf_uri = uploaded.json()["file_uri"]
    session_id = _initialize(remote_client, profile="full")
    preview_args = {
        "dxf_path": dxf_uri,
        "spec_code": "LH+BUH",
        "materials": ["ST-1"],
        "min_geometry_per_group": 2,
        "preview_only": True,
    }

    preview = _mcp_call(
        remote_client,
        session_id,
        50,
        "stonebot_extract_spec_groups",
        preview_args,
        profile="full",
    )
    assert preview["summary"]["groups"] == 1
    assert preview["summary"]["panel_geometries"] == 2
    assert preview["preview_digest"]

    written = _mcp_call(
        remote_client,
        session_id,
        51,
        "stonebot_extract_spec_groups",
        {
            **preview_args,
            "preview_only": False,
            "confirmed_preview_digest": preview["preview_digest"],
            "output_path": "stonebot://remote-artifacts/selected/groups.dxf",
        },
        profile="full",
    )
    assert written["readback_verified"] is True
    assert written["output"] == (
        "stonebot://remote-artifacts/selected/groups.dxf"
    )
    output_file = (
        tmp_path
        / "api-jobs"
        / "tenants"
        / "alpha"
        / "mcp_outputs"
        / "selected"
        / "groups.dxf"
    )
    assert output_file.is_file()


def test_remote_mcp_cancel_notification_targets_running_call(
    remote_client,
    monkeypatch,
):
    session_id = _initialize(remote_client)
    observed = {}

    def cancel(**kwargs):
        observed.update(kwargs)
        return True

    monkeypatch.setattr(http_api._REMOTE_MCP_EXECUTOR, "cancel", cancel)
    response = remote_client.post(
        "/mcp",
        headers={
            **_headers(),
            "Mcp-Session-Id": session_id,
        },
        json={
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {
                "requestId": "request-7",
                "reason": "user changed their mind",
            },
        },
    )

    assert response.status_code == 202
    assert observed == {
        "tenant_id": "alpha",
        "session_id": session_id,
        "request_id": "request-7",
        "reason": "user changed their mind",
    }


def test_remote_mcp_progress_returns_sse_notifications(remote_client):
    session_id = _initialize(remote_client)
    response = remote_client.post(
        "/mcp",
        headers={
            **_headers(),
            "Mcp-Session-Id": session_id,
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": "progress-1",
            "method": "tools/call",
            "params": {
                "name": "stonebot_get_agent_contract",
                "arguments": {"profile": "minimal"},
                "_meta": {
                    "progressToken": "progress-token-1",
                },
            },
        },
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "notifications/progress" in response.text
    assert '"progressToken":"progress-token-1"' in response.text
    assert '"id":"progress-1"' in response.text


def test_remote_mcp_cancel_terminates_process(
    remote_client,
    tmp_path,
    monkeypatch,
):
    project = tmp_path / "project"
    scripts = project / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "remote_mcp_worker.py").write_text(
        "import time\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    executor = RemoteToolExecutor(project)
    monkeypatch.setattr(http_api, "_REMOTE_MCP_EXECUTOR", executor)
    session_id = _initialize(remote_client)
    request = {
        "jsonrpc": "2.0",
        "id": "cancel-request",
        "method": "tools/call",
        "params": {
            "name": "stonebot_configure_nesting",
            "arguments": {
                "job_id": "job-1",
                "width_mm": 3200,
                "height_mm": 1600,
            },
        },
    }

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            remote_client.post,
            "/mcp",
            headers={
                **_headers(),
                "Mcp-Session-Id": session_id,
            },
            json=request,
        )
        deadline = time.monotonic() + 5
        while not executor._calls and time.monotonic() < deadline:
            time.sleep(0.05)
        assert executor._calls
        cancelled = remote_client.post(
            "/mcp",
            headers={
                **_headers(),
                "Mcp-Session-Id": session_id,
            },
            json={
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {
                    "requestId": "cancel-request",
                    "reason": "test cancel",
                },
            },
        )
        response = future.result(timeout=10)

    assert cancelled.status_code == 202
    payload = response.json()
    assert payload["result"]["isError"] is True
    assert (
        payload["result"]["structuredContent"]["error"]["code"]
        == "CALL_CANCELLED"
    )


def test_rest_jobs_control_plane_lists_and_controls_mcp_jobs(
    remote_client,
    tmp_path,
):
    source = tmp_path / "control-plane.dxf"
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

    rest_runtime = http_api.manager.create(
        http_api.JobCreateRequest(
            dxf_path=str(source),
            tenant_id="alpha",
            project_id="rest-control-plane",
            width_mm=1000,
            height_mm=800,
                thickness_mm=20,
                process="bridge",
                kerf_mm=5,
                rotation_degrees=[0, 90],
                free_rotation=False,
                oversize_width_mm=0,
                oversize_height_mm=0,
                usable_includes_oversize=False,
                circular_saw_enabled=False,
            profile="quick",
        ),
        run_in_background=False,
    )

    uploaded = remote_client.post(
        "/mcp/inputs/control-plane.dxf",
        headers=_headers(),
        content=source.read_bytes(),
    )
    dxf_uri = uploaded.json()["file_uri"]
    session_id = _initialize(remote_client)
    mcp_job = _mcp_call(
        remote_client,
        session_id,
        40,
        "stonebot_analyze_drawing",
        {"dxf_path": dxf_uri, "project_id": "mcp-control-plane"},
    )
    _mcp_call(
        remote_client,
        session_id,
        41,
        "stonebot_configure_nesting",
        {
            "job_id": mcp_job["job_id"],
            "width_mm": 1000,
            "height_mm": 800,
            "thickness_mm": 20,
            "process": "bridge",
            "kerf_mm": 3,
            "rotation_degrees": [0, 90, 180, 270],
            "free_rotation": False,
            "oversize_width_mm": 0,
            "oversize_height_mm": 0,
            "usable_includes_oversize": False,
            "circular_saw_enabled": False,
            "quick": True,
        },
    )

    listed = remote_client.get("/jobs", headers=_headers())
    jobs = {item["job_id"]: item for item in listed.json()["jobs"]}
    assert jobs[rest_runtime.session_id]["source"] == "rest"
    assert jobs[mcp_job["job_id"]]["source"] == "mcp"

    confirmed = remote_client.post(
        f"/jobs/{mcp_job['job_id']}/confirm",
        headers=_headers(),
        json={"decision": "confirm"},
    )
    assert confirmed.status_code == 202
    assert confirmed.json()["stage"] == "nested_reported"

    status = remote_client.get(
        f"/jobs/{mcp_job['job_id']}",
        headers=_headers(),
    )
    assert status.status_code == 200
    assert status.json()["source"] == "mcp"

    cancelled = remote_client.post(
        f"/jobs/{mcp_job['job_id']}/cancel",
        headers=_headers(),
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["stage"] == "cancelled"
