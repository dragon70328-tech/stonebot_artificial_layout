"""Tenant-bound wrapper used by the remote MCP transport."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from src.plugin_service import PluginJobService, StonebotProtocolError


_INPUT_PATH_KEYS = {
    "adjusted_dxf_path",
    "capsule_path",
    "dxf_path",
    "nested_dxf_path",
    "pattern_manifest_path",
}
_OUTPUT_DIRECTORY_KEYS = {"output_directory"}
_OUTPUT_FILE_KEYS = {"destination"}
_TENANT_SCOPED_METHODS = {
    "accept_profile_patch",
    "analyze_drawing",
    "list_profile_overrides",
    "list_profile_patches",
    "list_jobs",
    "review_profile_patch",
    "reject_profile_patch",
    "rollback_profile_override",
}


class TenantBoundPluginService:
    """Expose PluginJobService methods within one authenticated tenant scope."""

    def __init__(
        self,
        service: PluginJobService,
        *,
        tenant_id: str,
        tenant_root: str | Path,
        output_root: str | Path | None = None,
    ) -> None:
        self.service = service
        self.tenant_id = str(tenant_id or "").strip()
        if not self.tenant_id:
            raise ValueError("tenant_id is required")
        self.tenant_root = Path(tenant_root).expanduser().resolve()
        self.output_root = Path(
            output_root or self.tenant_root / "mcp_outputs"
        ).expanduser().resolve()
        self.output_root.mkdir(parents=True, exist_ok=True)

    def __getattr__(self, name: str) -> Callable[[dict[str, Any] | None], dict[str, Any]]:
        if name.startswith("_"):
            raise AttributeError(name)
        target = getattr(self.service, name)
        if not callable(target):
            raise AttributeError(name)

        def call(args: dict[str, Any] | None = None) -> dict[str, Any]:
            return self._call(name, target, args or {})

        return call

    def _call(
        self,
        method: str,
        target: Callable[[dict[str, Any]], dict[str, Any]],
        raw_args: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(raw_args, dict):
            raise StonebotProtocolError(
                "INVALID_ARGUMENTS",
                "工具参数必须是 JSON 对象。",
            )
        args = dict(raw_args)
        requested_tenant = str(args.get("tenant_id") or "").strip()
        if requested_tenant and requested_tenant != self.tenant_id:
            raise StonebotProtocolError(
                "TENANT_MISMATCH",
                "工具参数中的 tenant_id 与认证租户不一致。",
                allowed_actions=["stonebot_job_status"],
            )
        if method in _TENANT_SCOPED_METHODS:
            args["tenant_id"] = self.tenant_id

        job_id = str(args.get("job_id") or "").strip()
        if job_id:
            try:
                actual_tenant = self.service.job_tenant(job_id)
            except StonebotProtocolError:
                raise
            if actual_tenant != self.tenant_id:
                raise StonebotProtocolError(
                    "TENANT_MISMATCH",
                    "该任务不属于当前认证租户。",
                    allowed_actions=["stonebot_list_jobs"],
                )

        if method == "choose_output_directory":
            raise StonebotProtocolError(
                "REMOTE_PICKER_UNAVAILABLE",
                "远程 MCP 不能打开服务器本机目录选择器；"
                "请传入当前租户受控的 output_directory。",
                allowed_actions=["stonebot_job_status"],
            )

        for key in _INPUT_PATH_KEYS:
            value = args.get(key)
            if value:
                args[key] = str(self._inside_tenant_root(value, key))
        for key in _OUTPUT_DIRECTORY_KEYS:
            value = args.get(key)
            if value:
                args[key] = str(self._inside_output_root(value, key))
        for key in _OUTPUT_FILE_KEYS:
            value = args.get(key)
            if value:
                args[key] = str(self._inside_output_root(value, key))
        return target(args)

    def _inside_tenant_root(self, value: Any, key: str) -> Path:
        path = Path(str(value)).expanduser()
        if not path.is_absolute():
            path = self.tenant_root / path
        path = path.resolve()
        if path != self.tenant_root and self.tenant_root not in path.parents:
            raise StonebotProtocolError(
                "PATH_OUTSIDE_TENANT",
                f"{key} 必须位于当前租户目录内。",
            )
        return path

    def _inside_output_root(self, value: Any, key: str) -> Path:
        path = Path(str(value)).expanduser()
        if not path.is_absolute():
            path = self.output_root / path
        path = path.resolve()
        if path != self.output_root and self.output_root not in path.parents:
            raise StonebotProtocolError(
                "PATH_OUTSIDE_TENANT_OUTPUT",
                f"{key} 必须位于当前租户受控输出目录内。",
            )
        return path
