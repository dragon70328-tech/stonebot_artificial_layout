"""Tenant-bound wrapper used by the remote MCP transport."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, unquote

from src.plugin_service import PluginJobService, StonebotProtocolError


_INPUT_PATH_KEYS = {
    "adjusted_dxf_path",
    "capsule_path",
    "config_path",
    "dxf_path",
    "nested_dxf_path",
    "license_path",
    "pattern_manifest_path",
    "replay_plan",
    "workbook_path",
}
_OUTPUT_DIRECTORY_KEYS = {"output_directory"}
_OUTPUT_FILE_KEYS = {"destination", "output_path", "report_path"}
_TENANT_SCOPED_METHODS = {
    "accept_profile_patch",
    "analyze_drawing",
    "export_capability_gap",
    "generate_numbered_dxf",
    "list_profile_overrides",
    "list_profile_patches",
    "list_jobs",
    "nest_workbook",
    "review_profile_patch",
    "reject_profile_patch",
    "rollback_profile_override",
    "start_job",
}
REMOTE_INPUT_URI = "stonebot://remote-input/"
REMOTE_ARTIFACT_URI = "stonebot://remote-artifacts/"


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

    def authorize_tool(self, tool_name: str) -> None:
        authorizer = getattr(self.service, "authorize_tool", None)
        if callable(authorizer):
            authorizer(tool_name)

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
        if (
            method == "generate_numbered_dxf"
            and not str(args.get("output_directory") or "").strip()
        ):
            raise StonebotProtocolError(
                "REMOTE_PICKER_UNAVAILABLE",
                "远程 MCP 不能打开服务器本机目录选择器；"
                "请先由用户提供当前租户受控的 output_directory。",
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
        return self._to_remote_uris(target(args))

    def remote_input_uri(self, path: str | Path) -> str:
        resolved = self._inside_input_root(path)
        relative = resolved.relative_to(self.tenant_root / "mcp_inputs")
        return REMOTE_INPUT_URI + quote(relative.as_posix(), safe="/")

    def remote_artifact_uri(self, path: str | Path) -> str:
        resolved = self._inside_output_root(path, "path")
        relative = resolved.relative_to(self.output_root)
        return REMOTE_ARTIFACT_URI + quote(relative.as_posix(), safe="/")

    def _inside_tenant_root(self, value: Any, key: str) -> Path:
        raw = str(value)
        if raw.startswith(REMOTE_INPUT_URI):
            relative = unquote(raw[len(REMOTE_INPUT_URI):]).lstrip("/")
            return self._inside_input_root(
                self.tenant_root / "mcp_inputs" / relative
            )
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
        raw = str(value)
        if raw.startswith(REMOTE_ARTIFACT_URI):
            relative = unquote(raw[len(REMOTE_ARTIFACT_URI):]).lstrip("/")
            raw = str(self.output_root / relative)
        value = raw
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

    def _inside_input_root(self, value: str | Path) -> Path:
        root = (self.tenant_root / "mcp_inputs").resolve()
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = root / path
        path = path.resolve()
        if path != root and root not in path.parents:
            raise StonebotProtocolError(
                "PATH_OUTSIDE_REMOTE_INPUTS",
                "输入文件必须位于当前租户的 MCP 上传区。",
            )
        return path

    def _to_remote_uris(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: self._to_remote_uris(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [self._to_remote_uris(item) for item in value]
        if not isinstance(value, str) or not Path(value).is_absolute():
            return value
        path = Path(value).expanduser()
        try:
            input_root = (self.tenant_root / "mcp_inputs").resolve()
            resolved = path.resolve()
            if resolved == input_root or input_root in resolved.parents:
                return self.remote_input_uri(resolved)
            if (
                resolved == self.output_root
                or self.output_root in resolved.parents
            ):
                return self.remote_artifact_uri(resolved)
        except (OSError, ValueError, StonebotProtocolError):
            return value
        return value
