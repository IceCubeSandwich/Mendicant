"""Phase 8: provider-neutral observability (FR-8.02).

Revision ID: 0007_phase8_observability
Revises: 0006_phase7_integrity
Create Date: 2026-12-07

- llm_usage_events.cost_usd becomes nullable: a NULL means the provider
  reported no cost estimate, and unknown must be displayed as unknown,
  never as zero (FR-8.02).
- index on llm_usage_events.error_class for taxonomy rollups (FR-8.08).

The correlation-id default on new intents is a Python-side ORM default;
existing rows stay NULL (legacy), so no server-side change is needed.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007_phase8_observability"
down_revision = "0006_phase7_integrity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("llm_usage_events", "cost_usd", existing_type=sa.Float(), nullable=True)
    op.create_index("ix_llm_usage_events_error_class", "llm_usage_events", ["error_class"])


def downgrade() -> None:
    op.drop_index("ix_llm_usage_events_error_class", table_name="llm_usage_events")
    # Rows with NULL cost become 0.0 on the way back; Phase 8 renderers were
    # the only consumers of the NULL distinction.
    op.execute("UPDATE llm_usage_events SET cost_usd = 0.0 WHERE cost_usd IS NULL")
    op.alter_column("llm_usage_events", "cost_usd", existing_type=sa.Float(), nullable=False)
