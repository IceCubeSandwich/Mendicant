"""Phase 6.1: steering_events audit table for root-chat steering.

Revision ID: 0004_phase6_steering_events
Revises: 0003_phase4_agent_registry
Create Date: 2026-12-04
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_phase6_steering_events"
down_revision = "0003_phase4_agent_registry"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "steering_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("operator_input", sa.Text(), nullable=False),
        sa.Column("classification", sa.String(length=32), nullable=False),
        sa.Column("action", JSONB, nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column("confirmed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("applied", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_steering_events_confirmed_created",
        "steering_events",
        ["confirmed", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_steering_events_confirmed_created", table_name="steering_events")
    op.drop_table("steering_events")
