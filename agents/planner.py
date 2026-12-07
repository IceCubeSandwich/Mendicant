"""Planner agent (PRD 2.1).

Sole intent generator. Reads the Goal DAG, Asset Graph, and verified
(non-retracted) findings, and enqueues prioritized work items. The intent
generation strategy is injected: LLM-driven in production, scripted in
tests. The default heuristic enqueues one enumeration intent per active
goal that has no open intents.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mitsu.db.intent_queue import enqueue_intent
from mitsu.db.models import Goal, Intent


@dataclass
class IntentDraft:
    instruction: str
    priority: int = 5
    skill_tags: list[str] = field(default_factory=list)
    allowed_mcp_categories: list[str] = field(default_factory=list)


#: Strategy: given an active goal, propose intent drafts.
Strategy = Callable[[Goal, AsyncSession], Awaitable[list[IntentDraft]]]


async def heuristic_strategy(goal: Goal, session: AsyncSession) -> list[IntentDraft]:
    return [
        IntentDraft(
            instruction=f"Work goal: {goal.title}",
            priority=5,
            skill_tags=["enumeration"],
            allowed_mcp_categories=["recon"],
        )
    ]


class Planner:
    def __init__(self, strategy: Optional[Strategy] = None) -> None:
        self._strategy = strategy or heuristic_strategy

    async def plan_once(self, session: AsyncSession) -> int:
        """Enqueue intents for active goals that have no open work.

        Returns the number of intents enqueued. The caller decides when to
        stop calling (queue drained, no new work proposed).
        """
        goals = (await session.execute(select(Goal).where(Goal.status == "active"))).scalars().all()
        enqueued = 0
        for goal in goals:
            open_intents = (
                await session.execute(
                    select(func.count())
                    .select_from(Intent)
                    .where(Intent.goal_id == goal.id, Intent.status.in_(["queued", "running"]))
                )
            ).scalar_one()
            if open_intents > 0:
                continue
            drafts = await self._strategy(goal, session)
            for draft in drafts:
                await enqueue_intent(
                    session,
                    draft.instruction,
                    goal_id=goal.id,
                    priority=draft.priority,
                    skill_tags=draft.skill_tags,
                    allowed_mcp_categories=draft.allowed_mcp_categories,
                )
                enqueued += 1
        return enqueued
