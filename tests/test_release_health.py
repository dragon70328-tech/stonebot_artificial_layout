from __future__ import annotations

import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.verify_release_health import main as verify_release_health
from src.local_runtime import LocalRuntimeLayout
from src.release_health import probe_release_health, validate_health_url
from src.release_manifest import (
    build_release_manifest,
    public_key_base64,
)
from src.update_manager import UpdateInstaller


class _HealthHandler(BaseHTTPRequestHandler):
    version = "1.2.3"

    def do_GET(self):  # noqa: N802 - HTTP handler API
        body = json.dumps(
            {
                "status": "ok",
                "service": "stonebot-nesting-api",
                "version": self.version,
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002
        return


@pytest.fixture
def health_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/health"
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_probe_release_health_matches_activated_version(health_url):
    result = probe_release_health(
        health_url,
        "1.2.3",
        attempts=1,
        interval_seconds=0,
    )

    assert result.healthy is True
    assert result.observed_version == "1.2.3"


def test_probe_release_health_rejects_version_mismatch(health_url):
    result = probe_release_health(
        health_url,
        "1.2.4",
        attempts=1,
        interval_seconds=0,
    )

    assert result.healthy is False
    assert "does not match" in str(result.error)


def test_health_url_rejects_remote_plain_http():
    with pytest.raises(ValueError, match="HTTPS or loopback"):
        validate_health_url("http://example.com/health")


def _install_release(
    tmp_path: Path,
    installer: UpdateInstaller,
    private: Ed25519PrivateKey,
    version: str,
) -> None:
    release = tmp_path / f"release-{version}"
    release.mkdir()
    (release / "app.bin").write_bytes(version.encode())
    artifact = tmp_path / f"{version}.zip"
    with zipfile.ZipFile(artifact, "w") as archive:
        archive.write(release / "app.bin", "app.bin")
    manifest = build_release_manifest(
        release,
        artifact,
        product="stonebot",
        version=version,
        key_id="test-key",
    ).sign(private)
    installer.stage_release(manifest, artifact, private.public_key())
    installer.activate(manifest, private.public_key())


def test_failed_health_can_roll_back_and_requests_restart(tmp_path):
    layout = LocalRuntimeLayout.resolve(tmp_path / "runtime-root")
    installer = UpdateInstaller(layout)
    private = Ed25519PrivateKey.generate()
    key_file = tmp_path / "public-key.txt"
    key_file.write_text(
        public_key_base64(private.public_key()),
        encoding="utf-8",
    )
    _install_release(tmp_path, installer, private, "1.0.0")
    _install_release(tmp_path, installer, private, "1.1.0")

    exit_code = verify_release_health(
        [
            "--root",
            str(layout.root),
            "--health-url",
            "http://127.0.0.1:9/health",
            "--public-key-file",
            str(key_file),
            "--attempts",
            "1",
            "--interval",
            "0",
            "--timeout",
            "0.1",
            "--auto-rollback",
        ]
    )

    assert exit_code == 2
    assert installer.read_current()["active"]["version"] == "1.0.0"
    assert not layout.pending_health_path.exists()


def test_successful_health_clears_pending_marker(
    tmp_path,
    health_url,
    monkeypatch,
):
    monkeypatch.setattr(_HealthHandler, "version", "1.0.0")
    layout = LocalRuntimeLayout.resolve(tmp_path / "runtime-root")
    installer = UpdateInstaller(layout)
    private = Ed25519PrivateKey.generate()
    _install_release(tmp_path, installer, private, "1.0.0")
    assert layout.pending_health_path.is_file()

    exit_code = verify_release_health(
        [
            "--root",
            str(layout.root),
            "--health-url",
            health_url,
            "--attempts",
            "1",
            "--interval",
            "0",
        ]
    )

    assert exit_code == 0
    assert not layout.pending_health_path.exists()
