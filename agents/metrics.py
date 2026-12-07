"""Metrics collector behind the /metrics dashboard panel (PRD 5.2).

Aggregates live from PostgreSQL plus the LLM pool's in-memory status:
- engagement and goal progress
- two-graph counters
- findings breakdown by severity (verified only; retracted counted separately)
- LLM pool and cost telemetry per profile
- MCP and safety stats (invocations, top tools, durations, scope blocks)
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import async_sessionmaker

from mitsu.db.models import (
    AssetNode,
    Evidence,
    Finding,
    Goal,
    Intent,
    LLMUsageEvent,
    ToolApproval,
    ToolExecution,
)


@dataclass
class ProfileMetrics:
    profile_id: str
    calls: int = 0
    failures: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    #: FR-8.02: None means "no data" (no costed events), never fake zero.
    cost_usd: Optional[float] = None
    #: FR-8.02: None until the first event exists.
    avg_latency_ms: Optional[float] = None
    #: FR-8.03/8.08: what actually happened most recently on this profile.
    last_served_at: Optional[datetime] = None
    last_error_class: Optional[str] = None
    cooldown_kind: Optional[str] = None
    cooldown_remaining_s: float = 0.0


@dataclass
class MetricsSnapshot:
    #: FR-8.04: freshness stamps. `source` is "hybrid": aggregates come
    #: from the PostgreSQL snapshot, counters from live bus deltas.
    captured_at: Optional[datetime] = None
    age_s: float = 0.0
    stale: bool = False
    source: str = "hybrid"
    goals_active: int = 0
    goals_completed: int = 0
    asset_counts: dict[str, int] = field(default_factory=dict)
    intent_counts: dict[str, int] = field(default_factory=dict)
    findings_by_severity: dict[str, int] = field(default_factory=dict)
    retracted_findings: int = 0
    evidence_items: int = 0
    tool_invocations: int = 0
    tool_avg_duration_ms: float = 0.0
    tool_success: int = 0
    tool_errors: int = 0
    scope_blocks: int = 0
    approvals_pending: int = 0
    #: G-6: domain-event counters maintained from bus deltas (no PG query).
    event_counts: dict[str, int] = field(default_factory=dict)
    top_tools: list[tuple[str, int]] = field(default_factory=list)
    #: FR-6.3.7: MCP server section (name, state, restarts).
    mcp_servers: list[tuple[str, str, int]] = field(default_factory=list)
    mcp_unavailable_tools: int = 0
    profiles: list[ProfileMetrics] = field(default_factory=list)
    #: FR-8.07: configured ceilings + current window usage (+ warning).
    usage_limits: dict[str, Any] = field(default_factory=dict)
    #: FR-8.08: failure taxonomy rollup from usage events.
    error_classes: dict[str, int] = field(default_factory=dict)


class MetricsCollector:
    """Aggregates the /metrics snapshot, with a TTL cache for the TUI panel.

    NFR 5.3: dashboard polls hit PostgreSQL at most once per `min_interval_s`;
    faster refreshers receive the cached snapshot. Event-driven deltas come
    from the bus; heavy aggregates stay throttled.
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker,
        pool,
        min_interval_s: float = 0.0,
        mcp=None,
        bus=None,
        stale_after_s: float = 5.0,
    ) -> None:
        self._sf = session_factory
        self._pool = pool
        self._min_interval = min_interval_s
        self._mcp = mcp
        self._stale_after_s = stale_after_s
        self._cached: Optional[MetricsSnapshot] = None
        self._cached_at: float = 0.0
        self.query_count = 0  # diagnostics: PG round-trips served
        #: G-6: event-driven counters. `bus` deltas update these between
        #: polls, so the dashboard reflects domain events without waiting
        #: for the next TTL window.
        self._event_counts: dict[str, int] = defaultdict(int)
        self._live_pending_approvals: Optional[int] = None
        self._unsubscribe = None
        if bus is not None:
            self._unsubscribe = bus.subscribe(self._on_event)

    def _on_event(self, event) -> None:
        self._event_counts[event.kind] += 1
        if event.kind == "approval_requested":
            self._live_pending_approvals = (self._live_pending_approvals or 0) + 1
        elif event.kind == "approval_decided":
            if self._live_pending_approvals is not None:
                self._live_pending_approvals = max(0, self._live_pending_approvals - 1)

    def close(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    async def collect(self, force: bool = False) -> MetricsSnapshot:
        import time

        now = time.monotonic()
        if (
            not force
            and self._cached is not None
            and self._min_interval > 0
            and now - self._cached_at < self._min_interval
        ):
            # FR-8.04: the cached snapshot reports its own age and stale
            # status instead of silently pretending to be fresh.
            cached = self._cached
            cached.age_s = now - self._cached_at
            cached.stale = cached.age_s > self._stale_after_s
            return cached
        self.query_count += 1
        snap = await self._collect()
        snap.captured_at = datetime.now(timezone.utc)
        self._cached = snap
        self._cached_at = now
        return snap

    async def _collect(self) -> MetricsSnapshot:
        snap = MetricsSnapshot()
        async with self._sf() as session:
            snap.goals_active, snap.goals_completed = await self._goal_counts(session)
            snap.asset_counts = await self._asset_counts(session)
            snap.intent_counts = await self._intent_counts(session)
            snap.findings_by_severity, snap.retracted_findings = await self._finding_counts(session)
            snap.evidence_items = (await session.execute(select(func.count()).select_from(Evidence))).scalar_one()
            await self._tool_stats(session, snap)
            if self._live_pending_approvals is not None:
                # G-6: bus deltas are fresher than the table count.
                snap.approvals_pending = self._live_pending_approvals
            else:
                snap.approvals_pending = (
                    await session.execute(
                        select(func.count()).select_from(ToolApproval).where(ToolApproval.status == "pending")
                    )
                ).scalar_one()
            snap.event_counts = dict(self._event_counts)
            snap.profiles = await self._profile_metrics(session)
            snap.error_classes = await self._error_taxonomy(session)
        if self._pool is not None and hasattr(self._pool, "usage_snapshot"):
            # FR-8.07: configured ceilings and current window usage.
            snap.usage_limits = self._pool.usage_snapshot()
        if self._mcp is not None:
            snap.mcp_servers = [
                (s.name, s.state, s.restart_count) for s in self._mcp.status()
            ]
            snap.mcp_unavailable_tools = len(self._mcp.unavailable_tools())
        return snap

    @staticmethod
    async def _goal_counts(session) -> tuple[int, int]:
        rows = (await session.execute(select(Goal.status, func.count()).group_by(Goal.status))).all()
        counts = {status: n for status, n in rows}
        return counts.get("active", 0), counts.get("completed", 0)

    @staticmethod
    async def _asset_counts(session) -> dict[str, int]:
        rows = (await session.execute(select(AssetNode.node_type, func.count()).group_by(AssetNode.node_type))).all()
        return {node_type: n for node_type, n in rows}

    @staticmethod
    async def _intent_counts(session) -> dict[str, int]:
        rows = (await session.execute(select(Intent.status, func.count()).group_by(Intent.status))).all()
        return {status: n for status, n in rows}

    @staticmethod
    async def _finding_counts(session) -> tuple[dict[str, int], int]:
        rows = (
            await session.execute(select(Finding.severity, Finding.status, func.count())
                                  .group_by(Finding.severity, Finding.status))
        ).all()
        by_severity: dict[str, int] = defaultdict(int)
        retracted = 0
        for severity, status, n in rows:
            if status == "retracted":
                retracted += n
            else:
                by_severity[severity] += n
        return dict(by_severity), retracted

    @staticmethod
    async def _tool_stats(session, snap: MetricsSnapshot) -> None:
        snap.tool_invocations = (
            await session.execute(select(func.count()).select_from(ToolExecution))
        ).scalar_one()
        snap.tool_avg_duration_ms = (
            await session.execute(select(func.avg(ToolExecution.duration_ms)))
        ).scalar_one() or 0.0
        status_rows = (
            await session.execute(select(ToolExecution.exit_status, func.count()).group_by(ToolExecution.exit_status))
        ).all()
        for status, n in status_rows:
            if status == "success":
                snap.tool_success = n
            elif status in ("error", "rejected"):
                snap.tool_errors += n
        snap.scope_blocks = (
            await session.execute(
                select(func.count()).select_from(ToolExecution).where(ToolExecution.blocked_by_scope.is_(True))
            )
        ).scalar_one()
        top = (
            await session.execute(
                select(ToolExecution.tool_name, func.count())
                .group_by(ToolExecution.tool_name)
                .order_by(func.count().desc())
                .limit(5)
            )
        ).all()
        snap.top_tools = [(name, n) for name, n in top]

    async def _profile_metrics(self, session) -> list[ProfileMetrics]:
        # FR-8.02: sums stay zero for counts (a zero count is true data),
        # but latency and cost are None until at least one event exists.
        # cost stays None when every event reported no cost estimate.
        stmt = (
            select(
                LLMUsageEvent.profile_id,
                func.count().label("calls"),
                func.sum(cast(~LLMUsageEvent.ok, Integer)).label("failures"),
                func.coalesce(func.sum(LLMUsageEvent.input_tokens), 0).label("input_tokens"),
                func.coalesce(func.sum(LLMUsageEvent.output_tokens), 0).label("output_tokens"),
                func.coalesce(func.sum(LLMUsageEvent.cached_tokens), 0).label("cached_tokens"),
                func.sum(LLMUsageEvent.cost_usd).label("cost_usd"),
                func.count(LLMUsageEvent.cost_usd).label("costed_events"),
                func.avg(LLMUsageEvent.latency_ms).label("avg_latency_ms"),
            )
            .group_by(LLMUsageEvent.profile_id)
        )
        rows = (await session.execute(stmt)).all()
        live = self._pool.status() if self._pool is not None else {}
        profiles = []
        for row in rows:
            pm = ProfileMetrics(
                profile_id=row.profile_id,
                calls=row.calls,
                failures=row.failures,
                input_tokens=row.input_tokens,
                output_tokens=row.output_tokens,
                cached_tokens=row.cached_tokens,
                # None when the provider never reported a cost estimate.
                cost_usd=row.cost_usd if row.costed_events else None,
                # None until the first event exists.
                avg_latency_ms=round(row.avg_latency_ms, 1) if row.avg_latency_ms is not None else None,
            )
            st = live.get(row.profile_id)
            if st:
                pm.cooldown_kind = st["cooldown_kind"]
                pm.cooldown_remaining_s = st["cooldown_remaining_s"]
            profiles.append(pm)
        # FR-8.03/8.08: most recent outcome per profile (actual destination
        # of the last request, never the configured preference).
        last_rows = (
            await session.execute(
                select(LLMUsageEvent.profile_id, LLMUsageEvent.created_at, LLMUsageEvent.error_class)
                .ext(distinct_on(LLMUsageEvent.profile_id))
                # id desc breaks created_at ties within one transaction so the
                # last outcome is deterministic, never an arbitrary peer.
                .order_by(
                    LLMUsageEvent.profile_id,
                    LLMUsageEvent.created_at.desc(),
                    LLMUsageEvent.id.desc(),
                )
            )
        ).all()
        last_by_profile = {r.profile_id: r for r in last_rows}
        for pm in profiles:
            last = last_by_profile.get(pm.profile_id)
            if last is not None:
                pm.last_served_at = last.created_at
                pm.last_error_class = last.error_class
        # Profiles with no usage yet still appear (live pool state only).
        seen = {p.profile_id for p in profiles}
        for profile in self._pool.profiles if self._pool is not None else []:
            if profile.id not in seen:
                st = live.get(profile.id, {})
                profiles.append(
                    ProfileMetrics(
                        profile_id=profile.id,
                        cooldown_kind=st.get("cooldown_kind"),
                        cooldown_remaining_s=st.get("cooldown_remaining_s", 0.0),
                    )
                )
        return profiles

    async def _error_taxonomy(self, session) -> dict[str, int]:
        """FR-8.08: failure classes from usage events, never labeled success."""
        rows = (
            await session.execute(
                select(LLMUsageEvent.error_class, func.count())
                .where(LLMUsageEvent.error_class.isnot(None))
                .group_by(LLMUsageEvent.error_class)
            )
        ).all()
        return {kind or "unknown": n for kind, n in rows}

    @staticmethod
    def render(snap: MetricsSnapshot) -> str:
        # FR-8.04: freshness is explicit on every render.
        if snap.captured_at is not None:
            stamp = snap.captured_at.isoformat(timespec="seconds")
            freshness = (
                f"captured={stamp} age={snap.age_s:.1f}s "
                f"{'STALE' if snap.stale else 'fresh'} source={snap.source}"
            )
        else:
            freshness = "captured=never (no snapshot yet)"
        lines = [
            "Mendicant /metrics",
            "==================",
            f"[Freshness] {freshness}",
            "",
            "[Engagement & Goals]",
            f"  goals active={snap.goals_active} completed={snap.goals_completed}",
            "",
            "[Two-Graph Counters]",
            f"  assets: {_fmt_counts(snap.asset_counts)}",
            f"  intents: {_fmt_counts(snap.intent_counts)}",
            f"  evidence items: {snap.evidence_items}",
            "",
            "[Findings]",
            f"  by severity: {_fmt_counts(snap.findings_by_severity)}",
            f"  retracted (excluded from views): {snap.retracted_findings}",
            "",
            "[MCP & Safety]",
            f"  invocations={snap.tool_invocations} avg_duration_ms={snap.tool_avg_duration_ms:.1f}",
            f"  success={snap.tool_success} errors/rejected={snap.tool_errors} scope_blocks={snap.scope_blocks}",
            f"  approvals pending: {snap.approvals_pending}",
            "  top tools: " + (", ".join(f"{n}x {t}" for t, n in snap.top_tools) or "none"),
            "  bus events: " + (_fmt_counts(snap.event_counts) if snap.event_counts else "none"),
            "",
            "[MCP Servers]",
        ]
        if snap.mcp_servers:
            by_state: dict[str, int] = defaultdict(int)
            for _name, state, _restarts in snap.mcp_servers:
                by_state[state] += 1
            lines.append("  " + _fmt_counts(dict(by_state)))
            for name, state, restarts in snap.mcp_servers:
                lines.append(f"  {name}: {state} restarts={restarts}")
        else:
            lines.append("  none configured")
        lines.append(f"  tools unavailable: {snap.mcp_unavailable_tools}")
        lines.extend([
            "",
            "[Usage Limits]",
            f"  {_fmt_usage_limits(snap.usage_limits)}",
            "",
            "[LLM Pool & Cost]",
        ])
        if not snap.profiles:
            lines.append("  no usage recorded")
        for p in snap.profiles:
            cd = f" cooldown={p.cooldown_kind}({p.cooldown_remaining_s:.0f}s)" if p.cooldown_kind else ""
            cost = f"${p.cost_usd:.4f}" if p.cost_usd is not None else "unknown"
            latency = f"{p.avg_latency_ms:.0f}ms" if p.avg_latency_ms is not None else "unknown"
            last = ""
            if p.last_error_class:
                last = f" last_error={p.last_error_class}"
            elif p.last_served_at is not None:
                last = " last=ok"
            lines.append(
                f"  {p.profile_id}: calls={p.calls} fail={p.failures}"
                f" tokens_in={p.input_tokens} tokens_out={p.output_tokens} cached={p.cached_tokens}"
                f" cost={cost} avg_latency={latency}{cd}{last}"
            )
        if snap.error_classes:
            lines.extend(["", "[Failure Taxonomy]", f"  {_fmt_counts(snap.error_classes)}"])
        return "\n".join(lines)


def _fmt_counts(counts: dict[str, int]) -> str:
    return ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none"


def _fmt_usage_limits(usage_limits: dict[str, Any]) -> str:
    if not usage_limits:
        return "unlimited (no ceilings configured)"
    configured = usage_limits.get("configured", {})
    calls = configured.get("max_calls_per_window")
    cost = configured.get("max_cost_usd_per_window")
    window = configured.get("window_s")
    head = (
        f"calls={calls if calls is not None else 'unlimited'}/"
        f"window cost=${cost if cost is not None else 'unlimited'}/"
        f"{window:.0f}s"
    )
    usage = (
        f" used: {usage_limits.get('window_calls', 0)} calls, "
        f"${usage_limits.get('window_cost_usd', 0.0):.4f}"
    )
    warning = usage_limits.get("warning")
    tail = f"  WARNING: {warning}" if warning else ""
    return head + usage + tail
