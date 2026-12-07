"""Live MCP server process management (Phase 6.3, FR-6.3.1 to FR-6.3.5).

Spawns configured MCP servers as asyncio subprocesses, health-checks them on
an interval, restarts them with escalating backoff, and publishes tool
availability on the event bus so the Skill Manager can exclude dead servers'
tools from worker scopes. A crashing server never affects workers, the pool,
or the TUI (NFR 5.3): tool calls to a dead server fail inside the worker and
follow the existing retry/requeue policy.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

#: Server lifecycle states (FR-6.3.2).
STATE_STARTING = "starting"
STATE_RUNNING = "running"
STATE_DEGRADED = "degraded"
STATE_STOPPED = "stopped"
STATE_FAILED = "failed"
SERVER_STATES = (STATE_STARTING, STATE_RUNNING, STATE_DEGRADED, STATE_STOPPED, STATE_FAILED)

DEFAULT_HEALTH_INTERVAL_S = 15.0
DEFAULT_MAX_MISSED = 2


@dataclass
class MCPServerConfig:
    """One MCP server entry from a config file (FR-6.3.1)."""

    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    tools: list[str] = field(default_factory=list)  # tool names served
    max_retries: int = 3
    backoff_s: float = 2.0

    @staticmethod
    def from_dict(data: dict[str, Any]) -> "MCPServerConfig":
        policy = data.get("restart_policy") or {}
        return MCPServerConfig(
            name=str(data["name"]),
            command=str(data["command"]),
            args=[str(a) for a in data.get("args") or []],
            env={str(k): str(v) for k, v in (data.get("env") or {}).items()},
            tools=[str(t) for t in data.get("tools") or []],
            max_retries=int(policy.get("max_retries", 3)),
            backoff_s=float(policy.get("backoff_s", 2.0)),
        )


@dataclass
class ServerStatus:
    """Live view of one managed server (FR-6.3.6 rows)."""

    name: str
    state: str = STATE_STOPPED
    restart_count: int = 0
    last_error: str = ""
    missed_checks: int = 0
    pid: Optional[int] = None
    tool_count: int = 0
    #: FR-7.03: protocol readiness, distinct from process liveness. A live
    #: process that never completed the handshake stays not-ready; tools are
    #: only advertised when ready is True.
    ready: bool = False


#: Health probe: (name, status) -> bool. True = the server answered.
Probe = Callable[[str, ServerStatus], Awaitable[bool]]
#: FR-7.03 readiness handshake: (name, proc) -> bool. True = the server
#: speaks the protocol (e.g. answered an MCP initialize). Distinct from
#: liveness: a hung process passes no handshake.
Handshake = Callable[[str, Any], Awaitable[bool]]
#: Spawn factory: (config) -> process handle. The handle only needs
#: returncode (attribute or callable), terminate(), kill(), and wait().
Spawn = Callable[[MCPServerConfig], Awaitable[Any]]
#: Sleeper for restart backoff; inject a no-op in tests.
Sleeper = Callable[[float], Awaitable[None]]

#: FR-7.16 least privilege: the only parent environment variables a child
#: MCP server inherits. Everything else (credentials, tokens, application
#: config) is withheld; servers receive exactly config.env on top of this.
_INHERITED_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "USER", "TMPDIR", "SystemRoot", "WINDIR")


def child_env(config: MCPServerConfig) -> dict[str, str]:
    """Minimal environment for a spawned MCP server (FR-7.16)."""
    env = {key: os.environ[key] for key in _INHERITED_ENV_KEYS if key in os.environ}
    env.update(config.env)
    return env


async def _default_spawn(config: MCPServerConfig) -> Any:
    return await asyncio.create_subprocess_exec(config.command, *config.args, env=child_env(config))


class MCPProcessManager:
    """Owns MCP server subprocesses and their availability state."""

    def __init__(
        self,
        configs: Optional[list[MCPServerConfig]] = None,
        *,
        bus=None,
        health_interval_s: float = DEFAULT_HEALTH_INTERVAL_S,
        max_missed: int = DEFAULT_MAX_MISSED,
        probe: Optional[Probe] = None,
        spawn: Optional[Spawn] = None,
        sleeper: Optional[Sleeper] = None,
        handshake: Optional[Handshake] = None,
        handshake_timeout_s: float = 10.0,
    ) -> None:
        self._configs: dict[str, MCPServerConfig] = {c.name: c for c in (configs or [])}
        self._bus = bus
        self._interval = health_interval_s
        self._max_missed = max_missed
        self._probe = probe
        self._spawn = spawn or _default_spawn
        self._handshake = handshake
        self._handshake_timeout = handshake_timeout_s
        self._sleeper = sleeper or asyncio.sleep
        self._status: dict[str, ServerStatus] = {
            name: ServerStatus(name=name, tool_count=len(c.tools)) for name, c in self._configs.items()
        }
        self._procs: dict[str, Any] = {}
        self._failures: dict[str, int] = {}  # consecutive restart failures
        self._health_task: Optional[asyncio.Task] = None
        #: Availability actually published on the bus (transition-only events).
        self._available: dict[str, bool] = {}

    # -- configuration ------------------------------------------------------

    async def reload(self, configs: list[MCPServerConfig]) -> None:
        """Hot-reload server configs without interrupting healthy servers."""
        new = {c.name: c for c in configs}
        for name in list(self._configs):
            if name not in new:
                await self.stop(name)
                self._status.pop(name, None)
        self._configs = new
        for name, cfg in new.items():
            if name not in self._status:
                self._status[name] = ServerStatus(name=name, tool_count=len(cfg.tools))

    def config_names(self) -> list[str]:
        return list(self._configs)

    # -- lifecycle ------------------------------------------------------------

    async def start_all(self) -> None:
        for name in self._configs:
            await self.start(name)

    async def start(self, name: str) -> ServerStatus:
        cfg = self._configs[name]  # KeyError surfaces as error-as-text upstream
        status = self._status.setdefault(name, ServerStatus(name=name))
        status.state = STATE_STARTING
        try:
            proc = await self._spawn(cfg)
        except Exception as exc:
            status.state = STATE_FAILED
            status.last_error = f"{type(exc).__name__}: {exc}"
            self._failures[name] = self._failures.get(name, 0) + 1
            self._publish_down(name)
            return status
        self._procs[name] = proc
        status.state = STATE_RUNNING
        status.missed_checks = 0
        status.pid = getattr(proc, "pid", None)
        status.last_error = ""
        # FR-7.03: running means the process lives; ready means it speaks.
        # A failed handshake leaves the process up but advertises no tools.
        status.ready = await self._do_handshake(name, proc)
        if not status.ready:
            status.state = STATE_DEGRADED
            status.last_error = status.last_error or "protocol handshake did not complete"
            self._publish_down(name)
            return status
        self._publish_up(name)
        return status

    async def _do_handshake(self, name: str, proc: Any) -> bool:
        if self._handshake is None:
            # No protocol probe configured: process liveness is all we know.
            return True
        try:
            return await asyncio.wait_for(self._handshake(name, proc), timeout=self._handshake_timeout)
        except Exception:
            return False

    async def stop(self, name: str) -> bool:
        had_proc = self._terminate(name)
        status = self._status.get(name)
        if not had_proc and (status is None or status.state == STATE_STOPPED):
            return False
        if status is not None:
            status.state = STATE_STOPPED
            status.pid = None
        self._publish_down(name)
        return True

    def _terminate(self, name: str) -> bool:
        proc = self._procs.pop(name, None)
        if proc is None:
            return False
        try:
            proc.terminate()
        except Exception:
            pass
        return True

    async def stop_all(self) -> None:
        self.stop_health_loop()
        for name in list(self._procs):
            await self.stop(name)

    async def restart(self, name: str) -> ServerStatus:
        await self.stop(name)
        status = await self.start(name)
        status.restart_count += 1
        return status

    # -- health checks (FR-6.3.3) ---------------------------------------------

    def start_health_loop(self) -> None:
        if self._health_task is None or self._health_task.done():
            self._health_task = asyncio.create_task(self._health_loop())

    def stop_health_loop(self) -> None:
        task = self._health_task
        self._health_task = None
        if task is not None and not task.done():
            task.cancel()

    async def _health_loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            await self.health_tick()

    async def health_tick(self) -> None:
        """One round of checks; callable directly by tests."""
        for name, status in list(self._status.items()):
            if status.state not in (STATE_RUNNING, STATE_DEGRADED):
                continue
            ok = await self._check(name, status)
            if ok:
                was_degraded = status.state == STATE_DEGRADED
                status.missed_checks = 0
                status.state = STATE_RUNNING
                self._failures[name] = 0  # a healthy probe resets the streak
                if not status.ready:
                    status.ready = await self._do_handshake(name, self._procs.get(name))
                    if status.ready:
                        self._publish_up(name)
                        continue
                if was_degraded and status.ready:
                    self._publish_up(name)
                continue
            status.missed_checks += 1
            if status.missed_checks < self._max_missed:
                continue
            # Missed enough checks: degrade, take the tools away, then try to
            # restart with escalating backoff; too many failures = failed.
            status.state = STATE_DEGRADED
            status.last_error = f"unresponsive: {status.missed_checks} missed health checks"
            self._publish_down(name)
            self._failures[name] = self._failures.get(name, 0) + 1
            cfg = self._configs[name]
            if self._failures[name] > cfg.max_retries:
                status.state = STATE_FAILED
                status.last_error = f"giving up after {cfg.max_retries} restarts"
                self._terminate(name)
                continue
            delay = cfg.backoff_s * (2 ** (self._failures[name] - 1))
            await self._sleeper(delay)
            await self.restart(name)

    async def _check(self, name: str, status: ServerStatus) -> bool:
        if self._probe is not None:
            try:
                return await self._probe(name, status)
            except Exception:
                return False
        proc = self._procs.get(name)
        if proc is None:
            return False
        returncode = getattr(proc, "returncode", None)
        if callable(returncode):
            returncode = returncode()
        return returncode is None

    # -- operator surface -----------------------------------------------------

    def status(self) -> list[ServerStatus]:
        return list(self._status.values())

    def get(self, name: str) -> Optional[ServerStatus]:
        return self._status.get(name)

    def state_of(self, name: str) -> str:
        status = self._status.get(name)
        return status.state if status else STATE_STOPPED

    def unavailable_tools(self) -> set[str]:
        """Tools from servers that are not protocol-ready (FR-6.3.4, FR-7.03).

        A live-but-unready server (handshake incomplete) still counts as
        unavailable: process liveness never implies the tools work.
        """
        out: set[str] = set()
        for name, status in self._status.items():
            if status.state != STATE_RUNNING or not status.ready:
                out.update(self._configs[name].tools)
        return out

    # -- bus events -------------------------------------------------------------

    def _publish_up(self, name: str) -> None:
        if self._bus is None or self._available.get(name):
            return  # already up: transition-only event
        self._available[name] = True
        self._bus.publish("mcp_server_up", name=name, tools=list(self._configs[name].tools))

    def _publish_down(self, name: str) -> None:
        if self._bus is None or name not in self._configs or not self._available.get(name):
            return  # already down: transition-only event
        self._available[name] = False
        self._bus.publish("mcp_server_down", name=name, tools=list(self._configs[name].tools))
