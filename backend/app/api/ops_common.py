from __future__ import annotations

import re
import statistics
from datetime import UTC, datetime
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Conversation, Shipment
from app.services.security import extract_client_ip
from app.services.tms_client import hash_api_key

ESTIMATED_WHATSAPP_UTILITY_INR = 0.12

ALLOWED_BRAND_ACTIONS = Literal["reattempt", "address_update", "prepaid", "rto"]
ALLOWED_LANGUAGES = Literal["en", "hinglish", "hi", "ta"]
ALLOWED_TONES = {
    "warm_professional",
    "warm_friendly",
    "friendly_casual",
    "concise_direct",
    "formal_premium",
    "helpful_empathetic",
}
_CONTACT_RE = re.compile(r"^(?:[^@\s]+@[^@\s]+\.[^@\s]+|[+\d][\d\s\-()]{6,20})$")


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _iso_utc(dt: datetime | None) -> str | None:
    u = _ensure_utc(dt)
    return u.isoformat().replace("+00:00", "Z") if u else None


def _ops_tenant_hash() -> str:
    """Fails closed when TMS_API_KEY is empty so tenant isolation can never be bypassed (AUD-19)."""
    key = (get_settings().tms_api_key or "").strip()
    if not key:
        raise HTTPException(
            status_code=503,
            detail="TMS_API_KEY is not configured; ops tenant isolation cannot be verified",
        )
    return hash_api_key(key)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _client_ip(request: Request) -> str:
    return extract_client_ip(request, get_settings())


async def _find_ops_shipment(
    db: AsyncSession, shipment_ref: str, tenant_hash: str
) -> Shipment | None:
    """Resolves a tenant-scoped shipment by immutable Shipment.id (preferred) or AWB (AUD-19)."""
    stmt = (
        select(Shipment)
        .where(
            Shipment.tenant_key_hash == tenant_hash,
            or_(Shipment.id == shipment_ref, Shipment.awb == shipment_ref),
        )
        .order_by(desc(Shipment.updated_at))
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def _find_ops_conversation(
    db: AsyncSession, conversation_id: str, tenant_hash: str
) -> Conversation | None:
    stmt = select(Conversation).where(
        Conversation.tenant_key_hash == tenant_hash,
        Conversation.id == conversation_id,
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def compute_median_resolution_secs(db: AsyncSession, tenant_hash: str) -> float:
    """Dialect-aware median resolution duration: SQL percentile_cont on Postgres, Python fallback on SQLite (AUD-26)."""
    bind = db.get_bind()
    dialect_name = bind.dialect.name if bind is not None else ""
    if dialect_name == "postgresql":
        duration_expr = func.extract("epoch", Conversation.resolved_at - Conversation.created_at)
        stmt = select(func.percentile_cont(0.5).within_group(duration_expr)).where(
            Conversation.tenant_key_hash == tenant_hash,
            Conversation.resolved_at.is_not(None),
            Conversation.resolved_at >= Conversation.created_at,
        )
        val = (await db.execute(stmt)).scalar()
        return round(float(val), 1) if val is not None else 0.0

    resolved_convs = (
        await db.execute(
            select(Conversation.created_at, Conversation.resolved_at).where(
                Conversation.tenant_key_hash == tenant_hash,
                Conversation.resolved_at.is_not(None),
            )
        )
    ).all()
    durations_secs: list[float] = []
    for created_at, resolved_at in resolved_convs:
        c_utc, r_utc = _ensure_utc(created_at), _ensure_utc(resolved_at)
        if c_utc and r_utc and r_utc >= c_utc:
            durations_secs.append((r_utc - c_utc).total_seconds())
    return round(statistics.median(durations_secs), 1) if durations_secs else 0.0


# --- Shared Request Schemas ---

class OpsLoginReq(BaseModel):
    email: str = Field(min_length=3, max_length=160)
    password: str = Field(min_length=1, max_length=200)


class TakeoverReq(BaseModel):
    mode: Literal["ai", "human"]


class HumanReplyReq(BaseModel):
    text: str = Field(min_length=1, max_length=1000)

    @field_validator("text")
    @classmethod
    def _strip_non_empty(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Reply text cannot be empty")
        return s


class ManualActionReq(BaseModel):
    action: Literal["reattempt", "address_update", "prepaid", "rto"]
    date: str | None = None
    slot: Literal["morning", "afternoon", "evening"] | None = None
    line1: str | None = None
    landmark: str | None = None
    city: str | None = None
    pincode: str | None = None
    reason: str | None = None


class BrandConfigUpdateReq(BaseModel):
    tone: str | None = None
    allowed_actions: list[ALLOWED_BRAND_ACTIONS] | None = None
    supported_languages: list[ALLOWED_LANGUAGES] | None = None
    support_contact: str | None = None
    auto_outreach_enabled: bool | None = None

    @field_validator("tone")
    @classmethod
    def _validate_tone(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip().lower()
        if cleaned not in ALLOWED_TONES:
            raise ValueError(f"Unsupported tone '{v}'. Allowed: {sorted(ALLOWED_TONES)}")
        return cleaned

    @field_validator("allowed_actions")
    @classmethod
    def _validate_actions(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        deduped = list(dict.fromkeys(v))
        if not deduped:
            raise ValueError("At least one allowed action must remain enabled")
        return deduped

    @field_validator("supported_languages")
    @classmethod
    def _validate_languages(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        deduped = list(dict.fromkeys(v))
        if not deduped:
            raise ValueError("At least one supported language must remain enabled")
        return deduped

    @field_validator("support_contact")
    @classmethod
    def _validate_contact(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned or not _CONTACT_RE.match(cleaned):
            raise ValueError("support_contact must be a valid email address or phone number")
        return cleaned


class SyncNowReq(BaseModel):
    max_pages: int = Field(default=1, ge=1, le=5)
    auto_start_conversations: bool = False


class UndoOptOutReq(BaseModel):
    reason: str = Field(min_length=3, max_length=300)
