"""Phase 4: PostgreSQL AgentRegistry for default and dynamic agents.

Revision ID: 0003_phase4_agent_registry
Revises: 0002_phase2_two_graph_queue
Create Date: 2026-12-04
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003_phase4_agent_registry"
down_revision = "0002_phase2_two_graph_queue"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "agents",
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("role", sa.String(length=64), nullable=False),
        sa.Column("system_prompt", sa.Text(), nullable=False, server_default=""),
        sa.Column("llm_profile_id", sa.String(length=128), nullable=True),
        sa.Column("allowed_mcp_categories", JSONB, nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("skill_tags", JSONB, nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column("graph_permissions", JSONB, nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("name"),
    )
    op.create_index("ix_agents_status", "agents", ["status"])


def downgrade() -> None:
    op.drop_index("ix_agents_status", table_name="agents")
    op.drop_table("agents")
