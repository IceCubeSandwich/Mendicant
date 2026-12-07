"""AgentFactory (FR-2.2, FR-2.3).

Root tool surface for dynamic agent management. Phase 4 hosts worker
specialists; the other five roles stay static fleet members.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy.ext.asyncio import async_sessionmaker

from mitsu.db import registry
from mitsu.db.models import AgentRecord
from mitsu.providers.pool import LLMProfilePool

from .llm import resolve_binding
from .runtime_fleet import FleetRuntime
from .spec import ROLE_WORKER, AgentSpec, default_worker_spec


class AgentFactory:
    def __init__(
        self,
        *,
        runtime: FleetRuntime,
        session_factory: async_sessionmaker,
        pool: LLMProfilePool,
    ) -> None:
        self._runtime = runtime
        self._sf = session_factory
        self._pool = pool

    async def create_agent(self, spec: AgentSpec) -> AgentRecord:
        """FR-2.2/FR-2.4: validate, persist, and hot-register a new agent."""
        if spec.role != ROLE_WORKER:
            raise ValueError(f"dynamic creation supports workers only, got {spec.role!r}")
        if spec.llm_profile_id is not None:
            # Fail fast on bindings that do not resolve (FR-3.7).
            resolve_binding(spec.llm_profile_id, self._pool)
        async with self._sf() as session:
            record = await registry.register_agent(session, spec)
        await self._runtime.add_worker(spec)
        return record

    async def list_agents(self, include_stopped: bool = True) -> list[AgentRecord]:
        async with self._sf() as session:
            return await registry.list_agents(session, include_stopped=include_stopped)

    async def stop_agent(self, name: str) -> bool:
        stopped = await self._runtime.stop_worker(name)
        async with self._sf() as session:
            await registry.set_agent_status(session, name, "stopped")
        return stopped

    async def rebind_llm(self, name: str, target: str) -> None:
        """FR-2.3 /agent llm: 'global' clears the pin, otherwise validate it."""
        profile_id: Optional[str]
        if target == "global":
            profile_id = None
        else:
            profile, source = resolve_binding(target, self._pool)
            profile_id = source  # keep the validated canonical form
        spec = self._runtime.agent_spec(name)
        if spec is not None:
            spec.llm_profile_id = profile_id
        async with self._sf() as session:
            await registry.rebind_agent_llm(session, name, profile_id)

    async def scale_workers(self, n: int) -> None:
        """FR-2.3 /workers N: grow or shrink the default worker pool."""
        if n < 0:
            raise ValueError("worker count must be >= 0")
        current = set(self._runtime.worker_names)
        want = {f"worker_{i}" for i in range(1, n + 1)}
        for name in sorted(want - current):
            await self.create_agent(default_worker_spec(int(name.split("_")[1])))
        for name in sorted(current - want):
            await self.stop_agent(name)
