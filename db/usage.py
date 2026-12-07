"""Persist llmpool usage events into llm_usage_events (PRD 4.1 telemetry)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mitsu.db.models import LLMUsageEvent


async def record_usage_event(session: AsyncSession, event: dict[str, Any]) -> LLMUsageEvent:
    row = LLMUsageEvent(
        profile_id=event["profile_id"],
        pool_id=event.get("pool_id"),
        agent_name=event.get("agent_name"),
        priority=event.get("priority", 10),
        ok=event.get("ok", True),
        error_class=event.get("error_class"),
        input_tokens=event.get("input_tokens", 0),
        output_tokens=event.get("output_tokens", 0),
        cached_tokens=event.get("cached_tokens", 0),
        latency_ms=event.get("latency_ms", 0.0),
        cost_usd=event.get("cost_usd", 0.0),
    )
    session.add(row)
    await session.commit()
    return row


def usage_hook_factory(session_factory: async_sessionmaker):
    """Build a pool usage_hook that writes rows on its own sessions."""

    async def hook(event: dict[str, Any]) -> None:
        async with session_factory() as session:
            await record_usage_event(session, event)

    return hook
