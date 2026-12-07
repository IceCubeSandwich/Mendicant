"""Atomic intent queue for the Mendicant Exploration Graph.

PRD 4.1 / 1.5:
- The Planner is the sole intent generator and enqueues prioritized work items.
- N concurrent workers claim work with SELECT ... FOR UPDATE SKIP LOCKED
  inside short transactions, guaranteeing zero duplicate execution.
- FR-4.6: retraction marks the intent and its derived findings as retracted.
  Retracted rows remain in the audit trail but are filtered out of Planner
  and Report Writer queries through indexed predicates.

NFR (5.3): transactions stay short; never hold a connection across LLM or
MCP network calls. Claim -> execute -> complete/fail are separate transactions.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import Select, func, or_, select, update
from sqlalchemy.dialects.postgresql import ARRAY, TEXT
from sqlalchemy.dialects.postgresql import array as pg_array
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Evidence, Finding, Intent


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def pending_intents() -> Select[tuple[Intent]]:
    """Planner view: everything not retracted, newest first."""
    return select(Intent).where(Intent.status != "retracted").order_by(Intent.created_at.desc())


def active_findings() -> Select[tuple[Finding]]:
    """Planner/Report Writer view: findings excluding retracted rows (FR-4.6)."""
    return select(Finding).where(Finding.status != "retracted").order_by(Finding.created_at.desc())


def verified_findings() -> Select[tuple[Finding]]:
    """Report Writer view: verified findings only."""
    return select(Finding).where(Finding.status == "verified").order_by(Finding.created_at.desc())


async def enqueue_intent(
    session: AsyncSession,
    instruction: str,
    *,
    goal_id: Optional[str] = None,
    priority: int = 0,
    max_attempts: int = 1,
    skill_tags: Optional[list[str]] = None,
    allowed_mcp_categories: Optional[list[str]] = None,
) -> Intent:
    intent = Intent(
        goal_id=goal_id,
        instruction=instruction,
        priority=priority,
        max_attempts=max_attempts,
        skill_tags=skill_tags or [],
        allowed_mcp_categories=allowed_mcp_categories or [],
    )
    session.add(intent)
    # No refresh(): it would autobegin a transaction after the commit and
    # collide with session.begin() in claim/fail/retract. Server defaults
    # (created_at, id) come back via RETURNING at flush time.
    await session.commit()
    return intent


async def claim_intent(
    session: AsyncSession,
    worker_id: str,
    categories: Optional[list[str]] = None,
) -> Optional[Intent]:
    """Atomically claim the highest-priority queued intent, or return None.

    SELECT ... FOR UPDATE SKIP LOCKED means contending workers skip rows
    already locked by an in-flight claim, so two workers can never claim the
    same intent and the queue never deadlocks.

    categories (FR-2.4): when given, only intents whose allowed_mcp_categories
    overlap the worker's categories, or which carry no category restriction,
    are claimable. Intents restricted to other specialists stay queued.
    """
    async with session.begin():
        stmt = (
            select(Intent)
            .where(Intent.status == "queued")
            .order_by(Intent.priority.desc(), Intent.created_at.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if categories:
            # jsonb ?| tests whether any of the worker's category strings
            # exist as top-level elements of the intent's category array
            # (PostgreSQL jsonb string-existence operator).
            overlap = Intent.allowed_mcp_categories.op(
                "?|", precedence=5
            )(pg_array(categories, type_=ARRAY(TEXT)))
            stmt = stmt.where(or_(Intent.allowed_mcp_categories == [], overlap))
        intent = (await session.execute(stmt)).scalar_one_or_none()
        if intent is None:
            return None
        intent.status = "running"
        intent.worker_id = worker_id
        intent.attempts += 1
        intent.started_at = _utcnow()
    return intent


async def complete_intent(session: AsyncSession, intent_id: str) -> bool:
    result = await session.execute(
        update(Intent)
        .where(Intent.id == intent_id, Intent.status == "running")
        .values(status="completed", finished_at=_utcnow(), error=None)
    )
    await session.commit()
    return result.rowcount > 0


async def fail_intent(session: AsyncSession, intent_id: str, error: str) -> str:
    """Fail an intent. Requeues while attempts remain, else marks failed.

    Returns the resulting status ("queued" or "failed").
    """
    async with session.begin():
        intent = (
            await session.execute(select(Intent).where(Intent.id == intent_id).with_for_update())
        ).scalar_one()
        if intent.status != "running":
            return intent.status
        if intent.attempts < intent.max_attempts:
            intent.status = "queued"
            intent.worker_id = None
            intent.error = error
            return "queued"
        intent.status = "failed"
        intent.error = error
        intent.finished_at = _utcnow()
        return "failed"


async def retract_intent(session: AsyncSession, intent_id: str, reason: str) -> int:
    """FR-4.6: mark the intent and all derived findings as retracted.

    Retracted rows are kept for the audit trail. Returns the number of
    findings retracted. Planner/Report Writer queries must use
    active_findings()/verified_findings() so retracted rows stay excluded.
    """
    async with session.begin():
        intent = (
            await session.execute(select(Intent).where(Intent.id == intent_id).with_for_update())
        ).scalar_one()
        intent.status = "retracted"
        intent.error = reason
        intent.finished_at = _utcnow()
        result = await session.execute(
            update(Finding)
            .where(Finding.intent_id == intent_id, Finding.status != "retracted")
            .values(status="retracted")
        )
    return result.rowcount


async def queue_counts(session: AsyncSession) -> dict[str, int]:
    """Live queue snapshot for the TUI metrics panel."""
    rows = (
        await session.execute(select(Intent.status, func.count()).group_by(Intent.status))
    ).all()
    return {status: count for status, count in rows}


async def record_finding(
    session: AsyncSession,
    *,
    intent_id: Optional[str],
    title: str,
    description: Optional[str] = None,
    severity: str = "info",
    node_id: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    verified: bool = False,
    candidate: bool = False,
    engagement_id: Optional[str] = None,
) -> Finding:
    """Insert a finding row.

    FR-7.08/7.09: this repository primitive can never mark a finding
    verified. A model or tool assertion (verified=True) is refused; the
    only path to "verified" is agents.evidence.verify_finding with an
    explicit reviewer and supporting evidence. Worker-proposed findings
    land as "candidate" (candidate=True); direct observations land
    "pending".
    """
    if verified:
        raise ValueError(
            "record_finding cannot establish verified status (FR-7.08); "
            "use agents.evidence.verify_finding with reviewer + evidence references"
        )
    finding = Finding(
        intent_id=intent_id,
        node_id=node_id,
        title=title,
        description=description,
        severity=severity,
        status="candidate" if candidate else "pending",
        engagement_id=engagement_id,
        metadata_json=metadata or {},
    )
    session.add(finding)
    await session.commit()
    return finding


async def add_evidence(
    session: AsyncSession,
    *,
    tool_name: str,
    finding_id: Optional[str] = None,
    intent_id: Optional[str] = None,
    ref: Optional[str] = None,
    content_preview: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
) -> Evidence:
    evidence = Evidence(
        finding_id=finding_id,
        intent_id=intent_id,
        tool_name=tool_name,
        ref=ref,
        content_preview=content_preview,
        metadata_json=metadata or {},
    )
    session.add(evidence)
    await session.commit()
    return evidence
