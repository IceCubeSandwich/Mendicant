"""SQLAlchemy 2.0 async models for the Mendicant schema.

Implements PRD Part 4.1 table groups:
- Agent and LLM Config: llm_profiles, llm_pools
- Safety and Telemetry: llm_usage_events
- Asset Graph: asset_nodes, asset_edges (Phase 2)
- Exploration Graph: goals, intents, findings, evidence (Phase 2)
- Atomic Intent Queue: intents (Phase 2)
- Safety: tool_approvals, tool_executions (Phase 2)
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class LLMProfile(TimestampMixin, Base):
    """FR-3.1 / FR-3.2 / FR-3.3: reusable named LLM profile."""

    __tablename__ = "llm_profiles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(192), nullable=False)
    base_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    api_key_env: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    secret_ref: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    temperature: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    max_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    timeout_s: Mapped[float] = mapped_column(Float, nullable=False, default=60.0)
    max_concurrent: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # Keyless native Ollama support (FR-3.3).
    context_window_k: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    keep_alive: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Open-ended provider parameters without schema churn.
    extra_params: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    # Live health mirrored from llmpool cooldown state (ephemeral, refreshed in place).
    health: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    cooldown_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<LLMProfile {self.id} ({self.provider}/{self.model})>"


class LLMPool(TimestampMixin, Base):
    """FR-3.4: ordered failover pool with automatic cooldown."""

    __tablename__ = "llm_pools"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    strategy: Mapped[str] = mapped_column(String(32), nullable=False, default="failover")
    # Ordered list of llm_profiles.id, highest priority first.
    members: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<LLMPool {self.id} strategy={self.strategy} members={len(self.members)}>"


class LLMUsageEvent(Base):
    """Immutable audit log of LLM calls (FR in Part 4.1 Safety and Telemetry)."""

    __tablename__ = "llm_usage_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[str] = mapped_column(String(64), nullable=False)
    pool_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    agent_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    ok: Mapped[bool] = mapped_column(nullable=False, default=True)
    error_class: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cached_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    #: FR-8.02: NULL means the provider reported no cost estimate; unknown
    #: must never be presented as zero.
    cost_usd: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    #: FR-8.01 correlation id; FR-8.03 the recorded profile_id/provider is
    #: the ACTUAL destination served, not the configured preference.
    correlation_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_llm_usage_events_profile_created", "profile_id", "created_at"),
        Index("ix_llm_usage_events_agent_created", "agent_name", "created_at"),
    )


# ---------------------------------------------------------------------------
# Phase 2: Asset Graph and Exploration Graph (PRD 4.1).
# ---------------------------------------------------------------------------

#: Asset node types (hosts, domains, subdomains, ports, services, endpoints, credentials).
ASSET_NODE_TYPES = ("host", "domain", "subdomain", "port", "service", "endpoint", "credential")
#: Intent lifecycle (PRD 1.5 / 4.1). "interrupted" marks work cut short by a
#: restart or emergency stop (FR-7.20/FR-7.22): it is never auto-replayed and
#: never presented as completed. "cancelled" is operator-aborted work.
INTENT_STATUSES = ("queued", "running", "completed", "failed", "retracted", "interrupted", "cancelled")
#: Finding lifecycle. "pending" is an unreviewed observation; "candidate" is a
#: model-proposed finding awaiting review; "verified" requires independent
#: review provenance (FR-7.08/FR-7.09); "retracted" keeps its lineage (FR-7.10).
#: Retracted rows stay in the audit trail but are excluded from Planner and
#: Report Writer queries via indexed predicates (FR-4.6).
FINDING_STATUSES = ("pending", "candidate", "verified", "retracted")
FINDING_SEVERITIES = ("critical", "high", "medium", "low", "info")
#: Evidence retention classifications (FR-7.24).
RETENTION_CLASSES = ("ephemeral", "standard", "regulated")


def _uuid() -> str:
    return str(uuid.uuid4())


class Engagement(TimestampMixin, Base):
    """One authorized assessment engagement (FR-7.18).

    Every persisted exploration artifact (intents, findings, evidence,
    approvals, usage rows) carries an engagement_id; repository queries are
    scoped by it so cross-engagement reads and writes are rejected by
    construction.
    """

    __tablename__ = "engagements"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", index=True)
    #: Retention/deletion policy for this engagement's evidence (FR-7.24).
    retention_policy: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class AssetNode(TimestampMixin, Base):
    """Asset Graph node: host, domain, subdomain, port, service, endpoint, credential."""

    __tablename__ = "asset_nodes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    node_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    value: Mapped[str] = mapped_column(String(512), nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    source_intent_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("intents.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        Index("ix_asset_nodes_metadata_gin", "metadata", postgresql_using="gin"),
        Index("uq_asset_nodes_type_value", "node_type", "value", unique=True),
    )


class AssetEdge(TimestampMixin, Base):
    """Typed relationship between two asset nodes."""

    __tablename__ = "asset_edges"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    src_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("asset_nodes.id", ondelete="CASCADE"), nullable=False
    )
    dst_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("asset_nodes.id", ondelete="CASCADE"), nullable=False
    )
    edge_type: Mapped[str] = mapped_column(String(64), nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, nullable=False, default=dict)

    __table_args__ = (
        Index("ix_asset_edges_metadata_gin", "metadata", postgresql_using="gin"),
        Index("uq_asset_edges_src_dst_type", "src_id", "dst_id", "edge_type", unique=True),
    )


class Goal(TimestampMixin, Base):
    """Exploration Graph Goal DAG node with completion criteria (PRD 1.5)."""

    __tablename__ = "goals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    parent_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("goals.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", index=True)
    completion_criteria: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Goal {self.id} {self.status} {self.title[:40]!r}>"


class Intent(TimestampMixin, Base):
    """Atomic queue item. Workers claim rows with SELECT ... FOR UPDATE SKIP LOCKED."""

    __tablename__ = "intents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    goal_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("goals.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: Engagement isolation (FR-7.18): null only for pre-Phase-7 legacy rows.
    engagement_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("engagements.id", ondelete="SET NULL"), nullable=True, index=True
    )
    instruction: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    #: Higher number = more urgent. Claim order: priority DESC, created_at ASC.
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    worker_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    skill_tags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    allowed_mcp_categories: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    #: FR-8.01: correlation id linking this intent's bus events, approval,
    #: tool executions and usage rows. Every new intent gets one; NULL only
    #: on pre-Phase-7 legacy rows.
    correlation_id: Mapped[Optional[str]] = mapped_column(
        String(36), nullable=True, index=True, default=_uuid
    )

    __table_args__ = (
        Index("ix_intents_claim", "status", "priority", "created_at"),
    )


class VerificationRecord(Base):
    """Independent review provenance for one verified finding (FR-7.09).

    `method` is "human" (reviewer "human:<identity>") or "deterministic"
    (reviewer names the validation, e.g. "deterministic:replay-check"). A
    model assertion alone can never create this row: callers must reference
    supporting evidence rows, and synthetic unsupported claims are refused
    (see agents/evidence.py).
    """

    __tablename__ = "verification_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    finding_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("findings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    engagement_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("engagements.id", ondelete="SET NULL"), nullable=True, index=True
    )
    reviewer: Mapped[str] = mapped_column(String(128), nullable=False)
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    #: References to the supporting evidence rows (FR-7.09).
    evidence_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    #: Digest of the verified claim bytes, so the record binds to the exact
    #: wording that was reviewed, not to a later edit (FR-7.14 spirit).
    claim_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Finding(TimestampMixin, Base):
    """Verified (or retracted) finding with severity rating (PRD 4.1)."""

    __tablename__ = "findings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    intent_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("intents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    node_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("asset_nodes.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="info", index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    #: FR-7.18 engagement isolation.
    engagement_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("engagements.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: FR-7.09 verification provenance: set only through verify_finding().
    verified_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        # Named so metadata.drop_all can break the findings <->
        # verification_records cycle deterministically.
        ForeignKey("verification_records.id", ondelete="SET NULL", name="fk_findings_verification_id"),
        nullable=True,
    )
    #: FR-7.10 retraction lineage.
    retracted_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    retraction_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    retracted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Reference to the record that superseded this one, if any.
    supersedes_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, nullable=False, default=dict)

    __table_args__ = (
        Index("ix_findings_metadata_gin", "metadata", postgresql_using="gin"),
    )


class Evidence(Base):
    """Raw tool output reference linked to a finding and/or intent."""

    __tablename__ = "evidence"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    finding_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("findings.id", ondelete="CASCADE"), nullable=True, index=True
    )
    intent_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("intents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: FR-7.07 provenance: engagement, source, acquisition time, content
    #: digest, retention classification. Evidence missing sha256/source can
    #: never back a verified finding (enforced in agents/evidence.py).
    engagement_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("engagements.id", ondelete="SET NULL"), nullable=True, index=True
    )
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False)
    source: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    acquired_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    retention: Mapped[str] = mapped_column(String(32), nullable=False, default="standard")
    ref: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    content_preview: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    #: FR-8.01 correlation id.
    correlation_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ToolApproval(Base):
    """HITL approval record (FR-4.5)."""

    __tablename__ = "tool_approvals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    intent_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("intents.id", ondelete="SET NULL"), nullable=True
    )
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False)
    args: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    #: FR-7.14 approval integrity: digest of the exact args reviewed at
    #: request time, and the policy revision in force. Execution refuses a
    #: digest mismatch or a stale revision, so edited args or drifted policy
    #: invalidate the approval instead of silently widening it.
    args_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    policy_revision: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    #: FR-8.01 correlation id.
    correlation_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    #: FR-6.2.6: audit extras such as the field-level edit trail.
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    decided_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AgentRecord(TimestampMixin, Base):
    """PostgreSQL AgentRegistry row for default and dynamically created agents.

    Persists AgentSpec definitions across restarts (FR-2.4); the runtime
    re-subscribes registered workers to the intent queue on boot.
    """

    __tablename__ = "agents"

    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    role: Mapped[str] = mapped_column(String(64), nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    llm_profile_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    allowed_mcp_categories: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    skill_tags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    graph_permissions: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", index=True)


class SteeringEvent(Base):
    """Root-chat steering audit trail (FR-6.1.4).

    One row per classified operator input: what was typed, how the Root
    Orchestrator classified it, the structured action JSON, and whether the
    operator confirmed and the change was applied. Report Writer cites
    confirmed rows in an appendix.
    """

    __tablename__ = "steering_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    operator_input: Mapped[str] = mapped_column(Text, nullable=False)
    classification: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    applied: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_steering_events_confirmed_created", "confirmed", "created_at"),
    )


class ToolExecution(Base):
    """Immutable audit log of MCP tool runs (PRD 4.1 Safety and Telemetry)."""

    __tablename__ = "tool_executions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    intent_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("intents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    approval_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("tool_approvals.id", ondelete="SET NULL"), nullable=True
    )
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False)
    args: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    exit_status: Mapped[str] = mapped_column(String(16), nullable=False, default="success")
    blocked_by_scope: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: FR-8.01 correlation id.
    correlation_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SkillGovernance(Base):
    """FR-9.08: documented governance state for installed skills.

    One row per installed skill recording the version, origin, trust
    classification and allowed permissions as last documented. Diffing
    this table against the live catalog powers ``/skills review``
    without executing any skill or tool.
    """

    __tablename__ = "skill_governance"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    version: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    origin: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    trust: Mapped[str] = mapped_column(String(32), nullable=False, default="unreviewed")
    permissions: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    #: Where the documentation came from (config file, "builtin", ...).
    source: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
