"""Offline, device-bound licensing for protected Windows packages.

The private signing key never enters a client bundle.  Target installations
generate a request containing an installation id derived from a DPAPI-protected
secret and a machine fingerprint; the vendor returns a signed JSON entitlement.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.local_runtime import LocalRuntimeLayout
from src.secure_storage import protect_secret, unprotect_secret


SecretProtector = Callable[[bytes], bytes]


OFFLINE_PRODUCT = "stonebot-windows-x64-offline"


class OfflineLicenseError(RuntimeError):
    code = "OFFLINE_LICENSE_ERROR"


class OfflineLicenseRequired(OfflineLicenseError):
    code = "OFFLINE_LICENSE_REQUIRED"

    def __init__(self, status: "OfflineLicenseStatus") -> None:
        super().__init__(status.reason or "offline license is not active")
        self.status = status


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _canonical_json(payload: Any) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temp, path)


def public_key_from_base64(value: str) -> Ed25519PublicKey:
    raw = base64.b64decode(value.strip(), validate=True)
    return Ed25519PublicKey.from_public_bytes(raw)


def public_key_base64(key: Ed25519PublicKey) -> str:
    raw = key.public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    return base64.b64encode(raw).decode("ascii")


def private_key_from_base64(value: str) -> Ed25519PrivateKey:
    raw = base64.b64decode(value.strip(), validate=True)
    return Ed25519PrivateKey.from_private_bytes(raw)


def private_key_base64(key: Ed25519PrivateKey) -> str:
    raw = key.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    return base64.b64encode(raw).decode("ascii")


def current_machine_fingerprint() -> str:
    """Return a stable, non-reversible machine binding value."""
    override = os.environ.get("STONEBOT_DEVICE_FINGERPRINT", "").strip()
    if override:
        source = override
    elif os.name == "nt":
        machine_guid = ""
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
            ) as key:
                machine_guid = str(
                    winreg.QueryValueEx(key, "MachineGuid")[0]
                )
        except Exception:
            machine_guid = ""
        source = "|".join(
            (
                machine_guid,
                str(os.environ.get("SystemDrive", "C:")),
                platform.machine(),
            )
        )
    else:
        source = "|".join((platform.node(), platform.machine()))
    return hashlib.sha256(
        ("stonebot-offline-device-v1|" + source).encode("utf-8")
    ).hexdigest()


class OfflineDeviceIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    product: Literal["stonebot-windows-x64-offline"] = OFFLINE_PRODUCT
    installation_id: str
    protected_secret: str
    machine_fingerprint: str
    display_name: str | None = None
    created_at: datetime = Field(default_factory=_utc_now)


class OfflineLicenseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    product: Literal["stonebot-windows-x64-offline"] = OFFLINE_PRODUCT
    installation_id: str
    machine_fingerprint: str
    display_name: str | None = None
    requested_at: datetime = Field(default_factory=_utc_now)


class OfflineLicense(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    product: Literal["stonebot-windows-x64-offline"] = OFFLINE_PRODUCT
    installation_id: str
    account_id: str = "stonebot-owner"
    plan: Literal["perpetual", "subscription"] = "perpetual"
    features: list[str] = Field(default_factory=lambda: ["all_features"])
    issued_at: datetime = Field(default_factory=_utc_now)
    not_before: datetime = Field(default_factory=_utc_now)
    expires_at: datetime | None = None
    license_id: str
    nonce: str
    key_id: str
    signature_algorithm: Literal["ed25519"] = "ed25519"
    signature: str | None = None

    @model_validator(mode="after")
    def validate_times(self) -> "OfflineLicense":
        if self.plan == "subscription" and self.expires_at is None:
            raise ValueError("subscription license requires expires_at")
        if self.expires_at is not None and self.expires_at < self.not_before:
            raise ValueError("expires_at cannot be before not_before")
        return self

    def signing_payload(self) -> bytes:
        return _canonical_json(
            self.model_dump(
                mode="json",
                exclude={"signature"},
                exclude_none=True,
            )
        )

    def sign(self, private_key: Ed25519PrivateKey) -> "OfflineLicense":
        self.signature = base64.b64encode(
            private_key.sign(self.signing_payload())
        ).decode("ascii")
        return self


class OfflineLicenseStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: Literal[
        "active",
        "missing",
        "invalid",
        "device_mismatch",
        "not_yet_valid",
        "expired",
        "disabled",
    ]
    valid: bool
    production_allowed: bool
    reason: str | None = None
    installation_id: str | None = None
    product: str | None = None
    plan: str | None = None
    expires_at: datetime | None = None
    license_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class OfflineDeviceStore:
    def __init__(
        self,
        layout: LocalRuntimeLayout,
        *,
        protect_fn: SecretProtector = protect_secret,
        unprotect_fn: SecretProtector = unprotect_secret,
    ) -> None:
        self.layout = layout
        self.path = layout.root / "data" / "license" / "offline-device.json"
        self._protect = protect_fn
        self._unprotect = unprotect_fn

    def load_or_create(self, *, display_name: str | None = None) -> OfflineDeviceIdentity:
        fingerprint = current_machine_fingerprint()
        if self.path.exists():
            try:
                identity = OfflineDeviceIdentity.model_validate_json(
                    self.path.read_text(encoding="utf-8")
                )
                if identity.machine_fingerprint != fingerprint:
                    raise OfflineLicenseError(
                        "device identity belongs to another machine"
                    )
                secret = self._unprotect(
                    base64.b64decode(identity.protected_secret)
                )
                expected_id = self._installation_id(secret, fingerprint)
                if expected_id != identity.installation_id:
                    raise OfflineLicenseError("device identity validation failed")
                return identity
            except OfflineLicenseError:
                raise
            except Exception as exc:
                raise OfflineLicenseError(
                    f"device identity is invalid: {exc}"
                ) from exc
        secret = os.urandom(32)
        protected = self._protect(secret)
        identity = OfflineDeviceIdentity(
            installation_id=self._installation_id(secret, fingerprint),
            protected_secret=base64.b64encode(protected).decode("ascii"),
            machine_fingerprint=fingerprint,
            display_name=display_name,
            created_at=_utc_now(),
        )
        _atomic_write(self.path, identity.model_dump(mode="json"))
        return identity

    @staticmethod
    def _installation_id(secret: bytes, fingerprint: str) -> str:
        digest = hashlib.sha256(
            OFFLINE_PRODUCT.encode("utf-8")
            + b"|"
            + secret
            + b"|"
            + fingerprint.encode("ascii")
        ).hexdigest()
        return "sb-" + digest[:32]


def create_license_request(
    layout: LocalRuntimeLayout,
    *,
    display_name: str | None = None,
    protect_fn: SecretProtector = protect_secret,
    unprotect_fn: SecretProtector = unprotect_secret,
) -> OfflineLicenseRequest:
    layout.ensure()
    identity = OfflineDeviceStore(
        layout,
        protect_fn=protect_fn,
        unprotect_fn=unprotect_fn,
    ).load_or_create(
        display_name=display_name
    )
    return OfflineLicenseRequest(
        installation_id=identity.installation_id,
        machine_fingerprint=identity.machine_fingerprint,
        display_name=display_name or identity.display_name,
        requested_at=_utc_now(),
    )


def issue_offline_license(
    request: OfflineLicenseRequest | dict[str, Any],
    private_key: Ed25519PrivateKey,
    *,
    key_id: str,
    account_id: str = "stonebot-owner",
    plan: Literal["perpetual", "subscription"] = "perpetual",
    expires_at: datetime | None = None,
    not_before: datetime | None = None,
    features: list[str] | None = None,
) -> OfflineLicense:
    request_model = (
        request
        if isinstance(request, OfflineLicenseRequest)
        else OfflineLicenseRequest.model_validate(request)
    )
    now = _utc_now()
    token = OfflineLicense(
        installation_id=request_model.installation_id,
        account_id=account_id,
        plan=plan,
        features=list(features or ["all_features"]),
        issued_at=now,
        not_before=not_before or now,
        expires_at=expires_at,
        license_id="lic-" + uuid.uuid4().hex[:24],
        nonce=uuid.uuid4().hex,
        key_id=key_id,
    )
    return token.sign(private_key)


def verify_offline_license(
    token: OfflineLicense,
    public_key: Ed25519PublicKey,
    *,
    expected_installation_id: str,
    expected_product: str = OFFLINE_PRODUCT,
    now: datetime | None = None,
) -> OfflineLicenseStatus:
    base = {
        "installation_id": expected_installation_id,
        "product": token.product,
        "plan": token.plan,
        "expires_at": token.expires_at,
        "license_id": token.license_id,
    }
    if token.product != expected_product:
        return OfflineLicenseStatus(
            state="invalid",
            valid=False,
            production_allowed=False,
            reason="license was issued for another product",
            **base,
        )
    if token.installation_id != expected_installation_id:
        return OfflineLicenseStatus(
            state="device_mismatch",
            valid=False,
            production_allowed=False,
            reason="license is bound to another installation",
            **base,
        )
    if not token.signature:
        return OfflineLicenseStatus(
            state="invalid",
            valid=False,
            production_allowed=False,
            reason="license is not signed",
            **base,
        )
    try:
        public_key.verify(
            base64.b64decode(token.signature, validate=True),
            token.signing_payload(),
        )
    except (ValueError, InvalidSignature):
        return OfflineLicenseStatus(
            state="invalid",
            valid=False,
            production_allowed=False,
            reason="license signature verification failed",
            **base,
        )
    current = now or _utc_now()
    if current < token.not_before:
        return OfflineLicenseStatus(
            state="not_yet_valid",
            valid=False,
            production_allowed=False,
            reason="license is not active yet",
            **base,
        )
    if token.expires_at is not None and current > token.expires_at:
        return OfflineLicenseStatus(
            state="expired",
            valid=False,
            production_allowed=False,
            reason="license has expired",
            **base,
        )
    return OfflineLicenseStatus(
        state="active",
        valid=True,
        production_allowed=True,
        **base,
    )


class OfflineLicenseGuard:
    """Local license guard shared by MCP tools and final delivery."""

    def __init__(
        self,
        layout: LocalRuntimeLayout,
        public_key_text: str,
        *,
        display_name: str | None = None,
        clock=None,
        allowed_tools: set[str] | None = None,
        protect_fn: SecretProtector = protect_secret,
        unprotect_fn: SecretProtector = unprotect_secret,
    ) -> None:
        layout.ensure()
        self.layout = layout
        self.public_key = public_key_from_base64(public_key_text)
        self.clock = clock or _utc_now
        self.allowed_tools = set(
            allowed_tools
            or {
                "stonebot_license_status",
                "stonebot_import_license",
                "stonebot_get_agent_contract",
            }
        )
        self.identity = OfflineDeviceStore(
            layout,
            protect_fn=protect_fn,
            unprotect_fn=unprotect_fn,
        ).load_or_create(
            display_name=display_name
        )
        self.entitlement_path = (
            layout.root / "data" / "license" / "offline-entitlement.json"
        )
        self.request_path = (
            layout.root / "data" / "license" / "offline-request.json"
        )

    def write_request(self) -> Path:
        request = OfflineLicenseRequest(
            installation_id=self.identity.installation_id,
            machine_fingerprint=self.identity.machine_fingerprint,
            display_name=self.identity.display_name,
        )
        _atomic_write(self.request_path, request.model_dump(mode="json"))
        return self.request_path

    def import_license(self, path: str | Path) -> OfflineLicenseStatus:
        token = OfflineLicense.model_validate_json(
            Path(path).read_text(encoding="utf-8")
        )
        status = verify_offline_license(
            token,
            self.public_key,
            expected_installation_id=self.identity.installation_id,
            now=self.clock(),
        )
        if not status.valid:
            raise OfflineLicenseError(status.reason or "invalid license")
        _atomic_write(
            self.entitlement_path,
            token.model_dump(mode="json"),
        )
        return status

    def status(self) -> OfflineLicenseStatus:
        if not self.entitlement_path.exists():
            return OfflineLicenseStatus(
                state="missing",
                valid=False,
                production_allowed=False,
                reason="offline license has not been imported",
                installation_id=self.identity.installation_id,
                product=OFFLINE_PRODUCT,
            )
        try:
            token = OfflineLicense.model_validate_json(
                self.entitlement_path.read_text(encoding="utf-8")
            )
        except Exception as exc:
            return OfflineLicenseStatus(
                state="invalid",
                valid=False,
                production_allowed=False,
                reason=f"license file is invalid: {exc}",
                installation_id=self.identity.installation_id,
                product=OFFLINE_PRODUCT,
            )
        return verify_offline_license(
            token,
            self.public_key,
            expected_installation_id=self.identity.installation_id,
            now=self.clock(),
        )

    def require_production_access(self) -> OfflineLicenseStatus:
        status = self.status()
        if not status.production_allowed:
            raise OfflineLicenseRequired(status)
        return status

    def require_tool_access(self, tool_name: str) -> None:
        if tool_name in self.allowed_tools:
            return
        self.require_production_access()

    # The service's finalize flow expects these no-op reservation methods.
    def begin_production(self, **_kwargs):
        self.require_production_access()
        return None

    def commit_production(self, _authorization) -> None:
        return None

    def release_production(self, _authorization) -> None:
        return None
