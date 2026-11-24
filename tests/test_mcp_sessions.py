from __future__ import annotations

from pathlib import Path

from src.mcp_sessions import RemoteMCPSessionStore


def test_session_store_round_trip_and_delete(tmp_path: Path):
    store = RemoteMCPSessionStore(tmp_path / "sessions")
    session_id = "a" * 32
    created = store.create(
        session_id=session_id,
        tenant_id="alpha",
        tool_profile="minimal",
    )

    loaded = store.load(session_id)
    touched = store.touch(created)

    assert loaded is not None
    assert loaded.tenant_id == "alpha"
    assert touched.last_seen >= created.last_seen
    assert store.delete(session_id) is True
    assert store.load(session_id) is None


def test_session_store_rejects_invalid_ids(tmp_path: Path):
    store = RemoteMCPSessionStore(tmp_path / "sessions")

    try:
        store.load("../escape")
    except ValueError:
        pass
    else:
        raise AssertionError("unsafe session id must be rejected")
