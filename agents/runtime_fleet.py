"""FleetRuntime: continuously running worker loops with dynamic membership.

Phase 3 ran workers as a fixed gather per engagement round. Phase 4 keeps
workers alive as asyncio tasks so the operator can spawn, stop, rebind, and
scale workers mid-session (FR-2.3, FR-2.4) without restarting the platform.
"""

from __future__ import annotations

import asyncio
import contextlib

from sqlalchemy.ext.asyncio import async_sessionmaker

from .hitl import ApprovalGate
from .scope import EngagementScope
from .skill_manager import SkillManager
from .spec import ROLE_WORKER, AgentSpec
from .worker import ToolExecutor, WorkerAgent, default_resolver


class FleetRuntime:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker,
        scope: EngagementScope,
        gate: ApprovalGate,
        executor: ToolExecutor | None = None,
        skill_manager: SkillManager | None = None,
        poll_interval: float = 0.05,
        bus=None,
        on_error=None,
        on_ok=None,
        bindings=None,
        policy=None,
    ) -> None:
        self._sf = session_factory
        self._scope = scope
        self._gate = gate
        self._executor = executor
        self._skill_manager = skill_manager
        self._poll = poll_interval
        #: FR-7.20: workers check the policy center before external actions.
        self._policy = policy
        #: FR-6.4.1: runtime-held global active LLM reference. Unbound agents
        #: resolve through it per call; activation needs no restart (FR-6.4.3).
        self._bindings = bindings
        self._bus = bus
        #: on_error(agent_name, message): surfaces worker faults to the
        #: status tracker without killing the task (NFR 5.3). on_ok clears
        #: the fault after the next successful run.
        self._on_error = on_error
        self._on_ok = on_ok
        self._tasks: dict[str, asyncio.Task] = {}
        self._specs: dict[str, AgentSpec] = {}
        self._running = False
        #: FR-6.1.6: paused fleets stop claiming new intents; workers drain to
        #: idle and keep polling this flag until resumed.
        self._paused = False

    @property
    def running(self) -> bool:
        return self._running

    @property
    def paused(self) -> bool:
        return self._paused

    async def pause(self) -> None:
        """Halt new intent claims without cancelling in-flight work."""
        if not self._paused:
            self._paused = True
            if self._bus is not None:
                self._bus.publish("fleet_paused")

    async def resume(self) -> None:
        self._paused = False
        if self._bus is not None:
            self._bus.publish("fleet_resumed")

    @property
    def worker_names(self) -> list[str]:
        return list(self._tasks)

    def agent_spec(self, name: str) -> AgentSpec | None:
        return self._specs.get(name)

    @property
    def bindings(self):
        return self._bindings

    def resolve_llm(self, spec: AgentSpec):
        """Effective (profile, source) for an agent's next LLM call.

        Raises BindingResolutionError for pinned profiles that no longer
        exist; unbound agents follow the active reference, re-resolved on
        every call so cooldown failover applies immediately.
        """
        if self._bindings is None:
            raise ValueError("no binding manager configured")
        return self._bindings.resolve(spec.llm_profile_id)

    async def start(self) -> None:
        self._running = True

    async def add_worker(self, spec: AgentSpec) -> None:
        """FR-2.4 hot registration: the new worker competes for intents immediately."""
        if spec.role != ROLE_WORKER:
            raise ValueError(f"FleetRuntime only hosts workers, got role {spec.role!r}")
        if spec.name in self._tasks:
            raise ValueError(f"worker {spec.name!r} already running")
        if self._skill_manager is not None:
            resolver = await self._skill_manager.resolver_for(spec)
        else:
            resolver = default_resolver
        agent = WorkerAgent(
            scope=self._scope,
            gate=self._gate,
            resolver=resolver,
            executor=self._executor,
            claim_categories=spec.allowed_mcp_categories or None,
            on_error=self._on_error,
            on_ok=self._on_ok,
            policy=self._policy,
        )
        self._specs[spec.name] = spec
        self._tasks[spec.name] = asyncio.create_task(self._worker_loop(agent, spec))
        if self._bus is not None:
            self._bus.publish("worker_started", name=spec.name, role=spec.role)

    async def _worker_loop(self, agent: WorkerAgent, spec: AgentSpec) -> None:
        # Fault isolation (NFR 5.3): a transient DB or tool error must never
        # kill the worker task or its siblings.
        while self._running:
            if self._paused:
                await asyncio.sleep(self._poll)
                continue
            try:
                async with self._sf() as session:
                    progressed = await agent.run_once(session, spec.name)
                if not progressed:
                    await asyncio.sleep(self._poll)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._on_error is not None:
                    try:
                        self._on_error(spec.name, f"{type(exc).__name__}: {exc}")
                    except Exception:
                        pass
                await asyncio.sleep(self._poll * 4)

    async def stop_worker(self, name: str) -> bool:
        task = self._tasks.pop(name, None)
        self._specs.pop(name, None)
        if task is None:
            return False
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        if self._bus is not None:
            self._bus.publish("worker_stopped", name=name)
        return True

    async def wait_quiet(self, timeout: float = 30.0, idle_rounds: int = 3) -> None:
        """Wait until the queue stays empty for `idle_rounds` consecutive polls."""
        from mitsu.db.intent_queue import queue_counts

        idle = 0
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            async with self._sf() as session:
                counts = await queue_counts(session)
            open_work = counts.get("queued", 0) + counts.get("running", 0)
            if open_work == 0:
                idle += 1
                if idle >= idle_rounds:
                    return
            else:
                idle = 0
            await asyncio.sleep(self._poll)
        raise TimeoutError("fleet did not reach a quiet state in time")

    async def stop(self) -> None:
        self._running = False
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        self._specs.clear()
