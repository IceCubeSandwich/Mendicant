"""Evidence integrity and engagement-scoped repositories (Phase 7.1).

Implements the verification state machine (FR-7.07 to FR-7.12):

- record_evidence(): provenance is captured at acquisition time
  (engagement, source, acquisition timestamp, content digest, retention).
- verify_finding(): explicit, independent review. The reviewer is a human
  identity or a named deterministic check; supporting evidence rows must
  exist, belong to the same engagement, and carry complete provenance
  (sha256 digest). Synthetic unsupported claims cannot become verified.
- retract_finding(): keeps author, reason, timestamp and prior-record
  references; retracted material is excluded from verified report sections.
- All reads are engagement-scoped (FR-7.18): a repository opened for one
  engagement rejects ids that belong to another.

Digest note: evidence sha256 detects changes to bytes, not truthfulness.
Tool exit status, model confidence, and repeated model agreement are not
independent verification (PRD 7.1).
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mitsu.db.models import (
    RETENTION_CLASSES,
    Engagement,
    Evidence,
    Finding,
    Intent,
    VerificationRecord,
)

from .policy import canonical_digest
from .redaction import redact_obj

METHOD_HUMAN = "human"
METHOD_DETERMINISTIC = "deterministic"


class EvidenceError(Exception):
    """Base for evidence-integrity violations."""


class ProvenanceError(EvidenceError):
    """FR-7.07: provenance missing or mismatched."""


class UnsupportedClaimError(EvidenceError):
    """FR-7.09: a synthetic claim without supporting evidence."""


class WrongEngagementError(EvidenceError):
    """FR-7.18: cross-engagement read or write rejected."""


# ---------------------------------------------------------------------------
# Acquisition
# ---------------------------------------------------------------------------


def content_digest(content: bytes | str) -> str:
    data = content.encode("utf-8") if isinstance(content, str) else content
    return hashlib.sha256(data).hexdigest()


async def record_evidence(
    session: AsyncSession,
    *,
    engagement_id: str,
    tool_name: str,
    content: bytes | str,
    source: str,
    finding_id: Optional[str] = None,
    intent_id: Optional[str] = None,
    retention: str = "standard",
    ref: Optional[str] = None,
    preview_chars: int = 500,
    metadata: Optional[dict[str, Any]] = None,
    correlation_id: Optional[str] = None,
) -> Evidence:
    """Persist raw tool output with full provenance (FR-7.07).

    The digest is computed here, at acquisition, over the exact bytes the
    tool produced. Callers cannot backfill provenance later: any manual
    Evidence() insert lacking sha256/source is ineligible to support a
    verified finding (verify_finding checks).
    """
    if retention not in RETENTION_CLASSES:
        raise ValueError(f"unknown retention class {retention!r}")
    text = content.decode("utf-8", errors="replace") if isinstance(content, bytes) else content
    evidence = Evidence(
        engagement_id=engagement_id,
        finding_id=finding_id,
        intent_id=intent_id,
        tool_name=tool_name,
        source=source,
        acquired_at=datetime.now(timezone.utc),
        sha256=content_digest(content),
        retention=retention,
        ref=ref,
        content_preview=text[:preview_chars],
        metadata_json=metadata or {},
        correlation_id=correlation_id,
    )
    session.add(evidence)
    await session.flush()
    return evidence


# ---------------------------------------------------------------------------
# Verification state machine
# ---------------------------------------------------------------------------


def claim_digest(finding: Finding) -> str:
    """Digest of the exact claim wording under review (FR-7.09)."""
    return canonical_digest(
        {"title": finding.title, "description": finding.description, "severity": finding.severity}
    )


async def verify_finding(
    session: AsyncSession,
    *,
    finding_id: str,
    reviewer: str,
    method: str,
    evidence_ids: list[str],
    expected_claim_sha256: Optional[str] = None,
) -> VerificationRecord:
    """Promote a finding to verified with independent review provenance.

    Enforcement (FR-7.08/7.09):
    - method must be "human" or "deterministic"; a bare model assertion has
      no path here.
    - every referenced evidence row must exist, share the finding's
      engagement, and carry complete provenance (sha256 + source +
      acquired_at). Empty references, unknown ids, and other-engagement
      evidence are refused.
    - the finding must currently be an unreviewed observation or candidate;
      retracted rows are never re-verified in place (retract + re-raise as
      a new record preserving lineage, FR-7.10).
    """
    finding = await session.get(Finding, finding_id)
    if finding is None:
        raise EvidenceError(f"unknown finding {finding_id!r}")
    if finding.status == "retracted":
        raise EvidenceError("retracted findings cannot be re-verified in place; raise a successor")
    if finding.status == "verified":
        raise EvidenceError("finding is already verified")
    if not evidence_ids:
        raise UnsupportedClaimError("verification requires supporting evidence references")
    if method not in (METHOD_HUMAN, METHOD_DETERMINISTIC):
        raise EvidenceError(f"unknown verification method {method!r}")

    rows = []
    for evidence_id in evidence_ids:
        row = await session.get(Evidence, evidence_id)
        if row is None:
            raise UnsupportedClaimError(f"evidence {evidence_id!r} does not exist")
        if row.engagement_id != finding.engagement_id:
            raise WrongEngagementError("supporting evidence belongs to another engagement")
        if not row.sha256 or not row.source or not row.acquired_at:
            raise ProvenanceError("supporting evidence has incomplete provenance")
        rows.append(row)

    digest = claim_digest(finding)
    if expected_claim_sha256 is not None and expected_claim_sha256 != digest:
        raise ProvenanceError(
            "claim changed since review started; restart verification against the current wording"
        )

    record = VerificationRecord(
        finding_id=finding.id,
        engagement_id=finding.engagement_id,
        reviewer=reviewer,
        method=method,
        evidence_ids=[r.id for r in rows],
        claim_sha256=digest,
    )
    session.add(record)
    await session.flush()
    finding.status = "verified"
    finding.verified_by = reviewer
    finding.verified_at = datetime.now(timezone.utc)
    finding.verification_id = record.id
    await session.flush()
    return record


async def retract_finding(
    session: AsyncSession,
    *,
    finding_id: str,
    author: str,
    reason: str,
    superseded_by: Optional[str] = None,
) -> Finding:
    """Retract a finding with full lineage (FR-7.10)."""
    finding = await session.get(Finding, finding_id)
    if finding is None:
        raise EvidenceError(f"unknown finding {finding_id!r}")
    if finding.status == "retracted":
        return finding
    if superseded_by is not None:
        successor = await session.get(Finding, superseded_by)
        if successor is None or successor.engagement_id != finding.engagement_id:
            raise WrongEngagementError("successor reference must be a finding in the same engagement")
    finding.status = "retracted"
    finding.retracted_by = author
    finding.retraction_reason = reason
    finding.retracted_at = datetime.now(timezone.utc)
    finding.supersedes_id = superseded_by or finding.supersedes_id
    await session.flush()
    return finding


async def propose_finding(
    session: AsyncSession,
    *,
    engagement_id: str,
    title: str,
    severity: str = "info",
    description: Optional[str] = None,
    intent_id: Optional[str] = None,
    node_id: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    correlation_id: Optional[str] = None,
) -> Finding:
    """Model/worker-proposed finding: lands as a candidate, never verified.

    FR-7.08: model assertions alone cannot establish verified status, so
    the only programmatic path to a finding row is candidate/pending.
    """
    if correlation_id is not None:
        metadata = {**(metadata or {}), "correlation_id": correlation_id}
    finding = Finding(
        engagement_id=engagement_id,
        intent_id=intent_id,
        node_id=node_id,
        title=title,
        description=description,
        severity=severity,
        status="candidate",
        metadata_json=metadata or {},
    )
    session.add(finding)
    await session.flush()
    return finding


# ---------------------------------------------------------------------------
# Engagement-scoped repository (FR-7.18)
# ---------------------------------------------------------------------------


class EngagementRepository:
    """Read/write surface for ONE engagement. Every method rejects ids that
    belong to a different engagement, so cross-engagement access fails
    deterministically instead of by convention."""

    def __init__(self, session: AsyncSession, engagement_id: str) -> None:
        self._session = session
        self.engagement_id = engagement_id

    async def _check_finding(self, finding_id: str) -> Finding:
        finding = await self._session.get(Finding, finding_id)
        if finding is None:
            raise EvidenceError(f"unknown finding {finding_id!r}")
        if finding.engagement_id != self.engagement_id:
            raise WrongEngagementError("finding belongs to another engagement")
        return finding

    async def findings(self, *, include_retracted: bool = True) -> list[Finding]:
        query = select(Finding).where(Finding.engagement_id == self.engagement_id)
        if not include_retracted:
            query = query.where(Finding.status != "retracted")
        return (await self._session.execute(query)).scalars().all()

    async def verified_findings(self) -> list[Finding]:
        return (
            await self._session.execute(
                select(Finding)
                .where(
                    Finding.engagement_id == self.engagement_id,
                    Finding.status == "verified",
                )
                .order_by(Finding.severity, Finding.created_at)
            )
        ).scalars().all()

    async def evidence(self, finding_id: Optional[str] = None) -> list[Evidence]:
        query = select(Evidence).where(Evidence.engagement_id == self.engagement_id)
        if finding_id is not None:
            await self._check_finding(finding_id)
            query = query.where(Evidence.finding_id == finding_id)
        return (await self._session.execute(query)).scalars().all()

    async def verification_records(self) -> list[VerificationRecord]:
        return (
            await self._session.execute(
                select(VerificationRecord).where(VerificationRecord.engagement_id == self.engagement_id)
            )
        ).scalars().all()

    async def work_state(self) -> dict[str, int]:
        """Intent counts by status (FR-7.12 state correctness)."""
        rows = (
            await self._session.execute(
                select(Intent.status, func.count())
                .where(Intent.engagement_id == self.engagement_id)
                .group_by(Intent.status)
            )
        ).all()
        return {status: count for status, count in rows}

    async def export_bundle(self, *, redact_secrets: bool = True) -> dict[str, Any]:
        """FR-7.24: everything for this engagement and nothing else.

        Content previews are redacted by default; full raw bytes never leave
        the database in an export.
        """
        findings = await self.findings()
        evidence = await self.evidence()
        verifications = await self.verification_records()
        bundle: dict[str, Any] = {
            "engagement_id": self.engagement_id,
            "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "findings": [
                {
                    "id": f.id,
                    "title": f.title,
                    "severity": f.severity,
                    "status": f.status,
                    "verified_by": f.verified_by,
                    "retracted_by": f.retracted_by,
                    "retraction_reason": f.retraction_reason,
                }
                for f in findings
            ],
            "evidence": [
                {
                    "id": e.id,
                    "finding_id": e.finding_id,
                    "tool_name": e.tool_name,
                    "source": e.source,
                    "acquired_at": e.acquired_at.isoformat(timespec="seconds") if e.acquired_at else None,
                    "sha256": e.sha256,
                    "retention": e.retention,
                    "content_preview": e.content_preview,
                }
                for e in evidence
            ],
            "verifications": [
                {
                    "id": v.id,
                    "finding_id": v.finding_id,
                    "reviewer": v.reviewer,
                    "method": v.method,
                    "evidence_ids": v.evidence_ids,
                    "claim_sha256": v.claim_sha256,
                }
                for v in verifications
            ],
            "work_state": await self.work_state(),
        }
        return redact_obj(bundle) if redact_secrets else bundle

    async def purge_ephemeral_evidence(self) -> int:
        """FR-7.24: delete evidence classified ephemeral for this engagement.

        Returns the row count removed. Other retention classes are untouched;
        other engagements are untouched by construction.
        """
        result = await self._session.execute(
            delete(Evidence).where(
                Evidence.engagement_id == self.engagement_id,
                Evidence.retention == "ephemeral",
            )
        )
        return int(result.rowcount or 0)


async def open_engagement(
    session: AsyncSession, *, name: str, retention_policy: Optional[dict[str, Any]] = None
) -> Engagement:
    engagement = Engagement(name=name, retention_policy=retention_policy or {})
    session.add(engagement)
    await session.flush()
    return engagement


async def get_engagement(session: AsyncSession, engagement_id: str) -> Optional[Engagement]:
    return await session.get(Engagement, engagement_id)
