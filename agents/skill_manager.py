"""Skill / MCP Manager (PRD 2.1, FR-4.2, FR-4.3).

Owns the tool catalog and performs just-in-time tool scoping: before a
worker executes an intent, only the relevant subset of tool schemas
(target <= 15 tools) is injected, ranked by intent categories and skill
tags. External MCP server definitions hot-reload from a config directory
without interrupting active workers.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from .spec import AgentSpec
from .worker import ToolCall

DEFAULT_TOOL_LIMIT = 15

#: FR-9.08 trust classifications, most to least trusted. New skills enter as
#: "unreviewed" until an operator reviews them (which never executes them).
TRUST_LEVELS: tuple[str, ...] = ("builtin", "reviewed", "unreviewed", "quarantined")


@dataclass
class CatalogEntry:
    name: str
    category: str
    description: str = ""
    skill_tags: list[str] = field(default_factory=list)
    default_args: dict[str, Any] = field(default_factory=dict)
    installed: bool = True
    #: FR-6.2.1: JSON-Schema-subset input schema for the structured
    #: approval editor. Empty dict means raw-JSON edit only.
    input_schema: dict[str, Any] = field(default_factory=dict)
    #: FR-6.3.1: name of the MCP server process serving this tool ("" = none).
    server: str = ""
    #: FR-9.08: governance metadata, documented for installed skills.
    version: str = ""
    origin: str = ""
    trust: str = "unreviewed"
    permissions: list[str] = field(default_factory=list)

    @staticmethod
    def from_dict(data: dict) -> "CatalogEntry":
        # Trust labels are stored verbatim: an unrecognized classification
        # stays visible (and diffable) instead of being silently coerced.
        return CatalogEntry(
            name=data["name"],
            category=data.get("category", "misc"),
            description=data.get("description", ""),
            skill_tags=list(data.get("skill_tags") or []),
            default_args=dict(data.get("default_args") or {}),
            installed=bool(data.get("installed", True)),
            input_schema=dict(data.get("input_schema") or {}),
            server=str(data.get("server", "")),
            version=str(data.get("version", "")),
            origin=str(data.get("origin", "")),
            trust=str(data.get("trust") or "unreviewed"),
            permissions=[str(p) for p in (data.get("permissions") or [])],
        )


class ToolCatalog:
    """Versioned, immutable-ish catalog snapshot.

    Reload swaps the whole catalog under a lock, so a worker mid-claim
    either sees the old or the new catalog, never a mix.
    """

    def __init__(self, entries: Optional[list[CatalogEntry]] = None, version: int = 0) -> None:
        self.entries: dict[str, CatalogEntry] = {e.name: e for e in (entries or [])}
        self.version = version

    def installed(self) -> list[CatalogEntry]:
        return [e for e in self.entries.values() if e.installed]

    def missing(self) -> list[CatalogEntry]:
        return [e for e in self.entries.values() if not e.installed]

    def schema_for(self, tool_name: str) -> dict[str, Any]:
        """FR-6.2.1: input schema for the approval editor; {} when unknown."""
        entry = self.entries.get(tool_name)
        return dict(entry.input_schema) if entry is not None else {}


class SkillManager:
    """FR-4.2 just-in-time tool scoping."""

    def __init__(self, catalog: Optional[ToolCatalog] = None, tool_limit: int = DEFAULT_TOOL_LIMIT) -> None:
        self._catalog = catalog or ToolCatalog()
        self._tool_limit = tool_limit
        self._lock = asyncio.Lock()
        #: FR-6.3.4: tools from servers that are not running; excluded from
        #: scope_for until the bus reports them back up.
        self._unavailable: set[str] = set()

    def set_tools_unavailable(self, tools: list[str]) -> None:
        self._unavailable.update(tools)

    def set_tools_available(self, tools: list[str]) -> None:
        self._unavailable.difference_update(tools)

    def on_bus_event(self, event) -> None:
        """Consume mcp_server_up/down (subscribe with bus.subscribe)."""
        if event.kind == "mcp_server_down":
            self.set_tools_unavailable(list(event.payload.get("tools") or []))
        elif event.kind == "mcp_server_up":
            self.set_tools_available(list(event.payload.get("tools") or []))

    @property
    def catalog_version(self) -> int:
        return self._catalog.version

    async def swap_catalog(self, catalog: ToolCatalog) -> None:
        async with self._lock:
            self._catalog = catalog

    async def scope_for(
        self,
        intent,
        spec: Optional[AgentSpec] = None,
        limit: Optional[int] = None,
    ) -> list[CatalogEntry]:
        """Rank catalog entries for an intent; return at most `limit` tools."""
        limit = min(limit or self._tool_limit, self._tool_limit)
        intent_categories = set(intent.allowed_mcp_categories or [])
        intent_tags = set(intent.skill_tags or [])
        spec_categories = set(spec.allowed_mcp_categories if spec else [])

        scored: list[tuple[int, str, CatalogEntry]] = []
        for entry in self._catalog.installed():
            if entry.name in self._unavailable:
                continue  # FR-6.3.4: dead servers' tools never reach workers
            score = 0
            if intent_categories and entry.category in intent_categories:
                score += 10
            overlap = intent_tags & set(entry.skill_tags)
            score += 3 * len(overlap)
            if spec_categories and entry.category in spec_categories:
                score += 1
            if score > 0:
                scored.append((-score, entry.name, entry))
        scored.sort(key=lambda item: (item[0], item[1]))
        return [entry for _, _, entry in scored[:limit]]

    async def resolver_for(self, spec: AgentSpec):
        """Build a Phase 3-compatible resolver backed by the catalog."""
        skill_manager = self

        async def resolver(intent) -> list[ToolCall]:
            entries = await skill_manager.scope_for(intent, spec)
            return [
                ToolCall(name=e.name, category=e.category, args=dict(e.default_args))
                for e in entries
            ]

        return resolver


#: Install prompt: receives tool name, returns True when installed.
InstallPrompt = Callable[[str], Awaitable[bool]]


class MCPRegistry:
    """FR-4.3: external MCP config hot-reload and missing-tool install prompts.

    Config files are JSON documents in the config directory:

        {"tools": [{name, category, ..., server: "srv"}],
         "servers": [{name, command, args, env, tools, restart_policy}]}

    Tool entries reference their server by name (FR-6.3.1); server entries
    drive the MCPProcessManager.
    """

    def __init__(self, config_dir: str | Path, install_prompt: Optional[InstallPrompt] = None) -> None:
        self._config_dir = Path(config_dir)
        self._install_prompt = install_prompt
        self._version = 0

    async def load(self) -> ToolCatalog:
        """Initial load. Missing tools do not block startup."""
        return await self._scan(prompt_install=False)

    async def reload(self) -> ToolCatalog:
        """Hot-reload: re-scan, prompt for missing tools, bump version."""
        return await self._scan(prompt_install=True)

    async def server_configs(self) -> list["MCPServerConfig"]:
        """FR-6.3.1: all server entries across config files."""
        from .mcp_process import MCPServerConfig

        self._config_dir.mkdir(parents=True, exist_ok=True)
        configs: list[MCPServerConfig] = []
        for path in sorted(self._config_dir.glob("*.json")):
            data = json.loads(path.read_text())
            for server in data.get("servers") or []:
                configs.append(MCPServerConfig.from_dict(server))
        return configs

    async def _scan(self, prompt_install: bool) -> ToolCatalog:
        entries: list[CatalogEntry] = []
        self._config_dir.mkdir(parents=True, exist_ok=True)
        for path in sorted(self._config_dir.glob("*.json")):
            data = json.loads(path.read_text())
            for tool in data.get("tools", []):
                entries.append(CatalogEntry.from_dict(tool))

        if prompt_install and self._install_prompt is not None:
            for entry in entries:
                if not entry.installed:
                    if await self._install_prompt(entry.name):
                        entry.installed = True
        self._version += 1
        return ToolCatalog(entries, version=self._version)
