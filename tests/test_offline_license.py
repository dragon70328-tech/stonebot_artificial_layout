"""Offline device-bound licensing for the protected Windows package."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)

from src.local_runtime import LocalRuntimeLayout
from src.offline_license import (
    OfflineLicenseRequired,
    OfflineLicenseGuard,
    create_license_request,
    issue_offline_license,
    public_key_base64,
)


def _fake_protect(data: bytes) -> bytes:
    return b"test-protected:" + data[::-1]


def _fake_unprotect(data: bytes) -> bytes:
    prefix = b"test-protected:"
    if not data.startswith(prefix):
        raise ValueError("invalid protected secret")
    return data[len(prefix) :][::-1]


def _issued(tmp_path, *, not_before=None, expires_at=None):
    layout = LocalRuntimeLayout.resolve(tmp_path / "pc-a").ensure()
    request = create_license_request(
        layout,
        display_name="PC-A",
        protect_fn=_fake_protect,
        unprotect_fn=_fake_unprotect,
    )
    private_key = Ed25519PrivateKey.generate()
    token = issue_offline_license(
        request,
        private_key,
        key_id="test-key",
        not_before=not_before,
        expires_at=expires_at,
    )
    license_path = tmp_path / "license.json"
    license_path.write_text(token.model_dump_json(indent=2), encoding="utf-8")
    public_key_text = public_key_base64(private_key.public_key())
    return layout, public_key_text, license_path, token


def test_request_issue_import_and_tool_gate(tmp_path):
    layout, public_key, license_path, token = _issued(tmp_path)
    guard = OfflineLicenseGuard(
        layout,
        public_key,
        protect_fn=_fake_protect,
        unprotect_fn=_fake_unprotect,
    )
    assert guard.status().state == "missing"
    with pytest.raises(OfflineLicenseRequired):
        guard.require_tool_access("stonebot_analyze_drawing")
    guard.require_tool_access("stonebot_license_status")

    guard.import_license(license_path)
    status = guard.status()
    assert status.valid is True
    assert status.installation_id == token.installation_id
    guard.require_tool_access("stonebot_analyze_drawing")


def test_license_copy_to_another_installation_is_device_mismatch(tmp_path):
    _layout_a, public_key, license_path, _token = _issued(tmp_path)
    layout_b = LocalRuntimeLayout.resolve(tmp_path / "pc-b").ensure()
    guard_b = OfflineLicenseGuard(
        layout_b,
        public_key,
        protect_fn=_fake_protect,
        unprotect_fn=_fake_unprotect,
    )
    with pytest.raises(Exception, match="another installation"):
        guard_b.import_license(license_path)
    assert guard_b.status().state == "missing"


def test_expired_and_tampered_licenses_are_rejected(tmp_path):
    now = datetime.now(timezone.utc)
    expired_at = now - timedelta(seconds=1)
    layout, public_key, license_path, token = _issued(
        tmp_path,
        not_before=now - timedelta(days=1),
        expires_at=expired_at,
    )
    guard = OfflineLicenseGuard(
        layout,
        public_key,
        protect_fn=_fake_protect,
        unprotect_fn=_fake_unprotect,
    )
    with pytest.raises(Exception, match="expired"):
        guard.import_license(license_path)

    layout2, public_key2, license_path2, token2 = _issued(
        tmp_path / "second"
    )
    payload = token2.model_dump(mode="json")
    payload["account_id"] = "tampered"
    tampered = tmp_path / "second" / "tampered.json"
    tampered.write_text(__import__("json").dumps(payload), encoding="utf-8")
    guard2 = OfflineLicenseGuard(
        layout2,
        public_key2,
        protect_fn=_fake_protect,
        unprotect_fn=_fake_unprotect,
    )
    with pytest.raises(Exception, match="signature"):
        guard2.import_license(tampered)


def test_mcp_service_blocks_business_tools_until_license_import(tmp_path):
    from src.plugin_service import PluginJobService, StonebotProtocolError

    layout, public_key, license_path, _token = _issued(tmp_path)
    guard = OfflineLicenseGuard(
        layout,
        public_key,
        protect_fn=_fake_protect,
        unprotect_fn=_fake_unprotect,
    )
    service = PluginJobService(
        layout.data_dir,
        license_guard=guard,
    )
    with pytest.raises(StonebotProtocolError) as exc:
        service.authorize_tool("stonebot_analyze_drawing")
    assert exc.value.code == "OFFLINE_LICENSE_REQUIRED"
    service.authorize_tool("stonebot_license_status")
    imported = service.import_license({"license_path": str(license_path)})
    assert imported["ok"] is True
    service.authorize_tool("stonebot_analyze_drawing")
