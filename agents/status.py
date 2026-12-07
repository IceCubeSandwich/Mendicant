"""Multi-Agent Status tracker (PRD 5.1, Status Bar / Drawer).

Aggregates the live state of every registered agent: idle, running
(plus the active intent id), awaiting_approval (blocked on a pending HITL
card), or error. Effective LLM binding shows the pinned profile or the
inherited global pool, annotated with live pool cooldown state.

State is derived from PostgreSQL (intents + tool_approvals), the AgentRegistry,
and the LLM pool snapshot; the TUI refreshes it on a throttle and on bus
events instead of polling per keystroke.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mitsu.db.models import AgentRecord, Intent, ToolApproval

#: Agent states shown in the status bar.
STATE_IDLE = "idle"
STATE_RUNNING = "running"
STATE_AWAITING = "awaiting_approval"
STATE_ERROR = "error"
STATE_STOPPED = "stopped"


@dataclass
class AgentStatus:
    name: str
    role: str
    state: str
    #: Effective LLM surface: pinned profile id or "global:<pool_id>".
    llm: str
    #: Pool annotation such as "cooldown=rate_limit(42s)" or "".
    llm_note: str = ""
    active_intent_id: Optional[str] = None
    dynamic: bool = False
    error: Optional[str] = None

    def line(self) -> str:
        parts = [f"{self.name}({self.state})", self.llm + self.llm_note]
        if self.active_intent_id:
            parts.append(f"intent={self.active_intent_id[:8]}")
        if self.error:
            parts.append(f"error={self.error}")
        return " ".join(parts)


@dataclass
class StatusSnapshot:
    agents: list[AgentStatus] = field(default_factory=list)
    #: FR-6.1.6: true while the fleet is paused (no new intent claims).
    paused: bool = False

    def render(self) -> str:
        banner = "[fleet paused] " if self.paused else ""
        if not self.agents:
            return banner + "no agents registered"
        return banner + "  ".join(a.line() for a in self.agents if a.state != STATE_STOPPED)

    def drawer(self) -> str:
        """Full multi-line view for the expandable drawer."""
        lines = ["AGENT                ROLE                STATE              LLM                 INTENT"]
        for a in self.agents:
            intent = (a.active_intent_id or "-")[:8]
            lines.append(
                f"{a.name:20s}{a.role:20s}{a.state:19s}{a.llm + a.llm_note:20s}{intent}"
            )
        return "\n".join(lines)


class AgentStatusTracker:
    """Builds StatusSnapshots from the database plus pool/runtime state."""

    def __init__(self, *, session_factory, pool=None, runtime=None, bindings=None) -> None:
        self._sf = session_factory
        self._pool = pool
        self._runtime = runtime
        #: FR-6.4.4: when given, unbound agents render as
        #: `global:<ref> -> <resolved profile>` with live cooldown notes.
        self._bindings = bindings or getattr(runtime, "bindings", None)
        #: Last worker error surfaced from the runtime, by agent name.
        self._last_errors: dict[str, str] = {}

    def note_error(self, agent_name: str, message: str) -> None:
        self._last_errors[agent_name] = message

    def clear_error(self, agent_name: str) -> None:
        self._last_errors.pop(agent_name, None)

    async def snapshot(self) -> StatusSnapshot:
        pool_status = self._pool.status() if self._pool is not None else {}
        async with self._sf() as session:
            records = (
                await session.execute(select(AgentRecord).order_by(AgentRecord.created_at.asc()))
            ).scalars().all()
            running: dict[str, Intent] = {}
            rows = (
                await session.execute(select(Intent).where(Intent.status == "running"))
            ).scalars().all()
            for intent in rows:
                if intent.worker_id:
                    running[intent.worker_id] = intent
            awaiting: set[str] = set()
            pending = (
                await session.execute(
                    select(ToolApproval).where(ToolApproval.status == "pending")
                )
            ).scalars().all()
            unknown_ids = {
                a.intent_id
                for a in pending
                if a.intent_id and a.intent_id not in {i.id for i in rows}
            }
            extra: list[Intent] = []
            if unknown_ids:
                extra = (
                    await session.execute(select(Intent).where(Intent.id.in_(unknown_ids)))
                ).scalars().all()
            by_id = {i.id: i for i in list(rows) + extra}
            for approval in pending:
                intent = by_id.get(approval.intent_id or "")
                if intent is not None and intent.worker_id:
                    awaiting.add(intent.worker_id)

        snap = StatusSnapshot(
            paused=bool(self._runtime is not None and getattr(self._runtime, "paused", False))
        )
        for record in records:
            state = STATE_STOPPED if record.status == "stopped" else STATE_IDLE
            active_intent = None
            # A worker blocked in the HITL gate still holds its intent as
            # "running", so awaiting_approval takes precedence for display.
            if record.name in awaiting:
                state = STATE_AWAITING
                if record.name in running:
                    active_intent = running[record.name].id
            elif record.name in running:
                state = STATE_RUNNING
                active_intent = running[record.name].id
            error = self._last_errors.get(record.name)
            if error and state == STATE_IDLE:
                state = STATE_ERROR
            llm, note = self._effective_llm(record, pool_status)
            snap.agents.append(
                AgentStatus(
                    name=record.name,
                    role=record.role,
                    state=state,
                    llm=llm,
                    llm_note=note,
                    active_intent_id=active_intent,
                    dynamic=bool(record.name and record.role == "worker"),
                    error=error if state == STATE_ERROR else None,
                )
            )
        return snap

    def _effective_llm(self, record: AgentRecord, pool_status: dict) -> tuple[str, str]:
        if record.llm_profile_id:
            profile_id = record.llm_profile_id.removeprefix("profile:")
            llm = f"profile:{profile_id}"
        elif self._bindings is not None:
            # FR-6.4.4: show the active reference and the profile it
            # currently resolves to (lazy, so cooldown failover shows up).
            profile, source = self._bindings.resolve(None)
            ref = self._bindings.active_ref or source
            llm = f"global:{ref} -> {profile.id}"
            profile_id = profile.id
        elif self._pool is not None:
            llm = f"global:{self._pool.pool_id or 'default'}"
            profile_id = self._pool.profiles[0].id if self._pool.profiles else None
        else:
            llm = "global"
            profile_id = None
        note = ""
        if profile_id and profile_id in pool_status:
            st = pool_status[profile_id]
            if st.get("cooldown_kind"):
                note = f"[{st['cooldown_kind']} {st['cooldown_remaining_s']:.0f}s]"
        return llm, note
