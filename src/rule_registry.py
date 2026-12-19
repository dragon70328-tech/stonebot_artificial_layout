"""Load, bind and verify immutable StoneBot rule versions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.rule_contracts import RuleBinding, RuleStatus, RuleVersion


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RULES_DIR = PROJECT_ROOT / "rules"
DEFAULT_RULESET_ID = "stonebot-core"


class RuleRegistryError(ValueError):
    """Base error for invalid or unavailable rule versions."""


class DuplicateRuleVersionError(RuleRegistryError):
    pass


class RuleVersionNotFoundError(LookupError):
    pass


class RuleStatusConflictError(RuleRegistryError):
    pass


class RuleIntegrityError(RuleRegistryError):
    pass


def validate_rule_snapshot(
    binding_payload: dict[str, Any] | RuleBinding,
    snapshot_payload: dict[str, Any] | RuleVersion,
) -> tuple[RuleBinding, RuleVersion]:
    """Validate a persisted task rule snapshot against its task binding."""
    binding = (
        binding_payload
        if isinstance(binding_payload, RuleBinding)
        else RuleBinding.model_validate(binding_payload)
    )
    rule = (
        snapshot_payload
        if isinstance(snapshot_payload, RuleVersion)
        else RuleVersion.model_validate(snapshot_payload)
    )
    if (binding.ruleset_id, binding.version) != (
        rule.ruleset_id,
        rule.version,
    ):
        raise RuleIntegrityError(
            "rule snapshot identity does not match task binding"
        )
    actual = rule.content_digest()
    if actual != binding.content_digest:
        raise RuleIntegrityError(
            "rule snapshot digest mismatch: "
            f"{binding.content_digest} != {actual}"
        )
    return binding, rule


class RuleSetRegistry:
    """In-memory catalog of validated immutable rule versions."""

    def __init__(self) -> None:
        self._versions: dict[tuple[str, str], RuleVersion] = {}

    def register(self, rule: RuleVersion | dict[str, Any]) -> RuleVersion:
        model = (
            rule
            if isinstance(rule, RuleVersion)
            else RuleVersion.model_validate(rule)
        )
        key = (model.ruleset_id, model.version)
        if key in self._versions:
            raise DuplicateRuleVersionError(
                f"duplicate rule version: {model.ruleset_id}/{model.version}"
            )
        self._versions[key] = model
        return model

    def load_file(self, path: str | Path) -> RuleVersion:
        file_path = Path(path).resolve()
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RuleRegistryError(
                f"cannot load rule version {file_path}: {exc}"
            ) from exc
        try:
            return self.register(payload)
        except Exception as exc:
            if isinstance(exc, RuleRegistryError):
                raise
            raise RuleRegistryError(
                f"invalid rule version {file_path}: {exc}"
            ) from exc

    @classmethod
    def from_directory(cls, directory: str | Path) -> "RuleSetRegistry":
        root = Path(directory).resolve()
        from src.protected_assets import (
            protected_asset_pack_path,
            protected_assets,
        )

        if (
            protected_asset_pack_path() is not None
            and root == DEFAULT_RULES_DIR.resolve()
        ):
            resources = protected_assets("rules/")
            if not resources:
                raise RuleRegistryError("protected rule assets are missing")
            registry = cls()
            for name, raw in sorted(resources.items()):
                if not name.lower().endswith(".json"):
                    continue
                try:
                    registry.register(json.loads(raw.decode("utf-8")))
                except Exception as exc:
                    raise RuleRegistryError(
                        f"invalid protected rule asset {name}: {exc}"
                    ) from exc
            return registry
        if not root.is_dir():
            raise RuleRegistryError(f"rule directory not found: {root}")
        registry = cls()
        files = sorted(root.glob("*.json"))
        if not files:
            raise RuleRegistryError(f"no rule versions found in: {root}")
        for path in files:
            registry.load_file(path)
        return registry

    def get(self, ruleset_id: str, version: str) -> RuleVersion:
        try:
            return self._versions[(ruleset_id, version)]
        except KeyError as exc:
            raise RuleVersionNotFoundError(
                f"unknown rule version: {ruleset_id}/{version}"
            ) from exc

    def versions(self, ruleset_id: str | None = None) -> list[RuleVersion]:
        return [
            rule
            for (rule_ruleset_id, _version), rule in sorted(
                self._versions.items()
            )
            if ruleset_id is None or rule_ruleset_id == ruleset_id
        ]

    def active(self, ruleset_id: str = DEFAULT_RULESET_ID) -> RuleVersion:
        active = [
            rule
            for rule in self.versions(ruleset_id)
            if getattr(rule.status, "value", rule.status)
            == RuleStatus.ACTIVE.value
        ]
        if not active:
            raise RuleVersionNotFoundError(
                f"no active rule version for {ruleset_id}"
            )
        if len(active) > 1:
            raise RuleStatusConflictError(
                f"multiple active rule versions for {ruleset_id}: "
                + ", ".join(rule.version for rule in active)
            )
        return active[0]

    def bind(
        self,
        ruleset_id: str = DEFAULT_RULESET_ID,
        version: str | None = None,
    ) -> RuleBinding:
        rule = self.get(ruleset_id, version) if version else self.active(
            ruleset_id
        )
        return RuleBinding(
            ruleset_id=rule.ruleset_id,
            version=rule.version,
            content_digest=rule.content_digest(),
        )

    def resolve(self, binding: RuleBinding | dict[str, Any]) -> RuleVersion:
        model = (
            binding
            if isinstance(binding, RuleBinding)
            else RuleBinding.model_validate(binding)
        )
        rule = self.get(model.ruleset_id, model.version)
        actual = rule.content_digest()
        if actual != model.content_digest:
            raise RuleIntegrityError(
                f"rule binding digest mismatch for "
                f"{model.ruleset_id}/{model.version}: "
                f"{model.content_digest} != {actual}"
            )
        return rule

    def snapshot_for(self, binding: RuleBinding) -> dict[str, Any]:
        rule = self.resolve(binding)
        return {
            "binding": binding.model_dump(mode="json"),
            "snapshot": rule.model_dump(mode="json"),
        }


def load_default_ruleset_registry(
    rules_dir: str | Path | None = None,
) -> RuleSetRegistry:
    return RuleSetRegistry.from_directory(rules_dir or DEFAULT_RULES_DIR)


DEFAULT_RULE_REGISTRY = load_default_ruleset_registry()
DEFAULT_RULE_BINDING = DEFAULT_RULE_REGISTRY.bind()
