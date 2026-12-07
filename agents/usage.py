"""Usage-event persistence (Phase 8, FR-8.01/8.02).

`build_usage_recorder` returns the pool's default usage hook: it persists
every usage event as an immutable LLMUsageEvent row so telemetry
reconciles with what the pool actually did. The row carries the
correlation id from the correlation context at emit time.

Limits and window accounting live in mitsu.providers.usage (pool layer);
this module only bridges events into PostgreSQL.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from mitsu.db.models import LLMUsageEvent


def build_usage_recorder(session_factory: async_sessionmaker) -> Any:
    """Default pool usage hook: persist each event as a LLMUsageEvent row."""

    async def record_usage(event: dict[str, Any]) -> None:
        from mitsu.agents.correlation import get_correlation_id

        async with session_factory() as session:
            session.add(
                LLMUsageEvent(
                    profile_id=event.get("profile_id", "unknown"),
                    pool_id=event.get("pool_id"),
                    agent_name=event.get("agent_name"),
                    priority=event.get("priority", 10),
                    ok=bool(event.get("ok", True)),
                    error_class=event.get("error_class"),
                    input_tokens=int(event.get("input_tokens") or 0),
                    output_tokens=int(event.get("output_tokens") or 0),
                    cached_tokens=int(event.get("cached_tokens") or 0),
                    latency_ms=float(event.get("latency_ms") or 0.0),
                    cost_usd=event.get("cost_usd"),
                    correlation_id=event.get("correlation_id") or get_correlation_id(),
                )
            )
            await session.commit()

    return record_usage
