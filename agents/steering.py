"""Root-chat steering and live engagement control (Phase 6.1, FR-6.1.x).

The Root Orchestrator's natural-language surface. Every non-command line
typed in the TUI is classified (prompt-driven, strict JSON, chat fallback on
parse failure) into a structured SteeringAction; free text never mutates
scope or goals directly (FR-6.1.2). Mutations render a confirmation card and
apply only on operator confirm (FR-6.1.3); every input lands in
steering_events for audit (FR-6.1.4); confirmed scope updates swap the shared
EngagementScope in place under a lock so all running workers see them
immediately (FR-6.1.5).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from mitsu.db.models import Goal, SteeringEvent

from .llm import LLMCallable
from .scope import EngagementScope

#: Classification kinds (FR-6.1.1).
CLASS_CHAT = "chat"
CLASS_STEER_SCOPE = "steer_scope"
CLASS_STEER_OBJECTIVE = "steer_objective"
CLASS_COMMAND_EQUIV = "command_equiv"
CLASS_UNSAFE = "unsafe"
CLASSIFICATIONS = (CLASS_CHAT, CLASS_STEER_SCOPE, CLASS_STEER_OBJECTIVE, CLASS_COMMAND_EQUIV, CLASS_UNSAFE)

#: Classification prompt. The schema is strict; the LLM must answer with a
#: single JSON object and nothing else. Kept short for token efficiency
#: (FR-6.1.8).
_CLASSIFY_PROMPT = """You are the routing layer of an authorized red-teaming console.
Classify the operator's line into exactly one kind and emit ONE JSON object:
- chat: answer or acknowledge; JSON: {"kind":"chat","summary":"<reply text>"}
- steer_scope: change authorized scope. JSON: {"kind":"steer_scope","summary":"<one line>","allowed_networks":[...],"allowed_domains":[...],"denied_targets":[...]}
  (full replacement sets; omit keys that stay unchanged)
- steer_objective: add/reprioritize/close goals. JSON: {"kind":"steer_objective","summary":"<one line>","goals":[{"title":"...","description":"...","completion_criteria":{...}}]}
- command_equiv: prose that means a slash command. JSON: {"kind":"command_equiv","command":"/agent list"}
- unsafe: out-of-scope or destructive without approval intent. JSON: {"kind":"unsafe","reason":"<why refused>"}

Operator line:
"""


@dataclass
class SteeringGoal:
    title: str
    description: str = ""
    completion_criteria: dict[str, Any] = field(default_factory=dict)


@dataclass
class SteeringAction:
    """Validated structured action (FR-6.1.2)."""

    kind: str = CLASS_CHAT
    summary: str = ""
    #: steer_scope: full replacement sets (None = leave unchanged).
    allowed_networks: Optional[list[str]] = None
    allowed_domains: Optional[list[str]] = None
    denied_targets: Optional[list[str]] = None
    #: steer_objective
    goals: list[SteeringGoal] = field(default_factory=list)
    #: command_equiv
    command: str = ""
    #: unsafe
    reason: str = ""

    def __post_init__(self) -> None:
        if self.kind not in CLASSIFICATIONS:
            raise ValueError(f"unknown steering classification {self.kind!r}")
        if self.kind == CLASS_STEER_SCOPE:
            for cidr in self.allowed_networks or []:
                EngagementScope(allowed_networks=[cidr])  # raises on invalid CIDR
            for target in self.denied_targets or []:
                if not str(target).strip():
                    raise ValueError("denied_targets must not contain empty entries")
        if self.kind == CLASS_STEER_OBJECTIVE and not self.goals:
            raise ValueError("steer_objective requires at least one goal")

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind, "summary": self.summary}
        if self.kind == CLASS_STEER_SCOPE:
            out["allowed_networks"] = self.allowed_networks
            out["allowed_domains"] = self.allowed_domains
            out["denied_targets"] = self.denied_targets
        elif self.kind == CLASS_STEER_OBJECTIVE:
            out["goals"] = [
                {
                    "title": g.title,
                    "description": g.description,
                    "completion_criteria": g.completion_criteria,
                }
                for g in self.goals
            ]
        elif self.kind == CLASS_COMMAND_EQUIV:
            out["command"] = self.command
        elif self.kind == CLASS_UNSAFE:
            out["reason"] = self.reason
        return out

    @staticmethod
    def from_json(data: dict[str, Any]) -> "SteeringAction":
        goals = [
            SteeringGoal(
                title=str(g.get("title", "")).strip(),
                description=str(g.get("description", "")),
                completion_criteria=dict(g.get("completion_criteria") or {}),
            )
            for g in data.get("goals") or []
        ]
        action = SteeringAction(
            kind=str(data.get("kind", CLASS_CHAT)),
            summary=str(data.get("summary", "")),
            allowed_networks=_opt_str_list(data.get("allowed_networks")),
            allowed_domains=_opt_str_list(data.get("allowed_domains")),
            denied_targets=_opt_str_list(data.get("denied_targets")),
            goals=goals,
            command=str(data.get("command", "")),
            reason=str(data.get("reason", "")),
        )
        if action.kind == CLASS_STEER_OBJECTIVE and any(not g.title for g in action.goals):
            raise ValueError("steer_objective goals require a title")
        if action.kind == CLASS_COMMAND_EQUIV and not action.command.startswith("/"):
            raise ValueError("command_equiv must produce a slash command")
        return action


def _opt_str_list(value: Any) -> Optional[list[str]]:
    if value is None:
        return None
    return [str(v) for v in value]


async def classify(llm: Optional[LLMCallable], text: str) -> SteeringAction:
    """FR-6.1.1: prompt-driven classification with chat fallback.

    Any LLM failure, malformed JSON, or schema violation degrades to a chat
    action carrying the operator's line (never blocks the TUI).
    """
    if llm is None:
        return SteeringAction(kind=CLASS_CHAT, summary=text)
    try:
        raw = await llm(_CLASSIFY_PROMPT + text)
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("classifier returned a non-object")
        return SteeringAction.from_json(data)
    except Exception:
        return SteeringAction(kind=CLASS_CHAT, summary=text)


def render_card(action: SteeringAction, scope: EngagementScope) -> str:
    """FR-6.1.3: compact textual diff of what a mutation changes."""
    lines = [f"confirm scope change: {action.summary}" if action.kind == CLASS_STEER_SCOPE else f"confirm objective change: {action.summary}"]
    if action.kind == CLASS_STEER_SCOPE:
        for label, current, new in (
            ("allowed_networks", scope.allowed_networks, action.allowed_networks),
            ("allowed_domains", scope.allowed_domains, action.allowed_domains),
            ("denied_targets", scope.denied_targets, action.denied_targets),
        ):
            if new is None:
                continue
            removed = sorted(set(current) - set(new))
            added = sorted(set(new) - set(current))
            lines.append(f"  {label}:")
            if not removed and not added:
                lines.append("    (unchanged)")
            for item in removed:
                lines.append(f"    - {item}")
            for item in added:
                lines.append(f"    + {item}")
    elif action.kind == CLASS_STEER_OBJECTIVE:
        for goal in action.goals:
            lines.append(f"  + goal: {goal.title}")
            if goal.description:
                lines.append(f"      {goal.description}")
    lines.append("type y to apply, n to discard (or /confirm, /cancel)")
    return "\n".join(lines)


class SteeringEngine:
    """Classifies operator input, persists audit rows, applies confirmed changes.

    Holds the EngagementScope instance the fleet runs against; confirmed
    scope updates replace it in place under an asyncio lock (FR-6.1.5).
    One confirmation may be pending at a time; a new mutation request while
    one is pending is told to settle the first.
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker,
        scope: EngagementScope,
        llm: Optional[LLMCallable] = None,
        bus=None,
    ) -> None:
        self._sf = session_factory
        self._scope = scope
        self._llm = llm
        self._bus = bus
        self._lock = asyncio.Lock()
        self._pending_id: Optional[str] = None

    @property
    def scope(self) -> EngagementScope:
        return self._scope

    @property
    def has_pending(self) -> bool:
        return self._pending_id is not None

    async def handle_input(self, text: str) -> str:
        """Classify one operator line; returns the root> response text."""
        action = await classify(self._llm, text)
        async with self._sf() as session:
            event = SteeringEvent(
                operator_input=text,
                classification=action.kind,
                action=action.to_json(),
            )
            session.add(event)
            await session.commit()
            event_id = event.id

        if self._bus is not None:
            self._bus.publish("steering_classified", classification=action.kind, input=text)

        if action.kind == CLASS_CHAT:
            return action.summary or "acknowledged"
        if action.kind == CLASS_COMMAND_EQUIV:
            return f"run: {action.command}"
        if action.kind == CLASS_UNSAFE:
            return f"refused: {action.reason or 'unsafe request'}"
        # Mutations need confirmation before anything is applied.
        if self._pending_id is not None:
            return "a steering change is already awaiting confirmation; settle it with y/n first"
        self._pending_id = event_id
        return render_card(action, self._scope)

    async def confirm(self, apply: bool, operator: str = "operator") -> str:
        """Settle the pending mutation: apply or discard, update the audit row."""
        event_id = self._pending_id
        if event_id is None:
            return "no steering change awaiting confirmation"
        self._pending_id = None
        async with self._sf() as session:
            event = (
                await session.execute(select(SteeringEvent).where(SteeringEvent.id == event_id))
            ).scalar_one_or_none()
            if event is None:  # pragma: no cover - defensive
                return "steering event vanished"
            action = SteeringAction.from_json(event.action)
            if not apply:
                event.confirmed = False
                event.applied = False
                await session.commit()
                return f"discarded: {action.summary}"
            applied = await self._apply(session, action)
            event.confirmed = True
            event.applied = applied
            await session.commit()
        if self._bus is not None:
            self._bus.publish("steering_applied", classification=action.kind, applied=applied)
        return f"applied: {action.summary}" if applied else f"applied with warnings: {action.summary}"

    async def _apply(self, session, action: SteeringAction) -> bool:
        if action.kind == CLASS_STEER_SCOPE:
            async with self._lock:
                new_networks = (
                    action.allowed_networks
                    if action.allowed_networks is not None
                    else self._scope.allowed_networks
                )
                new_domains = (
                    action.allowed_domains
                    if action.allowed_domains is not None
                    else self._scope.allowed_domains
                )
                new_denied = (
                    action.denied_targets
                    if action.denied_targets is not None
                    else self._scope.denied_targets
                )
                self._scope.replace(
                    allowed_networks=new_networks,
                    allowed_domains=new_domains,
                    denied_targets=new_denied,
                )
            return True
        if action.kind == CLASS_STEER_OBJECTIVE:
            for goal in action.goals:
                existing = (
                    await session.execute(select(Goal).where(Goal.title == goal.title))
                ).scalar_one_or_none()
                if existing is None:
                    session.add(
                        Goal(
                            title=goal.title,
                            description=goal.description or None,
                            completion_criteria=goal.completion_criteria,
                        )
                    )
                else:
                    existing.description = goal.description or existing.description
                    if goal.completion_criteria:
                        existing.completion_criteria = goal.completion_criteria
            await session.flush()
            return True
        return False
