"""Phase 9.4: skills governance records (FR-9.08).

Revision ID: 0008_phase9_skills_governance
Revises: 0007_phase8_observability
Create Date: 2026-12-08

- skill_governance table: one row per installed skill documenting the
  version, origin, trust classification and allowed permissions as last
  documented. `/skills review` diffs this table against the live
  catalog without executing any skill or tool.

Trust classification and permissions are operator-facing labels; the
migration stores them verbatim (no enum) so new classifications do not
require schema changes.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008_phase9_skills_governance"
down_revision = "0007_phase8_observability"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "skill_governance",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("origin", sa.String(length=256), nullable=False, server_default=""),
        sa.Column("trust", sa.String(length=32), nullable=False, server_default="unreviewed"),
        sa.Column(
            "permissions",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("source", sa.String(length=256), nullable=False, server_default=""),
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
        sa.UniqueConstraint("name", name="uq_skill_governance_name"),
    )


def downgrade() -> None:
    op.drop_table("skill_governance")
