"""Add per-brand auto_outreach_enabled, poller_state table, and active-conversation partial unique index.

Revision ID: 0002_phase3_schema
Revises: 0001_initial
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_phase3_schema"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "brand_configs",
        sa.Column(
            "auto_outreach_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )

    op.create_table(
        "poller_state",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("cursor_page", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )

    op.create_index(
        "uq_conv_one_active_per_shipment",
        "conversations",
        ["shipment_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('active', 'awaiting_confirmation')"),
        sqlite_where=sa.text("status IN ('active', 'awaiting_confirmation')"),
    )


def downgrade() -> None:
    op.drop_index("uq_conv_one_active_per_shipment", table_name="conversations")
    op.drop_table("poller_state")
    op.drop_column("brand_configs", "auto_outreach_enabled")
