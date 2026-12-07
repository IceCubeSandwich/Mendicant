"""Root Orchestrator (PRD 1.5, 2.1).

Owns the engagement: receives the operator objective, drives the Goal
Decomposer, Planner, and Worker pool to completion, then invokes the
Report Writer. Headless in Phase 3; the TUI chat/steering layer lands in
Phase 4.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mitsu.db.intent_queue import queue_counts
from mitsu.db.models import Goal, Intent, ToolApproval, ToolExecution

from .decomposer import GoalDecomposer
from .planner import Planner
from .report import ReportWriter
from .worker import WorkerAgent


@dataclass
class EngagementResult:
    goals: int = 0
    intents_completed: int = 0
    intents_failed: int = 0
    intents_retracted: int = 0
    blocked_by_scope: int = 0
    approvals: int = 0
    report: str = ""


class RootOrchestrator:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker,
        decomposer: GoalDecomposer,
        planner: Planner,
        report_writer: ReportWriter,
        workers: list[WorkerAgent],
        scope_summary: str = "",
        max_rounds: int = 50,
        runtime: "FleetRuntime | None" = None,
    ) -> None:
        self._sf = session_factory
        self._decomposer = decomposer
        self._planner = planner
        self._report_writer = report_writer
        self._workers = workers
        self._scope_summary = scope_summary
        self._max_rounds = max_rounds
        #: Phase 4: when set, workers run as a persistent runtime so agents
        #: can be spawned/rebound mid-session while the engagement is live.
        self._runtime = runtime

    async def run_engagement(
        self,
        objective: str,
        rules_of_engagement: Optional[str] = None,
    ) -> EngagementResult:
        async with self._sf() as session:
            goals = await self._decomposer.decompose(session, objective, rules_of_engagement)
        if not goals:
            raise RuntimeError("decomposer produced no goals")

        if self._runtime is not None:
            await self._runtime.start()
        try:
            for _ in range(self._max_rounds):
                async with self._sf() as session:
                    enqueued = await self._planner.plan_once(session)
                await self._drain_workers()
                async with self._sf() as session:
                    await self._update_goal_completion(session)
                    counts = await queue_counts(session)
                open_work = counts.get("queued", 0) + counts.get("running", 0)
                if open_work == 0 and enqueued == 0:
                    break
        finally:
            if self._runtime is not None:
                await self._runtime.stop()

        result = await self._collect_result(objective)
        return result

    async def _drain_workers(self) -> None:
        if self._runtime is not None:
            await self._runtime.wait_quiet()
            return
        async def loop(worker: WorkerAgent, worker_id: str) -> None:
            # Each claim gets a fresh session: claim uses session.begin(),
            # and any read on the same session would collide with it.
            while True:
                async with self._sf() as session:
                    progressed = await worker.run_once(session, worker_id)
                if not progressed:
                    return

        await asyncio.gather(
            *(loop(worker, f"worker_{i}") for i, worker in enumerate(self._workers))
        )

    @staticmethod
    async def _update_goal_completion(session: AsyncSession) -> None:
        """Mark goals completed when they have intents and none remain open."""
        goals = (await session.execute(select(Goal).where(Goal.status == "active"))).scalars().all()
        for goal in goals:
            open_intents = (
                await session.execute(
                    select(func.count())
                    .select_from(Intent)
                    .where(Intent.goal_id == goal.id, Intent.status.in_(["queued", "running"]))
                )
            ).scalar_one()
            total = (
                await session.execute(
                    select(func.count()).select_from(Intent).where(Intent.goal_id == goal.id)
                )
            ).scalar_one()
            if total > 0 and open_intents == 0:
                await session.execute(
                    update(Goal).where(Goal.id == goal.id).values(status="completed")
                )
        await session.commit()

    async def _collect_result(self, objective: str) -> EngagementResult:
        async with self._sf() as session:
            counts = await queue_counts(session)
            blocked = (
                await session.execute(
                    select(func.count())
                    .select_from(ToolExecution)
                    .where(ToolExecution.blocked_by_scope.is_(True))
                )
            ).scalar_one()
            approvals = (
                await session.execute(select(func.count()).select_from(ToolApproval))
            ).scalar_one()
            report = await self._report_writer.write_report(
                session, objective=objective, scope_summary=self._scope_summary
            )
        return EngagementResult(
            goals=1,
            intents_completed=counts.get("completed", 0),
            intents_failed=counts.get("failed", 0),
            intents_retracted=counts.get("retracted", 0),
            blocked_by_scope=blocked,
            approvals=approvals,
            report=report,
        )
