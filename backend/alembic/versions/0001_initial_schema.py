"""Initial frozen Dellivery NDR Rescue schema (7 core tables).

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-25
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "brand_configs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("brand_name", sa.String(length=120), nullable=False),
        sa.Column("tone", sa.String(length=64), nullable=False),
        sa.Column("allowed_actions", JSONType, nullable=False),
        sa.Column("supported_languages", JSONType, nullable=False),
        sa.Column("support_contact", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_brand_configs_brand_name", "brand_configs", ["brand_name"], unique=True)

    op.create_table(
        "shipments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_key_hash", sa.String(length=64), nullable=False),
        sa.Column("ndr_id", sa.String(length=64), nullable=False),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column("brand", sa.String(length=120), nullable=False),
        sa.Column("reason_code", sa.String(length=64), nullable=False),
        sa.Column("courier_remark", sa.Text(), nullable=True),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("payment_mode", sa.String(length=32), nullable=False),
        sa.Column("cod_amount", sa.Integer(), nullable=False),
        sa.Column("customer_name", sa.String(length=120), nullable=False),
        sa.Column("customer_phone", sa.String(length=32), nullable=False),
        sa.Column("preferred_language", sa.String(length=16), nullable=True),
        sa.Column("address_line1", sa.Text(), nullable=False),
        sa.Column("address_city", sa.String(length=80), nullable=False),
        sa.Column("address_pincode", sa.String(length=12), nullable=False),
        sa.Column("items_json", JSONType, nullable=False),
        sa.Column("resolution_status", sa.String(length=32), nullable=False),
        sa.Column("final_action", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_key_hash", "awb", name="uq_shipment_tenant_awb"),
    )
    op.create_index("ix_shipments_tenant_key_hash", "shipments", ["tenant_key_hash"], unique=False)
    op.create_index("ix_shipments_ndr_id", "shipments", ["ndr_id"], unique=False)
    op.create_index("ix_shipments_awb", "shipments", ["awb"], unique=False)
    op.create_index("ix_shipments_brand", "shipments", ["brand"], unique=False)
    op.create_index("ix_shipments_reason_code", "shipments", ["reason_code"], unique=False)
    op.create_index("ix_shipments_resolution_status", "shipments", ["resolution_status"], unique=False)

    op.create_table(
        "conversations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("shipment_id", sa.String(length=36), nullable=False),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column("tenant_key_hash", sa.String(length=64), nullable=False),
        sa.Column("tms_api_key", sa.String(length=512), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("detected_language", sa.String(length=16), nullable=False),
        sa.Column("opted_out", sa.Boolean(), nullable=False),
        sa.Column("reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pending_action_json", JSONType, nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["shipment_id"], ["shipments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_conversations_shipment_id", "conversations", ["shipment_id"], unique=False)
    op.create_index("ix_conversations_awb", "conversations", ["awb"], unique=False)
    op.create_index("ix_conversations_tenant_key_hash", "conversations", ["tenant_key_hash"], unique=False)
    op.create_index("ix_conversations_status", "conversations", ["status"], unique=False)

    op.create_table(
        "messages",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=False),
        sa.Column("sender", sa.String(length=16), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("redacted_text", sa.Text(), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=True),
        sa.Column("metadata_json", JSONType, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_messages_conversation_id", "messages", ["conversation_id"], unique=False)

    op.create_table(
        "tms_outbox",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("tenant_key_hash", sa.String(length=64), nullable=False),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column("action_type", sa.String(length=32), nullable=False),
        sa.Column("endpoint", sa.String(length=256), nullable=False),
        sa.Column("request_payload", JSONType, nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_http_status", sa.Integer(), nullable=True),
        sa.Column("response_payload", JSONType, nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_tms_outbox_idempotency_key", "tms_outbox", ["idempotency_key"], unique=True)
    op.create_index("ix_tms_outbox_tenant_key_hash", "tms_outbox", ["tenant_key_hash"], unique=False)
    op.create_index("ix_tms_outbox_awb", "tms_outbox", ["awb"], unique=False)
    op.create_index("ix_tms_outbox_status", "tms_outbox", ["status"], unique=False)

    op.create_table(
        "timeline_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("shipment_id", sa.String(length=36), nullable=False),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("actor", sa.String(length=32), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("details_json", JSONType, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["shipment_id"], ["shipments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_timeline_events_shipment_id", "timeline_events", ["shipment_id"], unique=False)
    op.create_index("ix_timeline_events_awb", "timeline_events", ["awb"], unique=False)
    op.create_index("ix_timeline_events_event_type", "timeline_events", ["event_type"], unique=False)
    op.create_index("ix_timeline_awb_created", "timeline_events", ["awb", "created_at"], unique=False)

    op.create_table(
        "llm_usage_logs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=True),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=False),
        sa.Column("cost_inr", sa.Float(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_llm_usage_logs_conversation_id", "llm_usage_logs", ["conversation_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_llm_usage_logs_conversation_id", table_name="llm_usage_logs")
    op.drop_table("llm_usage_logs")
    op.drop_index("ix_timeline_awb_created", table_name="timeline_events")
    op.drop_index("ix_timeline_events_event_type", table_name="timeline_events")
    op.drop_index("ix_timeline_events_awb", table_name="timeline_events")
    op.drop_index("ix_timeline_events_shipment_id", table_name="timeline_events")
    op.drop_table("timeline_events")
    op.drop_index("ix_tms_outbox_status", table_name="tms_outbox")
    op.drop_index("ix_tms_outbox_awb", table_name="tms_outbox")
    op.drop_index("ix_tms_outbox_tenant_key_hash", table_name="tms_outbox")
    op.drop_index("ix_tms_outbox_idempotency_key", table_name="tms_outbox")
    op.drop_table("tms_outbox")
    op.drop_index("ix_messages_conversation_id", table_name="messages")
    op.drop_table("messages")
    op.drop_index("ix_conversations_status", table_name="conversations")
    op.drop_index("ix_conversations_tenant_key_hash", table_name="conversations")
    op.drop_index("ix_conversations_awb", table_name="conversations")
    op.drop_index("ix_conversations_shipment_id", table_name="conversations")
    op.drop_table("conversations")
    op.drop_index("ix_shipments_resolution_status", table_name="shipments")
    op.drop_index("ix_shipments_reason_code", table_name="shipments")
    op.drop_index("ix_shipments_brand", table_name="shipments")
    op.drop_index("ix_shipments_awb", table_name="shipments")
    op.drop_index("ix_shipments_ndr_id", table_name="shipments")
    op.drop_index("ix_shipments_tenant_key_hash", table_name="shipments")
    op.drop_table("shipments")
    op.drop_index("ix_brand_configs_brand_name", table_name="brand_configs")
    op.drop_table("brand_configs")
