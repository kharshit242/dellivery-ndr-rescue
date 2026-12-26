from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

JSONType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(UTC)


class EncryptedString(TypeDecorator):
    """Transparently encrypts credentials at rest using Fernet (enc:v1:...) with legacy read compatibility."""

    impl = String(512)
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: Any) -> str | None:
        if value is None or value == "":
            return value
        from app.services.security import encrypt_secret

        return encrypt_secret(value)

    def process_result_value(self, value: str | None, dialect: Any) -> str | None:
        if value is None or value == "":
            return value
        from app.services.security import decrypt_secret

        return decrypt_secret(value)


class Base(DeclarativeBase):
    pass


class BrandConfig(Base):
    """G2: Per-brand tone, allowed actions, and supported languages (global brand policy catalog)."""

    __tablename__ = "brand_configs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    brand_name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    tone: Mapped[str] = mapped_column(String(64), default="warm_professional")
    allowed_actions: Mapped[list[str]] = mapped_column(
        JSONType, default=lambda: ["reattempt", "address_update", "prepaid", "rto"]
    )
    supported_languages: Mapped[list[str]] = mapped_column(
        JSONType, default=lambda: ["en", "hinglish", "hi", "ta"]
    )
    support_contact: Mapped[str] = mapped_column(String(120), default="support@dellivery.in")
    auto_outreach_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Shipment(Base):
    """Normalized NDR shipment record ingested from TMS sandbox."""

    __tablename__ = "shipments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_key_hash: Mapped[str] = mapped_column(String(64), index=True)
    ndr_id: Mapped[str] = mapped_column(String(64), index=True)
    awb: Mapped[str] = mapped_column(String(64), index=True)
    brand: Mapped[str] = mapped_column(String(120), index=True)
    reason_code: Mapped[str] = mapped_column(String(64), index=True)
    courier_remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt_no: Mapped[int] = mapped_column(Integer, default=1)
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    payment_mode: Mapped[str] = mapped_column(String(32), default="COD")
    cod_amount: Mapped[int] = mapped_column(Integer, default=0)

    # Customer PII stored in DB for ops & TMS sync; NEVER passed raw to LLM prompts or INFO logs
    customer_name: Mapped[str] = mapped_column(String(120))
    customer_phone: Mapped[str] = mapped_column(String(32))
    preferred_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    address_line1: Mapped[str] = mapped_column(Text)
    address_city: Mapped[str] = mapped_column(String(80))
    address_pincode: Mapped[str] = mapped_column(String(12))
    items_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)

    resolution_status: Mapped[str] = mapped_column(
        String(32), default="pending", index=True
    )  # pending | active | rescued | rto | escalated | opted_out
    final_action: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    conversations: Mapped[list[Conversation]] = relationship(back_populates="shipment")
    timeline_events: Mapped[list[TimelineEvent]] = relationship(back_populates="shipment")

    __table_args__ = (
        UniqueConstraint("tenant_key_hash", "awb", name="uq_shipment_tenant_awb"),
    )


class Conversation(Base):
    """Per-shipment customer chat session (web UI or /api/eval/* hook)."""

    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    shipment_id: Mapped[str] = mapped_column(ForeignKey("shipments.id", ondelete="CASCADE"), index=True)
    awb: Mapped[str] = mapped_column(String(64), index=True)
    tenant_key_hash: Mapped[str] = mapped_column(String(64), index=True)
    # Fernet-encrypted at rest (enc:v1:...) so synchronous write-backs can authenticate to TMS safely
    tms_api_key: Mapped[str] = mapped_column(EncryptedString())

    status: Mapped[str] = mapped_column(
        String(32), default="active", index=True
    )  # active | awaiting_confirmation | resolved | escalated | closed_abuse | opted_out
    mode: Mapped[str] = mapped_column(String(16), default="ai")  # ai | human
    detected_language: Mapped[str] = mapped_column(String(16), default="en")
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False)
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Stores Turn-1 extracted structured proposal until customer confirms on Turn 2
    pending_action_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    shipment: Mapped[Shipment] = relationship(back_populates="conversations")
    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation", order_by="Message.created_at"
    )

    __table_args__ = (
        Index(
            "uq_conv_one_active_per_shipment",
            "shipment_id",
            unique=True,
            postgresql_where=text("status IN ('active', 'awaiting_confirmation')"),
            sqlite_where=text("status IN ('active', 'awaiting_confirmation')"),
        ),
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    sender: Mapped[str] = mapped_column(String(16))  # agent | customer | human_ops | system
    text: Mapped[str] = mapped_column(Text)
    redacted_text: Mapped[str] = mapped_column(Text)  # Safe for logs/exports
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class TmsOutbox(Base):
    """M2 + M4: Persistent Idempotency-Key registry preventing double-booking across retries/crashes."""

    __tablename__ = "tms_outbox"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    tenant_key_hash: Mapped[str] = mapped_column(String(64), index=True)
    awb: Mapped[str] = mapped_column(String(64), index=True)
    action_type: Mapped[str] = mapped_column(String(32))  # reattempt | address_update | prepaid | rto | opt_out
    endpoint: Mapped[str] = mapped_column(String(256))
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSONType)
    status: Mapped[str] = mapped_column(
        String(24), default="pending", index=True
    )  # pending | succeeded | failed | rejected | superseded
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class TimelineEvent(Base):
    """M4: Chronological per-shipment audit trail shown in Ops Console."""

    __tablename__ = "timeline_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    shipment_id: Mapped[str] = mapped_column(ForeignKey("shipments.id", ondelete="CASCADE"), index=True)
    awb: Mapped[str] = mapped_column(String(64), index=True)
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    actor: Mapped[str] = mapped_column(String(32), default="system")  # system | ai_agent | customer | ops_human | tms
    summary: Mapped[str] = mapped_column(Text)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    shipment: Mapped[Shipment] = relationship(back_populates="timeline_events")

    __table_args__ = (Index("ix_timeline_awb_created", "awb", "created_at"),)


class LlmUsageLog(Base):
    """G1: Per-turn token and INR cost accounting for ₹/rescued shipment KPI."""

    __tablename__ = "llm_usage_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    provider: Mapped[str] = mapped_column(String(32))  # gemini | nvidia_nim
    model: Mapped[str] = mapped_column(String(64))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    cost_inr: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PollerState(Base):
    """Persisted background poller pagination cursor across restarts (AUD-05)."""

    __tablename__ = "poller_state"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    cursor_page: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class RevokedToken(Base):
    """Persistent server-side ops session token revocation list across restarts/replicas (AUD-01, AUD-42)."""

    __tablename__ = "revoked_tokens"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
