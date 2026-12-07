"""Canonical runtime composition (FR-7.01).

One place builds everything the TUI needs from a database URL: engine,
event bus, policy center, LLM pool, engagement scope, fleet runtime, agent
factory, approval queue, metrics collector, status tracker, command
processor and the ConsoleContext. The production entrypoint, the PTY test
driver and headless tests all use this factory, so what the acceptance
tests verify is exactly what ships.

Fixture mode (--fixture) targets a disposable embedded PostgreSQL with an
inert loopback-only LLM profile and no MCP servers: the full operator
surface works without any external dependency or credential.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any, Optional

from mitsu.db.base import make_engine, session_factory as make_session_factory
from mitsu.db.recovery import recover_interrupted
from mitsu.providers.pool import LLMProfilePool, LLMProfileSpec
from mitsu.providers.usage import UsageLimits
from mitsu.tui.mendicant import ConsoleContext

from .commands import CommandProcessor
from .config import ConfigManager
from .events import EventBus
from .factory import AgentFactory
from .hitl import ApprovalGate, ApprovalQueue
from .mcp_process import MCPProcessManager
from .metrics import MetricsCollector
from .policy import PolicyCenter
from .redaction import redact_url
from .runtime_fleet import FleetRuntime
from .scope import EngagementScope
from .status import AgentStatusTracker
from .usage import build_usage_recorder

logger = logging.getLogger("mendicant.bootstrap")


@dataclass
class RuntimeHandles:
    """Everything build_runtime created, for lifecycle management."""

    engine: Any
    session_factory: Any
    bus: EventBus
    pool: LLMProfilePool
    scope: EngagementScope
    policy: PolicyCenter
    runtime: FleetRuntime
    factory: AgentFactory
    approvals: ApprovalQueue
    collector: MetricsCollector
    tracker: AgentStatusTracker
    commands: CommandProcessor
    mcp: MCPProcessManager
    context: ConsoleContext
    config: ConfigManager
    #: Diagnostic extras for the operator (FR-8.05): what this build is.
    build_info: dict[str, Any] = field(default_factory=dict)

    @property
    def engagement_id(self) -> Optional[str]:
        return self.build_info.get("engagement_id")

    async def start(self, *, engagement_name: Optional[str] = None) -> None:
        """Boot the fleet and refresh the operator surfaces.

        All database I/O lives here (not in build_runtime) so the engine can
        be composed in one event loop and connected in another. Recovery
        surfaces interrupted intents, never replays them (FR-7.22).
        """
        async with self.session_factory() as session:
            interrupted = await recover_interrupted(session)
            if interrupted:
                logger.warning(
                    "interrupted work surfaced for review: %d intent(s); none replayed",
                    len(interrupted),
                )
            if engagement_name is not None:
                from mitsu.db.models import Engagement

                engagement = Engagement(name=engagement_name)
                session.add(engagement)
                await session.commit()
                self.build_info["engagement_id"] = engagement.id
        await self.runtime.start()
        await self.tracker.snapshot()
        logger.info("mendicant started (engagement=%s)", self.engagement_id)

    async def shutdown(self) -> None:
        """Deterministic teardown: fleet, MCP children, pool, engine."""
        try:
            await self.runtime.stop()
        finally:
            try:
                await self.mcp.stop_all()
            finally:
                self.collector.close()
                await self.engine.dispose()


def fixture_profile() -> LLMProfileSpec:
    """Inert profile for fixture mode: loopback endpoint, nothing to call."""
    return LLMProfileSpec(
        id="fixture_local",
        name="fixture_local",
        provider="fixture",
        model="inert",
        base_url="http://127.0.0.1:1",
        max_concurrent=1,
    )


async def build_runtime(
    database_url: str,
    *,
    fixture: bool = False,
    scope: Optional[EngagementScope] = None,
    engagement_name: Optional[str] = None,
    poll_interval: float = 0.25,
    log=logger,
) -> RuntimeHandles:
    """Compose the full runtime against ``database_url``.

    Performs no database I/O: the schema is expected to already exist (run
    alembic) and recovery runs in ``RuntimeHandles.start()`` inside the
    serving loop. Logs are redacted (FR-7.19).
    """
    log.info("mendicant starting (db=%s fixture=%s)", redact_url(database_url), fixture)
    engine = make_engine(database_url, pool_min_size=2, pool_max_size=10)
    sf = make_session_factory(engine)
    bus = EventBus()

    scope = scope or EngagementScope(allowed_networks=["127.0.0.0/8"])
    policy = PolicyCenter(scope)

    # FR-9.04: the configuration document drives profiles and usage
    # limits; env limits (FR-8.07) still win at bootstrap when present.
    config = ConfigManager.load()
    env_limits = _usage_limits_from_env()
    if env_limits is not None:
        config_limits = {
            "max_calls_per_window": env_limits.max_calls_per_window,
            "max_cost_usd_per_window": env_limits.max_cost_usd_per_window,
            "window_s": env_limits.window_s,
        }
    else:
        config_limits = config.usage_limits
    profiles = [fixture_profile()] if fixture else _configured_profiles(config)
    pool = LLMProfilePool(
        profiles,
        pool_id="default_pool",
        default_usage_hook=build_usage_recorder(sf),
        usage_limits=_limits_from_document(config_limits),
    )
    config.set_binding(_config_binding(pool, fixture=fixture))

    # One ApprovalQueue feeds both the workers' gate and the TUI drawer:
    # the card the operator decides is the same row the worker awaits.
    approvals = ApprovalQueue(bus=bus)
    runtime = FleetRuntime(
        session_factory=sf,
        scope=scope,
        gate=ApprovalGate(approvals.decider, policy=policy),
        poll_interval=poll_interval,
        bus=bus,
        policy=policy,
    )
    factory = AgentFactory(runtime=runtime, session_factory=sf, pool=pool)
    collector = MetricsCollector(session_factory=sf, pool=pool, bus=bus)
    mcp = MCPProcessManager([], bus=bus)
    commands = CommandProcessor(
        factory=factory,
        pool=pool,
        metrics=collector,
        runtime=runtime,
        mcp=mcp,
        bindings=getattr(runtime, "bindings", None),
        policy=policy,
        session_factory=sf,
        config_manager=config,
    )
    tracker = AgentStatusTracker(session_factory=sf, pool=pool, runtime=runtime)
    context = ConsoleContext(
        commands=commands,
        tracker=tracker,
        metrics=collector,
        approvals=approvals,
    )

    handles = RuntimeHandles(
        engine=engine,
        session_factory=sf,
        bus=bus,
        pool=pool,
        scope=scope,
        policy=policy,
        runtime=runtime,
        factory=factory,
        approvals=approvals,
        collector=collector,
        tracker=tracker,
        commands=commands,
        mcp=mcp,
        context=context,
        config=config,
        build_info={
            "fixture": fixture,
            "db": redact_url(database_url),
            "engagement_name": engagement_name,
        },
    )
    log.info("mendicant runtime composed (engagement=%s)", engagement_name)
    return handles


def _usage_limits_from_env() -> UsageLimits | None:
    """FR-8.07: administrative usage limits from MENDICANT_USAGE_* env vars.

    Returns None when no limit is configured (unlimited operation). Limits are
    read once at bootstrap, by the operator, never from model output.
    """
    raw_calls = os.environ.get("MENDICANT_USAGE_MAX_CALLS", "").strip()
    raw_cost = os.environ.get("MENDICANT_USAGE_MAX_COST_USD", "").strip()
    raw_window = os.environ.get("MENDICANT_USAGE_WINDOW_S", "").strip()
    if not raw_calls and not raw_cost:
        return None
    calls = int(raw_calls) if raw_calls else 0
    cost = float(raw_cost) if raw_cost else 0.0
    window = float(raw_window) if raw_window else 3600.0
    return UsageLimits(
        max_calls_per_window=calls, window_s=window, max_cost_usd_per_window=cost
    )


def _limits_from_document(raw: Optional[dict[str, Any]]) -> Optional[UsageLimits]:
    """FR-9.04: build FR-8.07 ceilings from a validated config section."""
    if raw is None:
        return None
    return UsageLimits(
        max_calls_per_window=int(raw.get("max_calls_per_window", 0)),
        window_s=float(raw.get("window_s", 3600.0)),
        max_cost_usd_per_window=float(raw.get("max_cost_usd_per_window", 0.0)),
    )


def _config_binding(pool: LLMProfilePool, *, fixture: bool = False) -> Any:
    """FR-9.04 live binding: an accepted, validated config document takes
    effect immediately. Receives only documents that passed validation.

    In fixture mode the profile set is never swapped: fixture inertness
    (FR-7.01) must survive any operator config experiment. Usage limits
    and log level still bind live (they cannot reach an external endpoint).
    """

    def bind(document: dict[str, Any]) -> None:
        pool.set_usage_limits(_limits_from_document(document.get("usage_limits")) or UsageLimits())
        profiles_raw = document.get("profiles") or []
        if profiles_raw and not fixture:
            pool.replace_profiles([LLMProfileSpec(**raw) for raw in profiles_raw])
        level = (document.get("admin") or {}).get("log_level")
        if level:
            import logging

            logging.getLogger().setLevel(str(level).upper())
            logging.getLogger("mendicant.config").info("log level set to %s via config", level)

    return bind


def _configured_profiles(config: Optional[ConfigManager] = None) -> list[LLMProfileSpec]:
    """Production profiles come from configuration; none ship by default.

    Operators add profiles through the config layer (Phase 9, FR-9.04); the
    pool must never silently fall back to a vendor the operator did not
    configure (FR-7.17).
    """
    if config is not None and config.profiles:
        return [LLMProfileSpec(**raw) for raw in config.profiles]
    return [fixture_profile()]
