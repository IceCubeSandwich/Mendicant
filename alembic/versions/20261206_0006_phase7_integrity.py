"""Phase 7: engagement isolation, evidence provenance, verification lineage,
approval integrity, correlation ids.

Revision ID: 0006_phase7_integrity
Revises: 0005_phase6_approval_metadata
Create Date: 2026-12-06

Adds:
- engagements (one authorized assessment engagement; all exploration
  artifacts carry engagement_id, FR-7.18)
- verification_records (independent review provenance, FR-7.09)
- evidence provenance: engagement_id, source, acquired_at, sha256,
  retention (FR-7.07)
- finding verification/retraction lineage (FR-7.08/7.09/7.10)
- tool_approvals args_sha256 + policy_revision (FR-7.14)
- correlation ids on intents, approvals, executions, usage (FR-8.01)
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006_phase7_integrity"
down_revision = "0005_phase6_approval_metadata"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "engagements",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=256), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("retention_policy", JSONB, nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_engagements_status", "engagements", ["status"])

    op.create_table(
        "verification_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("finding_id", sa.String(length=36), nullable=False),
        sa.Column("engagement_id", sa.String(length=36), nullable=True),
        sa.Column("reviewer", sa.String(length=128), nullable=False),
        sa.Column("method", sa.String(length=32), nullable=False),
        sa.Column("evidence_ids", JSONB, nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("claim_sha256", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["finding_id"], ["findings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["engagement_id"], ["engagements.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_verification_records_finding_id", "verification_records", ["finding_id"])
    op.create_index("ix_verification_records_engagement_id", "verification_records", ["engagement_id"])

    op.add_column("intents", sa.Column("engagement_id", sa.String(length=36), nullable=True))
    op.add_column("intents", sa.Column("correlation_id", sa.String(length=36), nullable=True))
    op.create_index("ix_intents_engagement_id", "intents", ["engagement_id"])
    op.create_index("ix_intents_correlation_id", "intents", ["correlation_id"])
    op.create_foreign_key(
        "fk_intents_engagement_id", "intents", "engagements", ["engagement_id"], ["id"], ondelete="SET NULL"
    )

    op.add_column("findings", sa.Column("engagement_id", sa.String(length=36), nullable=True))
    op.add_column("findings", sa.Column("verified_by", sa.String(length=128), nullable=True))
    op.add_column("findings", sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("findings", sa.Column("verification_id", sa.String(length=36), nullable=True))
    op.add_column("findings", sa.Column("retracted_by", sa.String(length=128), nullable=True))
    op.add_column("findings", sa.Column("retraction_reason", sa.Text(), nullable=True))
    op.add_column("findings", sa.Column("retracted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("findings", sa.Column("supersedes_id", sa.String(length=36), nullable=True))
    op.create_index("ix_findings_engagement_id", "findings", ["engagement_id"])
    op.create_foreign_key(
        "fk_findings_engagement_id", "findings", "engagements", ["engagement_id"], ["id"], ondelete="SET NULL"
    )
    op.create_foreign_key(
        "fk_findings_verification_id",
        "findings",
        "verification_records",
        ["verification_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column("evidence", sa.Column("engagement_id", sa.String(length=36), nullable=True))
    op.add_column("evidence", sa.Column("source", sa.String(length=256), nullable=True))
    op.add_column("evidence", sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("evidence", sa.Column("sha256", sa.String(length=64), nullable=True))
    op.add_column(
        "evidence",
        sa.Column("retention", sa.String(length=32), nullable=False, server_default="standard"),
    )
    op.add_column("evidence", sa.Column("correlation_id", sa.String(length=36), nullable=True))
    op.create_index("ix_evidence_engagement_id", "evidence", ["engagement_id"])
    op.create_index("ix_evidence_correlation_id", "evidence", ["correlation_id"])
    op.create_foreign_key(
        "fk_evidence_engagement_id", "evidence", "engagements", ["engagement_id"], ["id"], ondelete="SET NULL"
    )

    op.add_column("tool_approvals", sa.Column("args_sha256", sa.String(length=64), nullable=True))
    op.add_column("tool_approvals", sa.Column("policy_revision", sa.Integer(), nullable=True))
    op.add_column("tool_approvals", sa.Column("correlation_id", sa.String(length=36), nullable=True))
    op.create_index("ix_tool_approvals_correlation_id", "tool_approvals", ["correlation_id"])

    op.add_column("tool_executions", sa.Column("correlation_id", sa.String(length=36), nullable=True))
    op.create_index("ix_tool_executions_correlation_id", "tool_executions", ["correlation_id"])

    op.add_column("llm_usage_events", sa.Column("correlation_id", sa.String(length=36), nullable=True))
    op.create_index("ix_llm_usage_events_correlation_id", "llm_usage_events", ["correlation_id"])


def downgrade() -> None:
    op.drop_index("ix_llm_usage_events_correlation_id", table_name="llm_usage_events")
    op.drop_column("llm_usage_events", "correlation_id")
    op.drop_index("ix_tool_executions_correlation_id", table_name="tool_executions")
    op.drop_column("tool_executions", "correlation_id")
    op.drop_index("ix_tool_approvals_correlation_id", table_name="tool_approvals")
    op.drop_column("tool_approvals", "correlation_id")
    op.drop_column("tool_approvals", "policy_revision")
    op.drop_column("tool_approvals", "args_sha256")
    op.drop_constraint("fk_evidence_engagement_id", "evidence", type_="foreignkey")
    op.drop_index("ix_evidence_correlation_id", table_name="evidence")
    op.drop_index("ix_evidence_engagement_id", table_name="evidence")
    op.drop_column("evidence", "correlation_id")
    op.drop_column("evidence", "retention")
    op.drop_column("evidence", "sha256")
    op.drop_column("evidence", "acquired_at")
    op.drop_column("evidence", "source")
    op.drop_column("evidence", "engagement_id")
    op.drop_constraint("fk_findings_verification_id", "findings", type_="foreignkey")
    op.drop_constraint("fk_findings_engagement_id", "findings", type_="foreignkey")
    op.drop_index("ix_findings_engagement_id", table_name="findings")
    op.drop_column("findings", "supersedes_id")
    op.drop_column("findings", "retracted_at")
    op.drop_column("findings", "retraction_reason")
    op.drop_column("findings", "retracted_by")
    op.drop_column("findings", "verification_id")
    op.drop_column("findings", "verified_at")
    op.drop_column("findings", "verified_by")
    op.drop_column("findings", "engagement_id")
    op.drop_constraint("fk_intents_engagement_id", "intents", type_="foreignkey")
    op.drop_index("ix_intents_correlation_id", table_name="intents")
    op.drop_index("ix_intents_engagement_id", table_name="intents")
    op.drop_column("intents", "correlation_id")
    op.drop_column("intents", "engagement_id")
    op.drop_table("verification_records")
    op.drop_index("ix_engagements_status", table_name="engagements")
    op.drop_table("engagements")
