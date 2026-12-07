"""Phase 6.2: tool_approvals.metadata JSONB for the edit trail.

Revision ID: 0005_phase6_approval_metadata
Revises: 0004_phase6_steering_events
Create Date: 2026-12-04
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_phase6_approval_metadata"
down_revision = "0004_phase6_steering_events"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.add_column(
        "tool_approvals",
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::json")),
    )


def downgrade() -> None:
    op.drop_column("tool_approvals", "metadata")
