"""Configuration management (Phase 9, FR-9.04).

Profile, pool and administrative configuration changes receive validation
and an auditable preview before they bind; an invalid change preserves the
prior configuration exactly (in memory and on disk).

The configuration document is versioned JSON:

    {
      "version": 1,
      "profiles": [{...LLMProfileSpec fields...}],
      "usage_limits": null | {"max_calls_per_window": int,
                              "max_cost_usd_per_window": float,
                              "window_s": float},
      "admin": {"log_level": "INFO"}
    }

Secrets never appear in the document: profiles reference credentials by
environment variable name (``api_key_env``) or external reference, and the
preview redacts URLs the same way logs do (FR-7.19).
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..providers.pool import LLMProfileSpec
from .correlation import get_correlation_id
from .redaction import redact_url

logger = logging.getLogger("mendicant.config")

DOCUMENT_VERSION = 1

_TOP_LEVEL_KEYS = {"version", "profiles", "usage_limits", "admin"}
_PROFILE_KEYS = {
    "id",
    "name",
    "provider",
    "model",
    "base_url",
    "api_key_env",
    "secret_ref",
    "temperature",
    "max_tokens",
    "timeout_s",
    "max_concurrent",
    "context_window_k",
    "keep_alive",
    "extra_params",
}
_LIMIT_KEYS = {"max_calls_per_window", "max_cost_usd_per_window", "window_s"}
_ADMIN_KEYS = {"log_level"}
_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


@dataclass(frozen=True)
class ValidationIssue:
    """One validation problem. ``fatal`` changes preserve prior config."""

    path: str
    message: str
    fatal: bool = True

    def render(self) -> str:
        return f"{self.path}: {self.message}"


@dataclass
class ApplyResult:
    """Outcome of a validated apply attempt."""

    ok: bool
    issues: list[ValidationIssue] = field(default_factory=list)
    preview_text: str = ""
    changed_sections: list[str] = field(default_factory=list)
    applied: bool = False


def default_config_path() -> Path:
    """XDG config location, overridable with MENDICANT_CONFIG (tests)."""
    configured = os.environ.get("MENDICANT_CONFIG")
    if configured:
        return Path(configured)
    root = os.environ.get("XDG_CONFIG_HOME")
    base = Path(root) if root else Path.home() / ".config"
    return base / "mendicant" / "config.json"


def _atomic_write_json(path: Path, document: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".mendicant-config-", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(document, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
        path.chmod(0o600)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise


def _profile_summary(spec: LLMProfileSpec) -> str:
    parts = [f"{spec.id}: {spec.provider}/{spec.model}"]
    if spec.base_url:
        parts.append(f"@{redact_url(spec.base_url)}")
    parts.append(f"conc={spec.max_concurrent}")
    if spec.api_key_env:
        parts.append(f"keyenv={spec.api_key_env}")
    return " ".join(parts)


class ConfigManager:
    """Validated, audited configuration document with a live binding hook.

    ``binding`` is an optional callable the runtime registers so an accepted
    change takes effect immediately (usage limits, profile set, log level)
    instead of waiting for a restart. Validation failures never reach it.
    """

    def __init__(
        self,
        document: Optional[dict[str, Any]] = None,
        *,
        path: Optional[Path] = None,
        binding: Optional[Any] = None,
    ) -> None:
        self._path = Path(path) if path is not None else default_config_path()
        self._binding = binding
        self.audit_log: list[dict[str, Any]] = []
        base: dict[str, Any] = {"version": DOCUMENT_VERSION, "profiles": [], "usage_limits": None, "admin": {}}
        if document:
            base.update(document)
        self._document = base

    # ------------------------------------------------------------------ state

    @property
    def path(self) -> Path:
        return self._path

    def set_binding(self, binding: Any) -> None:
        """Register the live-binding hook (wired by bootstrap after pool creation)."""
        self._binding = binding

    @property
    def document(self) -> dict[str, Any]:
        """Defensive copy of the live document."""
        return json.loads(json.dumps(self._document))

    @property
    def profiles(self) -> list[dict[str, Any]]:
        return list(self._document.get("profiles") or [])

    @property
    def usage_limits(self) -> Optional[dict[str, Any]]:
        return self._document.get("usage_limits")

    @property
    def admin(self) -> dict[str, Any]:
        return dict(self._document.get("admin") or {})

    @classmethod
    def load(cls, path: Optional[Path] = None, *, binding: Optional[Any] = None) -> "ConfigManager":
        """Load from disk; a missing or corrupt file starts from defaults."""
        manager = cls(path=path, binding=binding)
        try:
            raw = json.loads(manager._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return manager
        if isinstance(raw, dict):
            manager._document.update(raw)
        return manager

    # ----------------------------------------------------------------- audit

    def _record(self, kind: str, *, actor: str, detail: dict[str, Any]) -> None:
        self.audit_log.append(
            {
                "kind": kind,
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "actor": actor,
                "correlation_id": get_correlation_id(),
                "detail": detail,
            }
        )

    # ------------------------------------------------------------- validation

    def validate(self, candidate: Any) -> list[ValidationIssue]:
        """Full validation of a candidate document. Never mutates state."""
        issues: list[ValidationIssue] = []
        if not isinstance(candidate, dict):
            return [ValidationIssue("$", "document must be a JSON object")]

        unknown = set(candidate) - _TOP_LEVEL_KEYS
        for key in sorted(unknown):
            issues.append(ValidationIssue(f"$.{key}", "unknown top-level key"))

        version = candidate.get("version", DOCUMENT_VERSION)
        if version != DOCUMENT_VERSION:
            issues.append(ValidationIssue("$.version", f"must be {DOCUMENT_VERSION}"))

        if "profiles" in candidate:
            issues.extend(self._validate_profiles(candidate["profiles"]))
        if "usage_limits" in candidate:
            issues.extend(self._validate_limits(candidate["usage_limits"]))
        if "admin" in candidate:
            issues.extend(self._validate_admin(candidate["admin"]))
        return issues

    def _validate_profiles(self, profiles: Any) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        if not isinstance(profiles, list):
            return [ValidationIssue("$.profiles", "must be a list")]
        seen: set[str] = set()
        for index, raw in enumerate(profiles):
            path = f"$.profiles[{index}]"
            if not isinstance(raw, dict):
                issues.append(ValidationIssue(path, "profile must be an object"))
                continue
            for key in sorted(set(raw) - _PROFILE_KEYS):
                issues.append(ValidationIssue(f"{path}.{key}", "unknown profile key"))
            profile_id = raw.get("id")
            if not isinstance(profile_id, str) or not profile_id.strip():
                issues.append(ValidationIssue(f"{path}.id", "non-empty string required"))
            elif not re.match(r"^[A-Za-z0-9_.-]+$", profile_id):
                issues.append(
                    ValidationIssue(
                        f"{path}.id",
                        "id pattern allows letters, digits, underscore, dot, dash only",
                    )
                )
            elif profile_id in seen:
                issues.append(ValidationIssue(f"{path}.id", f"duplicate profile id {profile_id!r}"))
            else:
                seen.add(profile_id)
            for field_name in ("name", "provider", "model"):
                value = raw.get(field_name)
                if not isinstance(value, str) or not value.strip():
                    issues.append(ValidationIssue(f"{path}.{field_name}", "non-empty string required"))
            base_url = raw.get("base_url")
            if base_url is not None:
                if not isinstance(base_url, str):
                    issues.append(ValidationIssue(f"{path}.base_url", "must be a string"))
                elif not base_url.startswith(("http://", "https://")):
                    issues.append(
                        ValidationIssue(f"{path}.base_url", "must be an http(s) URL")
                    )
            key_env = raw.get("api_key_env")
            if key_env is not None and not _ENV_NAME_RE.match(str(key_env)):
                issues.append(
                    ValidationIssue(f"{path}.api_key_env", "must be an environment variable name (A-Z, 0-9, _)")
                )
            concurrency = raw.get("max_concurrent", 1)
            if not isinstance(concurrency, int) or isinstance(concurrency, bool) or concurrency < 1:
                issues.append(ValidationIssue(f"{path}.max_concurrent", "integer >= 1 required"))
            timeout = raw.get("timeout_s", 60.0)
            if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
                issues.append(ValidationIssue(f"{path}.timeout_s", "number > 0 required"))
            temperature = raw.get("temperature")
            if temperature is not None and not (isinstance(temperature, (int, float)) and 0.0 <= temperature <= 2.0):
                issues.append(ValidationIssue(f"{path}.temperature", "number in [0, 2] required"))
            max_tokens = raw.get("max_tokens")
            if max_tokens is not None and (not isinstance(max_tokens, int) or max_tokens < 1):
                issues.append(ValidationIssue(f"{path}.max_tokens", "integer >= 1 required"))
            extra = raw.get("extra_params")
            if extra is not None and not isinstance(extra, dict):
                issues.append(ValidationIssue(f"{path}.extra_params", "must be an object"))
            # Final gate: the runtime spec model itself.
            if not any(issue.path.startswith(path) for issue in issues):
                try:
                    LLMProfileSpec(**raw)
                except Exception as exc:
                    issues.append(ValidationIssue(path, f"profile rejected: {exc}"))
        return issues

    def _validate_limits(self, limits: Any) -> list[ValidationIssue]:
        if limits is None:
            return []
        if not isinstance(limits, dict):
            return [ValidationIssue("$.usage_limits", "must be an object or null")]
        issues: list[ValidationIssue] = []
        for key in sorted(set(limits) - _LIMIT_KEYS):
            issues.append(ValidationIssue(f"$.usage_limits.{key}", "unknown limit key"))
        calls = limits.get("max_calls_per_window", 0)
        cost = limits.get("max_cost_usd_per_window", 0.0)
        window = limits.get("window_s", 3600.0)
        if not isinstance(calls, int) or isinstance(calls, bool) or calls < 0:
            issues.append(ValidationIssue("$.usage_limits.max_calls_per_window", "integer >= 0 required"))
        if not isinstance(cost, (int, float)) or isinstance(cost, bool) or cost < 0:
            issues.append(ValidationIssue("$.usage_limits.max_cost_usd_per_window", "number >= 0 required"))
        if not isinstance(window, (int, float)) or isinstance(window, bool) or window <= 0:
            issues.append(ValidationIssue("$.usage_limits.window_s", "number > 0 required"))
        if not issues and calls == 0 and float(cost) == 0.0:
            issues.append(
                ValidationIssue(
                    "$.usage_limits",
                    "at least one ceiling (max_calls_per_window or max_cost_usd_per_window) must be non-zero",
                )
            )
        return issues

    def _validate_admin(self, admin: Any) -> list[ValidationIssue]:
        if not isinstance(admin, dict):
            return [ValidationIssue("$.admin", "must be an object")]
        issues: list[ValidationIssue] = []
        for key in sorted(set(admin) - _ADMIN_KEYS):
            issues.append(ValidationIssue(f"$.admin.{key}", "unknown admin key"))
        level = admin.get("log_level")
        if level is not None and str(level).upper() not in _LOG_LEVELS:
            issues.append(
                ValidationIssue("$.admin.log_level", f"must be one of {sorted(_LOG_LEVELS)}")
            )
        return issues

    # ---------------------------------------------------------------- preview

    def preview(self, candidate: dict[str, Any]) -> str:
        """Auditable, redacted description of what an apply would change."""
        lines: list[str] = ["Configuration preview:"]
        current = self._document
        changed = self._changed_sections(current, candidate)
        if not changed:
            lines.append("  (no changes; candidate matches current configuration)")
            return "\n".join(lines)
        for section in changed:
            lines.extend(self._preview_section(section, current.get(section), candidate.get(section)))
        return "\n".join(lines)

    @staticmethod
    def _changed_sections(current: dict[str, Any], candidate: dict[str, Any]) -> list[str]:
        changed = []
        for section in ("profiles", "usage_limits", "admin"):
            if json.dumps(current.get(section), sort_keys=True) != json.dumps(candidate.get(section), sort_keys=True):
                changed.append(section)
        return changed

    def _preview_section(self, section: str, old: Any, new: Any) -> list[str]:
        lines = [f"  {section}:"]
        if section == "profiles":
            old_map = {p["id"]: p for p in (old or []) if isinstance(p, dict) and "id" in p}
            new_map = {p["id"]: p for p in (new or []) if isinstance(p, dict) and "id" in p}
            for profile_id in sorted(set(new_map) - set(old_map)):
                lines.append(f"    + add {_profile_summary(LLMProfileSpec(**new_map[profile_id]))}")
            for profile_id in sorted(set(old_map) - set(new_map)):
                lines.append(f"    - remove {_profile_summary(LLMProfileSpec(**old_map[profile_id]))}")
            for profile_id in sorted(set(old_map) & set(new_map)):
                if json.dumps(old_map[profile_id], sort_keys=True) == json.dumps(new_map[profile_id], sort_keys=True):
                    continue
                lines.append(f"    ~ change {_profile_summary(LLMProfileSpec(**new_map[profile_id]))}")
                for key in sorted(set(old_map[profile_id]) | set(new_map[profile_id])):
                    before = old_map[profile_id].get(key)
                    after = new_map[profile_id].get(key)
                    if before != after:
                        lines.append(f"        {key}: {before!r} -> {after!r}")
        elif section == "usage_limits":
            lines.append(f"    {json.dumps(old, sort_keys=True)} -> {json.dumps(new, sort_keys=True)}")
        elif section == "admin":
            old_a = old or {}
            new_a = new or {}
            for key in sorted(set(old_a) | set(new_a)):
                if old_a.get(key) != new_a.get(key):
                    lines.append(f"    {key}: {old_a.get(key)!r} -> {new_a.get(key)!r}")
        return lines

    # ------------------------------------------------------------------ apply

    def apply(self, candidate: Any, *, actor: str = "operator", persist: bool = True) -> ApplyResult:
        """Validate, preview, and on success bind a new document.

        Any validation issue aborts the apply: the prior configuration is
        preserved exactly and nothing is written to disk or the binding.
        """
        issues = self.validate(candidate)
        preview_text = self.preview(candidate) if isinstance(candidate, dict) else ""
        if issues:
            self._record(
                "config_apply_rejected",
                actor=actor,
                detail={"issues": [issue.render() for issue in issues]},
            )
            return ApplyResult(ok=False, issues=issues, preview_text=preview_text)
        changed = self._changed_sections(self._document, candidate)
        self._document = json.loads(json.dumps(candidate))
        if persist:
            try:
                _atomic_write_json(self._path, self._document)
            except OSError as exc:
                logger.error("config persist failed, keeping in-memory change: %s", exc)
        self._record("config_apply_accepted", actor=actor, detail={"changed_sections": changed})
        if self._binding is not None and changed:
            self._binding(self._document)
        return ApplyResult(ok=True, preview_text=preview_text, changed_sections=changed, applied=True)

    def render_audit(self, limit: int = 20) -> str:
        lines = ["Configuration audit (newest last):"]
        if not self.audit_log:
            lines.append("  (no configuration changes recorded)")
            return "\n".join(lines)
        for entry in self.audit_log[-limit:]:
            detail = json.dumps(entry["detail"], ensure_ascii=False, sort_keys=True)
            correlation = entry.get("correlation_id") or "-"
            lines.append(
                f"  {entry['at']} {entry['kind']} actor={entry['actor']} corr={correlation} {detail}"
            )
        return "\n".join(lines)

    def render_current(self) -> str:
        lines = [f"Configuration (path: {self._path}):"]
        profiles = self._document.get("profiles") or []
        if profiles:
            lines.append("  profiles:")
            for raw in profiles:
                lines.append(f"    {_profile_summary(LLMProfileSpec(**raw))}")
        else:
            lines.append("  profiles: (none configured)")
        lines.append(f"  usage_limits: {json.dumps(self._document.get('usage_limits'), sort_keys=True)}")
        lines.append(f"  admin: {json.dumps(self._document.get('admin') or {}, sort_keys=True)}")
        return "\n".join(lines)
