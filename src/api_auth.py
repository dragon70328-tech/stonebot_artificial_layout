"""HTTP API 租户认证、凭据解析与角色校验。

从 ``src/http_api.py`` 按 ``docs/modularization-plan.md`` 的步骤 2 抽出。
``http_api`` 继续再导出这些名字，保持既有导入兼容。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import Header, HTTPException


def load_tenant_api_keys() -> dict[str, Any]:
    raw = os.environ.get("STONEBOT_TENANT_API_KEYS")
    if raw:
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {}
    single_key = os.environ.get("STONEBOT_API_KEY")
    if single_key:
        return {"default": single_key}
    return {}


@dataclass
class TenantAuth:
    tenant_id: str
    roles: set[str] = field(default_factory=set)

    def has_role(self, role: str) -> bool:
        return "admin" in self.roles or role in self.roles


def _normalize_credential(value: Any) -> dict[str, Any] | None:
    if isinstance(value, str):
        return {
            "key": value,
            "expires_at": None,
            "roles": ["admin"],
        }
    if isinstance(value, dict) and isinstance(value.get("key"), str):
        return {
            "key": value["key"],
            "expires_at": value.get("expires_at"),
            "roles": list(value.get("roles") or []),
        }
    return None


def get_authenticated_tenant(
    x_api_key: str = Header(default=""),
    x_tenant_id: str = Header(default="default"),
) -> TenantAuth:
    keys = load_tenant_api_keys()
    tenant_id = x_tenant_id.strip() or "default"
    if not keys:
        return TenantAuth(tenant_id=tenant_id, roles={"admin"})
    credential = _normalize_credential(keys.get(tenant_id))
    if credential is None:
        raise HTTPException(status_code=401, detail="invalid tenant credentials")
    if (
        credential["expires_at"] is not None
        and time.time() > float(credential["expires_at"])
    ):
        raise HTTPException(status_code=401, detail="tenant credential expired")
    if not x_api_key or credential["key"] != x_api_key:
        raise HTTPException(status_code=401, detail="invalid tenant credentials")
    return TenantAuth(
        tenant_id=tenant_id,
        roles=set(credential["roles"]),
    )


def _ensure_tenant_match(auth: TenantAuth, target_tenant: str) -> None:
    if not load_tenant_api_keys():
        return
    if auth.tenant_id != target_tenant:
        raise HTTPException(
            status_code=403,
            detail="tenant mismatch",
        )


def _require_role(auth: TenantAuth, role: str) -> None:
    if not load_tenant_api_keys():
        return
    if not auth.has_role(role):
        raise HTTPException(
            status_code=403,
            detail=f"missing required role: {role}",
        )
