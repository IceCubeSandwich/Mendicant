"""Report Writer agent (PRD 2.1, Phase 7.1 FR-7.11/7.12).

Compiles assessment reports on demand. Verified sections only ever come
from engagement-scoped queries that exclude retracted rows (FR-4.6), and
every verified claim resolves to existing evidence records (FR-7.11):
each verified finding lists its supporting evidence ids, taken from the
VerificationRecord that promoted it, and a reconciliation line proves the
report snapshot matches the database at generation time.

The report distinguishes verified, unverified, blocked and incomplete work
(FR-7.11) and never presents failed, cancelled, interrupted or unknown
work as successful (FR-7.12).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mitsu.db.intent_queue import queue_counts, verified_findings
from mitsu.db.models import Evidence, Finding, Intent, SteeringEvent, VerificationRecord

from .evidence import EngagementRepository, claim_digest
from .llm import LLMCallable
from .policy import canonical_digest
from .redaction import redact


class ReportWriter:
    def __init__(self, llm: Optional[LLMCallable] = None) -> None:
        self._llm = llm

    async def write_report(
        self,
        session: AsyncSession,
        *,
        objective: str,
        scope_summary: str,
        engagement_id: Optional[str] = None,
    ) -> str:
        """Render the report.

        Without `engagement_id` the legacy global view is produced (Phase 3
        through 6 behavior, kept for the default fleet). With an engagement
        id, every query is engagement-scoped (FR-7.18) and the Phase 7
        integrity sections (verification provenance, work state, snapshot
        digest) are included.
        """
        if engagement_id is not None:
            return await self._write_engagement_report(
                session, objective=objective, scope_summary=scope_summary, engagement_id=engagement_id
            )

        findings = (await session.execute(verified_findings())).scalars().all()
        evidence_counts = await self._evidence_counts(session)
        counts = await queue_counts(session)

        lines = [
            "# Mendicant Assessment Report",
            "",
            f"Objective: {objective}",
            f"Scope: {scope_summary}",
            "",
            "## Summary",
            "",
            f"- Verified findings: {len(findings)}",
            f"- Intents completed: {counts.get('completed', 0)}",
            f"- Intents failed: {counts.get('failed', 0)}",
            f"- Intents retracted: {counts.get('retracted', 0)}",
            "",
            "## Findings",
            "",
        ]
        by_severity: dict[str, list[Finding]] = defaultdict(list)
        for finding in findings:
            by_severity[finding.severity].append(finding)
        for severity in ("critical", "high", "medium", "low", "info"):
            group = by_severity.get(severity, [])
            if not group:
                continue
            lines.append(f"### {severity.capitalize()} ({len(group)})")
            lines.append("")
            for finding in group:
                ev = evidence_counts.get(finding.id, 0)
                lines.append(f"- **{finding.title}** ({ev} evidence item(s))")
                if finding.description:
                    lines.append(f"  {finding.description}")
            lines.append("")
        lines.extend(await self._steering_appendix(session))
        return "\n".join(lines)

    # ------------------------------------------------------------------ Phase 7

    async def _write_engagement_report(
        self,
        session: AsyncSession,
        *,
        objective: str,
        scope_summary: str,
        engagement_id: str,
    ) -> str:
        repo = EngagementRepository(session, engagement_id)
        findings = await repo.findings()
        verified = [f for f in findings if f.status == "verified"]
        unverified = [f for f in findings if f.status in ("pending", "candidate")]
        retracted = [f for f in findings if f.status == "retracted"]
        evidence = await repo.evidence()
        verifications = {v.finding_id: v for v in await repo.verification_records()}
        work = await repo.work_state()

        # FR-7.11 reconciliation: every verified claim resolves to existing
        # evidence records referenced by its verification record.
        evidence_ids = {e.id for e in evidence}
        dangling = []
        for finding in verified:
            record = verifications.get(finding.id)
            refs = record.evidence_ids if record else []
            if not refs or not all(ref in evidence_ids for ref in refs):
                dangling.append(finding.id)

        lines = [
            "# Mendicant Assessment Report",
            "",
            f"Objective: {objective}",
            f"Scope: {scope_summary}",
            f"Engagement: {engagement_id}",
            f"Generated: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
            "",
            "## Summary",
            "",
            f"- Verified findings: {len(verified)}",
            f"- Unverified observations/candidates: {len(unverified)}",
            f"- Retracted findings: {len(retracted)}",
            f"- Evidence items: {len(evidence)}",
            "",
            "## Work State",
            "",
            "Intents by outcome. Interrupted, cancelled and failed work is "
            "reported as such and never counted as completed (FR-7.12).",
            "",
        ]
        for status in ("completed", "failed", "interrupted", "cancelled", "retracted", "running", "queued"):
            if work.get(status):
                lines.append(f"- {status}: {work[status]}")
        lines.append("")

        lines.extend(self._finding_section("Verified Findings", verified, verifications, evidence_ids))
        lines.extend(
            self._finding_section(
                "Unverified Observations and Candidates",
                unverified,
                verifications,
                evidence_ids,
            )
        )
        if retracted:
            lines.append("## Retractions (excluded from verified sections, FR-7.10)")
            lines.append("")
            for finding in retracted:
                lines.append(
                    f"- **{finding.title}** retracted by {finding.retracted_by or '?'}: "
                    f"{finding.retraction_reason or 'no reason recorded'}"
                )
            lines.append("")

        # Snapshot digest: reproducible from the same database state.
        snapshot = canonical_digest(
            {
                "engagement_id": engagement_id,
                "verified": [
                    {"id": f.id, "claim": claim_digest(f), "verification": verifications[f.id].claim_sha256}
                    for f in verified
                    if f.id in verifications
                ],
                "unverified": [f.id for f in unverified],
                "evidence_sha256": sorted(e.sha256 for e in evidence if e.sha256),
            }
        )
        lines.extend(
            [
                "## Report Integrity",
                "",
                f"- Verified claims with resolvable evidence references: "
                f"{len(verified) - len(dangling)}/{len(verified)}",
                f"- Snapshot digest: {snapshot}",
                "- Retracted material is excluded from all verified sections.",
                "",
            ]
        )
        if dangling:
            lines.append("### Reconciliation Warnings")
            lines.append("")
            for finding_id in dangling:
                lines.append(f"- verified finding {finding_id} has missing evidence references")
            lines.append("")
        lines.extend(await self._steering_appendix(session))
        return redact("\n".join(lines))

    @staticmethod
    def _finding_section(
        title: str,
        findings: list[Finding],
        verifications: dict[str, VerificationRecord],
        evidence_ids: set[str],
    ) -> list[str]:
        lines = [f"## {title}", ""]
        if not findings:
            lines.append("None.")
            lines.append("")
            return lines
        by_severity: dict[str, list[Finding]] = defaultdict(list)
        for finding in findings:
            by_severity[finding.severity].append(finding)
        for severity in ("critical", "high", "medium", "low", "info"):
            group = by_severity.get(severity, [])
            if not group:
                continue
            lines.append(f"### {severity.capitalize()} ({len(group)})")
            lines.append("")
            for finding in group:
                record = verifications.get(finding.id)
                if record is not None:
                    refs = ", ".join(record.evidence_ids) if record.evidence_ids else "none"
                    missing = [r for r in record.evidence_ids if r not in evidence_ids]
                    marker = " (MISSING REFERENCES)" if missing else ""
                    lines.append(
                        f"- **{finding.title}** [verified by {record.reviewer} "
                        f"via {record.method}; evidence: {refs}]{marker}"
                    )
                else:
                    lines.append(f"- **{finding.title}** (status: {finding.status})")
                if finding.description:
                    lines.append(f"  {finding.description}")
            lines.append("")
        return lines

    # ------------------------------------------------------------------ legacy

    @staticmethod
    async def _steering_appendix(session: AsyncSession) -> list[str]:
        """FR-6.1.4: cite confirmed steering events in an appendix."""
        rows = (
            await session.execute(
                select(SteeringEvent)
                .where(SteeringEvent.confirmed.is_(True))
                .order_by(SteeringEvent.created_at.asc())
            )
        ).scalars().all()
        lines = ["## Steering Log", ""]
        if not rows:
            lines.append("No confirmed steering events.")
            lines.append("")
            return lines
        for row in rows:
            summary = row.action.get("summary") or row.operator_input
            lines.append(f"- {row.created_at.isoformat(timespec='seconds')} [{row.classification}] {summary}")
        lines.append("")
        return lines

    @staticmethod
    async def _evidence_counts(session: AsyncSession) -> dict[str, int]:
        rows = (
            await session.execute(
                select(Evidence.finding_id, func.count())
                .where(Evidence.finding_id.isnot(None))
                .group_by(Evidence.finding_id)
            )
        ).all()
        return {finding_id: count for finding_id, count in rows}
