"""Read-only operator inspection (Phase 9: FR-9.01 to FR-9.03).

Pure SELECT surfaces over the engagement data model. Nothing here claims
intents, starts workers, re-opens sessions or mutates rows: opening a prior
session for inspection is observation only, so activity is never restarted
(FR-9.01). Secrets in evidence previews pass through redact() by default
(FR-9.03). Findings render with explicit status markers so verified,
candidate and retracted material is visibly distinct (FR-9.02).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mitsu.db.models import (
    AssetEdge,
    AssetNode,
    Engagement,
    Evidence,
    Finding,
    Intent,
    VerificationRecord,
)

#: Explicit text markers; status is never color-only (FR-9.07 spirit).
STATUS_MARKERS = {
    "verified": "[VERIFIED]",
    "candidate": "[CANDIDATE]",
    "pending": "[PENDING]",
    "retracted": "[RETRACTED]",
}


# ---------------------------------------------------------------------------
# Sessions (FR-9.01)
# ---------------------------------------------------------------------------


@dataclass
class SessionSummary:
    """One engagement as the session browser presents it."""

    id: str
    name: str
    status: str
    started_at: str
    closed_at: Optional[str]
    intents: int = 0
    findings: int = 0
    evidence: int = 0


async def list_sessions(session: AsyncSession) -> list[SessionSummary]:
    """All engagements, newest first, with per-engagement counts."""
    engagements = (
        (await session.execute(select(Engagement).order_by(Engagement.started_at.desc())))
        .scalars()
        .all()
    )
    summaries = [
        SessionSummary(
            id=e.id,
            name=e.name,
            status=e.status,
            started_at=e.started_at.isoformat(timespec="seconds") if e.started_at else "-",
            closed_at=e.closed_at.isoformat(timespec="seconds") if e.closed_at else None,
        )
        for e in engagements
    ]
    for summary in summaries:
        summary.intents = (
            await session.execute(
                select(func.count()).select_from(Intent).where(Intent.engagement_id == summary.id)
            )
        ).scalar_one()
        summary.findings = (
            await session.execute(
                select(func.count()).select_from(Finding).where(Finding.engagement_id == summary.id)
            )
        ).scalar_one()
        summary.evidence = (
            await session.execute(
                select(func.count()).select_from(Evidence).where(Evidence.engagement_id == summary.id)
            )
        ).scalar_one()
    return summaries


async def session_detail(session: AsyncSession, engagement_id: str) -> Optional[dict[str, Any]]:
    """Read-only session detail; never touches runtime or intent state."""
    engagement = await session.get(Engagement, engagement_id)
    if engagement is None:
        return None
    intent_rows = (
        await session.execute(
            select(Intent.status, func.count())
            .where(Intent.engagement_id == engagement_id)
            .group_by(Intent.status)
        )
    ).all()
    findings = (
        await session.execute(
            select(Finding.status, func.count())
            .where(Finding.engagement_id == engagement_id)
            .group_by(Finding.status)
        )
    ).all()
    return {
        "id": engagement.id,
        "name": engagement.name,
        "status": engagement.status,
        "started_at": engagement.started_at.isoformat(timespec="seconds") if engagement.started_at else None,
        "closed_at": engagement.closed_at.isoformat(timespec="seconds") if engagement.closed_at else None,
        "intents_by_status": {status: n for status, n in intent_rows},
        "findings_by_status": {status: n for status, n in findings},
        "read_only": True,
    }


# ---------------------------------------------------------------------------
# Graph inspection (FR-9.02)
# ---------------------------------------------------------------------------


@dataclass
class NodeView:
    id: str
    node_type: str
    value: str
    source_intent_id: Optional[str]
    created_at: Optional[str]


async def filter_nodes(
    session: AsyncSession,
    *,
    node_type: Optional[str] = None,
    value_contains: Optional[str] = None,
    engagement_id: Optional[str] = None,
    limit: int = 50,
) -> list[NodeView]:
    """Asset nodes filtered by type / value substring / engagement.

    engagement filtering joins through the provenance chain
    (asset_nodes.source_intent_id -> intents.engagement_id).
    """
    stmt = select(AssetNode)
    if node_type is not None:
        stmt = stmt.where(AssetNode.node_type == node_type)
    if value_contains:
        stmt = stmt.where(AssetNode.value.contains(value_contains))
    if engagement_id is not None:
        stmt = stmt.join(Intent, AssetNode.source_intent_id == Intent.id, isouter=True).where(
            Intent.engagement_id == engagement_id
        )
    stmt = stmt.order_by(AssetNode.created_at.desc()).limit(limit)
    rows = (await session.execute(stmt)).scalars().all()
    return [
        NodeView(
            id=r.id,
            node_type=r.node_type,
            value=r.value,
            source_intent_id=r.source_intent_id,
            created_at=r.created_at.isoformat(timespec="seconds") if r.created_at else None,
        )
        for r in rows
    ]


async def node_neighborhood(
    session: AsyncSession, node_id: str, *, hops: int = 1, limit: int = 100
) -> dict[str, Any]:
    """One node with its edges (both directions) and attached findings.

    Provenance navigation: every finding carries its verification status
    marker; edges report type and endpoint values so the operator can walk
    the graph without write access.
    """
    node = await session.get(AssetNode, node_id)
    if node is None:
        return {}
    frontier = {node_id}
    seen = set(frontier)
    all_edges: list[AssetEdge] = []
    for _ in range(max(1, hops)):
        rows = (
            await session.execute(
                select(AssetEdge).where(
                    (AssetEdge.src_id.in_(frontier)) | (AssetEdge.dst_id.in_(frontier))
                )
            )
        ).scalars().all()
        nxt: set[str] = set()
        for edge in rows:
            if edge.id in {e.id for e in all_edges}:
                continue
            all_edges.append(edge)
            for endpoint in (edge.src_id, edge.dst_id):
                if endpoint not in seen:
                    seen.add(endpoint)
                    nxt.add(endpoint)
        frontier = nxt
        if not frontier:
            break
    endpoint_ids = {e.src_id for e in all_edges} | {e.dst_id for e in all_edges} | {node_id}
    endpoints = (
        await session.execute(select(AssetNode).where(AssetNode.id.in_(endpoint_ids)))
    ).scalars().all()
    values = {n.id: (n.node_type, n.value) for n in endpoints}
    findings = (
        await session.execute(select(Finding).where(Finding.node_id == node_id))
    ).scalars().all()
    return {
        "id": node.id,
        "node_type": node.node_type,
        "value": node.value,
        "source_intent_id": node.source_intent_id,
        "created_at": node.created_at.isoformat(timespec="seconds") if node.created_at else None,
        "edges": [
            {
                "type": e.edge_type,
                "src": {"id": e.src_id, "type": values.get(e.src_id, ("?", "?"))[0], "value": values.get(e.src_id, ("?", "?"))[1]},
                "dst": {"id": e.dst_id, "type": values.get(e.dst_id, ("?", "?"))[0], "value": values.get(e.dst_id, ("?", "?"))[1]},
            }
            for e in all_edges[:limit]
        ],
        "findings": [
            {
                "id": f.id,
                "title": f.title,
                "severity": f.severity,
                "status_marker": STATUS_MARKERS.get(f.status, f"[{f.status.upper()}]"),
            }
            for f in findings
        ],
    }


# ---------------------------------------------------------------------------
# Evidence review (FR-9.03)
# ---------------------------------------------------------------------------


@dataclass
class EvidenceView:
    id: str
    tool_name: str
    source: Optional[str]
    finding_id: Optional[str]
    intent_id: Optional[str]
    acquired_at: Optional[str]
    sha256: Optional[str]
    retention: str
    content_preview: Optional[str]


async def list_evidence(
    session: AsyncSession,
    engagement_id: str,
    *,
    finding_id: Optional[str] = None,
    limit: int = 50,
) -> list[EvidenceView]:
    stmt = (
        select(Evidence)
        .where(Evidence.engagement_id == engagement_id)
        .order_by(Evidence.acquired_at.desc())
        .limit(limit)
    )
    if finding_id is not None:
        stmt = stmt.where(Evidence.finding_id == finding_id)
    rows = (await session.execute(stmt)).scalars().all()
    from .redaction import redact

    return [
        EvidenceView(
            id=r.id,
            tool_name=r.tool_name,
            source=r.source,
            finding_id=r.finding_id,
            intent_id=r.intent_id,
            acquired_at=r.acquired_at.isoformat(timespec="seconds") if r.acquired_at else None,
            sha256=r.sha256,
            retention=r.retention,
            content_preview=redact(r.content_preview) if r.content_preview else None,
        )
        for r in rows
    ]


async def evidence_review(session: AsyncSession, evidence_id: str) -> Optional[dict[str, Any]]:
    """One evidence row plus its verification decisions and retraction lineage.

    Content preview is redacted by default; raw content is never returned
    by this interface (FR-9.03: no secrets by default).
    """
    row = await session.get(Evidence, evidence_id)
    if row is None:
        return None
    from .redaction import redact

    verification_rows = (
        await session.execute(
            select(VerificationRecord).where(
                VerificationRecord.evidence_ids.contains([evidence_id])
            )
        )
    ).scalars().all()
    finding = await session.get(Finding, row.finding_id) if row.finding_id else None
    retraction = None
    if finding is not None and finding.status == "retracted":
        # Retraction lineage is first-class columns (FR-7.10), not metadata.
        retraction = {
            "retracted_by": finding.retracted_by,
            "retracted_at": finding.retracted_at.isoformat(timespec="seconds")
            if finding.retracted_at
            else None,
            "reason": finding.retraction_reason,
            "superseded_by": finding.supersedes_id,
        }
    return {
        "id": row.id,
        "tool_name": row.tool_name,
        "source": row.source,
        "engagement_id": row.engagement_id,
        "finding_id": row.finding_id,
        "intent_id": row.intent_id,
        "acquired_at": row.acquired_at.isoformat(timespec="seconds") if row.acquired_at else None,
        "sha256": row.sha256,
        "retention": row.retention,
        "content_preview": redact(row.content_preview) if row.content_preview else None,
        "verification_decisions": [
            {
                "reviewer": v.reviewer,
                "method": v.method,
                "at": v.created_at.isoformat(timespec="seconds") if v.created_at else None,
            }
            for v in verification_rows
        ],
        "finding_status": STATUS_MARKERS.get(finding.status, finding.status) if finding else None,
        "retraction": retraction,
        "read_only": True,
    }


def render_sessions(summaries: list[SessionSummary]) -> str:
    lines = ["id                                   name                 status   started             closed   i/f/e"]
    for s in summaries:
        counts = f"{s.intents}/{s.findings}/{s.evidence}"
        lines.append(
            f"{s.id:36s} {s.name[:20]:20s} {s.status:8s} {s.started_at:19s} "
            f"{(s.closed_at or '-'):19s} {counts}"
        )
    return "\n".join(lines) if summaries else "no sessions recorded"


def render_nodes(nodes: list[NodeView]) -> str:
    if not nodes:
        return "no matching nodes"
    lines = ["id                                   type       value                source_intent"]
    for n in nodes:
        lines.append(
            f"{n.id:36s} {n.node_type:10s} {n.value[:20]:20s} {(n.source_intent_id or '-')[:36]}"
        )
    return "\n".join(lines)


def render_evidence_list(views: list[EvidenceView]) -> str:
    if not views:
        return "no evidence recorded"
    lines = ["id                                   tool                 acquired            retention   preview"]
    for v in views:
        lines.append(
            f"{v.id:36s} {v.tool_name[:20]:20s} {(v.acquired_at or '-'):19s} "
            f"{v.retention:11s} {_truncate_preview(v.content_preview)}"
        )
    return "\n".join(lines)


def _truncate_preview(preview: Optional[str], width: int = 32) -> str:
    """Slice a redacted preview without cutting a <redacted> placeholder in half."""
    if not preview:
        return "-"
    if len(preview) <= width:
        return preview
    cut = preview[:width]
    # Never leave a dangling partial placeholder: if a <redacted> starts at
    # or just after the cut, extend through it; otherwise back off to the
    # last complete segment.
    if "<redacted>" in preview[cut.rfind("<") : width + len("<redacted>")]:
        end = preview.find("<redacted>", max(0, width - len("<redacted>"))) + len("<redacted>")
        return preview[:end] + "..."
    if cut.count("<") > cut.count(">"):
        cut = cut[: cut.rfind("<")]
    return cut + "..."
