"""Phase 2: two-graph store, atomic intent queue, tool audit tables.

Revision ID: 0002_phase2_two_graph_queue
Revises: 0001_phase1_llm_core
Create Date: 2026-12-04
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002_phase2_two_graph_queue"
down_revision = "0001_phase1_llm_core"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "goals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("parent_id", sa.String(length=36), nullable=True),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("completion_criteria", JSONB, nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["parent_id"], ["goals.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_goals_parent_id", "goals", ["parent_id"])
    op.create_index("ix_goals_status", "goals", ["status"])

    op.create_table(
        "intents",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("goal_id", sa.String(length=36), nullable=True),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("skill_tags", JSONB, nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("allowed_mcp_categories", JSONB, nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["goal_id"], ["goals.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_intents_goal_id", "intents", ["goal_id"])
    op.create_index("ix_intents_claim", "intents", ["status", "priority", "created_at"])

    op.create_table(
        "asset_nodes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("node_type", sa.String(length=32), nullable=False),
        sa.Column("value", sa.String(length=512), nullable=False),
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column("source_intent_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["source_intent_id"], ["intents.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_asset_nodes_node_type", "asset_nodes", ["node_type"])
    op.create_index("uq_asset_nodes_type_value", "asset_nodes", ["node_type", "value"], unique=True)
    op.create_index(
        "ix_asset_nodes_metadata_gin", "asset_nodes", ["metadata"], postgresql_using="gin"
    )

    op.create_table(
        "asset_edges",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("src_id", sa.String(length=36), nullable=False),
        sa.Column("dst_id", sa.String(length=36), nullable=False),
        sa.Column("edge_type", sa.String(length=64), nullable=False),
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["src_id"], ["asset_nodes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["dst_id"], ["asset_nodes.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("uq_asset_edges_src_dst_type", "asset_edges", ["src_id", "dst_id", "edge_type"], unique=True)
    op.create_index(
        "ix_asset_edges_metadata_gin", "asset_edges", ["metadata"], postgresql_using="gin"
    )

    op.create_table(
        "findings",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("intent_id", sa.String(length=36), nullable=True),
        sa.Column("node_id", sa.String(length=36), nullable=True),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("severity", sa.String(length=16), nullable=False, server_default="info"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["intent_id"], ["intents.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["node_id"], ["asset_nodes.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_findings_intent_id", "findings", ["intent_id"])
    op.create_index("ix_findings_severity", "findings", ["severity"])
    op.create_index("ix_findings_status", "findings", ["status"])
    op.create_index("ix_findings_metadata_gin", "findings", ["metadata"], postgresql_using="gin")

    op.create_table(
        "evidence",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("finding_id", sa.String(length=36), nullable=True),
        sa.Column("intent_id", sa.String(length=36), nullable=True),
        sa.Column("tool_name", sa.String(length=128), nullable=False),
        sa.Column("ref", sa.String(length=1024), nullable=True),
        sa.Column("content_preview", sa.Text(), nullable=True),
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["finding_id"], ["findings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["intent_id"], ["intents.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_evidence_finding_id", "evidence", ["finding_id"])
    op.create_index("ix_evidence_intent_id", "evidence", ["intent_id"])

    op.create_table(
        "tool_approvals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("intent_id", sa.String(length=36), nullable=True),
        sa.Column("tool_name", sa.String(length=128), nullable=False),
        sa.Column("args", JSONB, nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("decided_by", sa.String(length=128), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["intent_id"], ["intents.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_tool_approvals_status", "tool_approvals", ["status"])

    op.create_table(
        "tool_executions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("intent_id", sa.String(length=36), nullable=True),
        sa.Column("approval_id", sa.String(length=36), nullable=True),
        sa.Column("tool_name", sa.String(length=128), nullable=False),
        sa.Column("args", JSONB, nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column("duration_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("exit_status", sa.String(length=16), nullable=False, server_default="success"),
        sa.Column("blocked_by_scope", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["intent_id"], ["intents.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["approval_id"], ["tool_approvals.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_tool_executions_intent_id", "tool_executions", ["intent_id"])


def downgrade() -> None:
    op.drop_index("ix_tool_executions_intent_id", table_name="tool_executions")
    op.drop_table("tool_executions")
    op.drop_index("ix_tool_approvals_status", table_name="tool_approvals")
    op.drop_table("tool_approvals")
    op.drop_index("ix_evidence_intent_id", table_name="evidence")
    op.drop_index("ix_evidence_finding_id", table_name="evidence")
    op.drop_table("evidence")
    op.drop_index("ix_findings_metadata_gin", table_name="findings")
    op.drop_index("ix_findings_status", table_name="findings")
    op.drop_index("ix_findings_severity", table_name="findings")
    op.drop_index("ix_findings_intent_id", table_name="findings")
    op.drop_table("findings")
    op.drop_index("ix_asset_edges_metadata_gin", table_name="asset_edges")
    op.drop_index("uq_asset_edges_src_dst_type", table_name="asset_edges")
    op.drop_table("asset_edges")
    op.drop_index("ix_asset_nodes_metadata_gin", table_name="asset_nodes")
    op.drop_index("uq_asset_nodes_type_value", table_name="asset_nodes")
    op.drop_index("ix_asset_nodes_node_type", table_name="asset_nodes")
    op.drop_table("asset_nodes")
    op.drop_index("ix_intents_claim", table_name="intents")
    op.drop_index("ix_intents_goal_id", table_name="intents")
    op.drop_table("intents")
    op.drop_index("ix_goals_status", table_name="goals")
    op.drop_index("ix_goals_parent_id", table_name="goals")
    op.drop_table("goals")
