from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.mcp_audit import MCPToolCallStore, audit_record
from src.plugin_service import StonebotProtocolError


def test_idempotency_record_replays_only_same_arguments(tmp_path: Path):
    store = MCPToolCallStore(tmp_path / "tenant")
    arguments = {"job_id": "job-1"}
    response = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"structuredContent": {"ok": True}},
    }

    started = store.begin(
        tool="stonebot_job_status",
        arguments=arguments,
        key="request-1",
    )
    assert started["status"] == "running"
    store.finish(
        tool="stonebot_job_status",
        arguments=arguments,
        key="request-1",
        response=response,
        status="ok",
    )

    replay = store.begin(
        tool="stonebot_job_status",
        arguments=arguments,
        key="request-1",
    )
    assert replay["status"] == "complete"
    assert replay["response"] == response

    with pytest.raises(StonebotProtocolError, match="不同工具参数"):
        store.begin(
            tool="stonebot_job_status",
            arguments={"job_id": "job-2"},
            key="request-1",
        )


def test_audit_is_append_only_and_does_not_store_raw_arguments(tmp_path: Path):
    store = MCPToolCallStore(tmp_path / "tenant")
    record = audit_record(
        tenant_id="alpha",
        session_id="session-1",
        request_id=7,
        tool="stonebot_analyze_drawing",
        arguments={"dxf_path": "C:/private/customer.dxf"},
        response={
            "jsonrpc": "2.0",
            "id": 7,
            "result": {"isError": False},
        },
        duration_ms=12.5,
        replayed=False,
    )

    store.append_audit(record)
    store.append_audit({**record, "replayed": True})

    lines = store.audit_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    payload = json.loads(lines[0])
    assert payload["tenant_id"] == "alpha"
    assert payload["tool"] == "stonebot_analyze_drawing"
    assert len(payload["arguments_sha256"]) == 64
    assert "customer.dxf" not in lines[0]
