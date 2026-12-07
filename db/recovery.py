"""Restart recovery: interrupted work is surfaced, never replayed (FR-7.22).

On boot, intents still marked "running" belong to a process that no longer
exists (the previous instance died or was stopped). Each one is marked
"interrupted" with an explicit review note. External actions are never
automatically replayed: the operator inspects the interrupted list and
decides what to re-queue as brand-new intents.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mitsu.db.models import Intent

RECOVERY_NOTE = "interrupted by restart; requires operator review (never auto-replayed)"


async def recover_interrupted(session: AsyncSession) -> list[Intent]:
    """Mark stale 'running' intents as interrupted. Returns the affected rows."""
    stale = (
        await session.execute(select(Intent).where(Intent.status == "running"))
    ).scalars().all()
    if not stale:
        return []
    now = datetime.now(timezone.utc)
    await session.execute(
        update(Intent)
        .where(Intent.status == "running")
        .values(status="interrupted", finished_at=now, error=RECOVERY_NOTE)
    )
    for row in stale:
        row.status = "interrupted"
        row.finished_at = now
        row.error = RECOVERY_NOTE
    await session.commit()
    return stale
