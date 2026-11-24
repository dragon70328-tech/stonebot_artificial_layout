"""Post-activation Runtime health probing for release rollback."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from urllib.parse import urlparse
from urllib.request import Request, urlopen


@dataclass(frozen=True)
class ReleaseHealthResult:
    healthy: bool
    attempts: int
    expected_version: str
    observed_version: str | None = None
    error: str | None = None


def validate_health_url(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme == "https" and parsed.netloc:
        return value
    if (
        parsed.scheme == "http"
        and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    ):
        return value
    raise ValueError(
        "health URL must use HTTPS or loopback HTTP"
    )


def probe_release_health(
    url: str,
    expected_version: str,
    *,
    attempts: int = 10,
    interval_seconds: float = 1.0,
    timeout_seconds: float = 5.0,
) -> ReleaseHealthResult:
    url = validate_health_url(url)
    expected_version = str(expected_version or "").strip()
    if not expected_version:
        raise ValueError("expected release version is required")
    attempts = max(1, int(attempts))
    interval_seconds = max(0.0, float(interval_seconds))
    timeout_seconds = max(0.1, float(timeout_seconds))
    last_error: str | None = None
    observed_version: str | None = None
    for attempt in range(1, attempts + 1):
        try:
            request = Request(
                url,
                headers={"User-Agent": "StoneBot-HealthCheck"},
            )
            with urlopen(request, timeout=timeout_seconds) as response:
                validate_health_url(response.geturl())
                payload = json.loads(response.read(1024 * 1024).decode("utf-8"))
            observed_version = str(payload.get("version") or "") or None
            if payload.get("status") != "ok":
                raise ValueError("health status is not ok")
            if observed_version != expected_version:
                raise ValueError(
                    "running version does not match activated release: "
                    f"expected {expected_version}, observed {observed_version}"
                )
            return ReleaseHealthResult(
                healthy=True,
                attempts=attempt,
                expected_version=expected_version,
                observed_version=observed_version,
            )
        except Exception as exc:  # noqa: BLE001 - retry structured health
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < attempts:
                time.sleep(interval_seconds)
    return ReleaseHealthResult(
        healthy=False,
        attempts=attempts,
        expected_version=expected_version,
        observed_version=observed_version,
        error=last_error,
    )
