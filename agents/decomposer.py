"""Goal Decomposer agent (PRD 2.1).

Translates the operator's objectives and rules of engagement into a scoped
Goal DAG stored in PostgreSQL. Uses an LLM callable when available; falls
back to a single-goal heuristic so the fleet runs headless in tests and in
degraded mode.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from mitsu.db.models import Goal

from .llm import LLMCallable

_DECOMPOSE_PROMPT = """Break the following engagement objective into a small Goal DAG.
Rules of engagement: {rules}
Objective: {objective}

Respond with JSON only:
{{"goals": [{{"title": str, "description": str, "completion_criteria": {{...}},
             "subgoals": [{{"title": str, "description": str, "completion_criteria": {{...}}}}]}}]}}"""


class GoalDecomposer:
    def __init__(self, llm: Optional[LLMCallable] = None) -> None:
        self._llm = llm

    async def decompose(
        self,
        session: AsyncSession,
        objective: str,
        rules_of_engagement: Optional[str] = None,
    ) -> list[Goal]:
        """Create the Goal DAG. Returns the top-level goals."""
        raw = self._default_plan(objective)
        if self._llm is not None:
            text = await self._llm(
                _DECOMPOSE_PROMPT.format(rules=rules_of_engagement or "authorized scope only", objective=objective)
            )
            parsed = _extract_json(text)
            if parsed and isinstance(parsed.get("goals"), list) and parsed["goals"]:
                raw = parsed["goals"]

        goals: list[Goal] = []
        for node in raw:
            goals.append(await self._insert_goal(session, node, parent_id=None))
        await session.commit()
        return goals

    async def _insert_goal(self, session: AsyncSession, node: dict, parent_id: Optional[str]) -> Goal:
        goal = Goal(
            parent_id=parent_id,
            title=str(node.get("title") or "unnamed goal"),
            description=node.get("description"),
            completion_criteria=node.get("completion_criteria") or {},
        )
        session.add(goal)
        await session.flush()
        for child in node.get("subgoals") or []:
            await self._insert_goal(session, child, parent_id=goal.id)
        return goal

    @staticmethod
    def _default_plan(objective: str) -> list[dict[str, Any]]:
        return [
            {
                "title": objective,
                "description": "Top-level engagement objective",
                "completion_criteria": {"all_intents_completed": True},
                "subgoals": [],
            }
        ]


def _extract_json(text: str) -> Optional[dict]:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
