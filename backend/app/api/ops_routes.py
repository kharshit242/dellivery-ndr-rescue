from __future__ import annotations

import hmac
import json
import re
import statistics
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    BrandConfig,
    Conversation,
    LlmUsageLog,
    Message,
    Shipment,
    TimelineEvent,
    TmsOutbox,
)
from app.db.session import get_db
from app.services.ndr_schema import parse_ndr_payload
from app.services.outbox_effects import apply_tms_write_outcome
from app.services.poller import in_quiet_hours_ist, sync_open_ndrs
from app.services.safety import mask_phone_display, redact_for_logs
from app.services.security import (
    OpsUser,
    authenticate_ops_user,
    create_chat_token,
    create_ops_token,
    extract_client_ip,
    require_ops_admin,
    require_ops_auth,
    revoke_ops_token,
)
from app.services.tms_client import TMSClientError, hash_api_key
from app.services.validators import validate_reattempt_date, verify_pincode_serviceability

router = APIRouter(prefix="/api", tags=["ops"])

ESTIMATED_WHATSAPP_UTILITY_INR = 0.12

ALLOWED_BRAND_ACTIONS = Literal["reattempt", "address_update", "prepaid", "rto"]
ALLOWED_LANGUAGES = Literal["en", "hinglish", "hi", "ta"]
ALLOWED_TONES = {
    "calm_professional",
    "friendly_warm",
    "energetic_concise",
    "upbeat_polite",
    "warm_caring",
    "casual_friendly",
    "crisp_helpful",
    "direct_polite",
    "modern_concise",
    "playful_polite",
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
    db: AsyncSession, awb: str, tenant_hash: str
) -> Shipment | None:
    stmt = (
        select(Shipment)
        .where(Shipment.tenant_key_hash == tenant_hash, Shipment.awb == awb)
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


# --- Request Schemas ---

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


# --- 0. Ops Authentication (AUD-01) ---

@router.post("/ops/auth/login")
async def ops_login(body: OpsLoginReq):
    user = authenticate_ops_user(body.email, body.password, get_settings())
    if not user:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    token, expires_in = create_ops_token(user, get_settings())
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": {"email": user.email, "name": user.name, "role": user.role},
    }


@router.get("/ops/auth/me")
async def ops_me(user: OpsUser = Depends(require_ops_auth)):
    return {"email": user.email, "name": user.name, "role": user.role}


@router.post("/ops/auth/logout")
async def ops_logout(
    request: Request,
    user: OpsUser = Depends(require_ops_auth),
):
    auth = (request.headers.get("Authorization") or "").strip()
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    revoked = revoke_ops_token(token, get_settings())
    return {"status": "logged_out", "revoked": revoked, "email": user.email}


# --- 1. Live KPIs & Unit Economics ---

@router.get("/ops/metrics")
async def get_ops_metrics(
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    tenant_hash = _ops_tenant_hash()

    ship_filter = [Shipment.tenant_key_hash == tenant_hash]
    conv_filter = [Conversation.tenant_key_hash == tenant_hash]

    total_shipments = (
        await db.execute(select(func.count(Shipment.id)).where(*ship_filter))
    ).scalar() or 0
    contacted = (
        await db.execute(select(func.count(func.distinct(Conversation.shipment_id))).where(*conv_filter))
    ).scalar() or 0
    uncontacted = max(0, total_shipments - contacted)

    in_progress = (
        await db.execute(
            select(func.count(func.distinct(Conversation.shipment_id))).where(
                *conv_filter,
                Conversation.status.in_(["active", "awaiting_confirmation"]),
                Conversation.opted_out.is_(False),
            )
        )
    ).scalar() or 0

    status_rows = (
        await db.execute(
            select(Shipment.resolution_status, func.count(Shipment.id))
            .where(*ship_filter)
            .group_by(Shipment.resolution_status)
        )
    ).all()
    by_status = {status: count for status, count in status_rows}

    rescued = by_status.get("rescued", 0)
    rto = by_status.get("rto", 0)
    escalated = by_status.get("escalated", 0)
    opted_out = by_status.get("opted_out", 0)
    resolved = rescued + rto + opted_out
    rescued_pct = round((rescued / resolved * 100.0), 1) if resolved > 0 else 0.0
    outcome_incl_escalated = resolved + escalated
    rescue_rate_incl_escalated_pct = (
        round((rescued / outcome_incl_escalated * 100.0), 1) if outcome_incl_escalated > 0 else 0.0
    )

    resolved_convs = (
        await db.execute(
            select(Conversation.created_at, Conversation.resolved_at).where(
                *conv_filter,
                Conversation.resolved_at.is_not(None),
            )
        )
    ).all()
    durations_secs = []
    for created_at, resolved_at in resolved_convs:
        c_utc, r_utc = _ensure_utc(created_at), _ensure_utc(resolved_at)
        if c_utc and r_utc and r_utc >= c_utc:
            durations_secs.append((r_utc - c_utc).total_seconds())
    median_resolve_secs = round(statistics.median(durations_secs), 1) if durations_secs else 0.0
    median_resolve_mins = round(median_resolve_secs / 60.0, 2)

    tenant_conv_ids = select(Conversation.id).where(Conversation.tenant_key_hash == tenant_hash)
    llm_cost_stmt = select(func.coalesce(func.sum(LlmUsageLog.cost_inr), 0.0)).where(
        LlmUsageLog.conversation_id.in_(tenant_conv_ids)
    )
    llm_tokens_stmt = select(
        func.coalesce(func.sum(LlmUsageLog.input_tokens + LlmUsageLog.output_tokens), 0)
    ).where(LlmUsageLog.conversation_id.in_(tenant_conv_ids))

    total_llm_inr = (await db.execute(llm_cost_stmt)).scalar() or 0.0
    total_tokens = (await db.execute(llm_tokens_stmt)).scalar() or 0

    whatsapp_est_inr = contacted * ESTIMATED_WHATSAPP_UTILITY_INR
    total_cost_inr = float(total_llm_inr) + whatsapp_est_inr
    cost_per_rescued_inr = round(total_cost_inr / rescued, 4) if rescued > 0 else 0.0
    llm_cost_per_rescued_inr = round(float(total_llm_inr) / rescued, 4) if rescued > 0 else 0.0

    reason_rows = (
        await db.execute(
            select(Shipment.reason_code, func.count(Shipment.id))
            .where(*ship_filter)
            .group_by(Shipment.reason_code)
        )
    ).all()

    return {
        "total_shipments": total_shipments,
        "contacted": contacted,
        "uncontacted": uncontacted,
        "in_progress": in_progress,
        "pending_conversations": in_progress,
        "resolved": resolved,
        "rescued": rescued,
        "rescued_booked": rescued,
        "rto": rto,
        "escalated": escalated,
        "opted_out": opted_out,
        "rescued_pct": rescued_pct,
        "rescue_rate_incl_escalated_pct": rescue_rate_incl_escalated_pct,
        "median_time_to_resolve_secs": median_resolve_secs,
        "median_time_to_resolve_mins": median_resolve_mins,
        "estimated_rto_savings_inr": rescued * 175,
        "llm_total_cost_inr": round(float(total_llm_inr), 4),
        "whatsapp_est_cost_inr": round(whatsapp_est_inr, 4),
        "cost_per_rescued_inr": cost_per_rescued_inr,
        "llm_cost_per_rescued_inr": llm_cost_per_rescued_inr,
        "total_llm_tokens": int(total_tokens),
        "by_reason_code": {r: c for r, c in reason_rows},
        "by_status": by_status,
    }


@router.get("/ops/eval-report")
async def get_eval_report(user: OpsUser = Depends(require_ops_auth)):
    """Loads the latest offline 300-conversation evaluation report dynamically from disk (AUD-45)."""
    candidates = [
        Path(__file__).resolve().parents[3] / "eval" / "eval_report.json",
        Path(__file__).resolve().parents[1] / "eval_report.json",
        Path("/app/eval/eval_report.json"),
    ]
    for path in candidates:
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                break
    return {"available": False}


# --- 2. Live Filterable Shipment Queue (Pure SQL Paging — AUD-19, AUD-26, AUD-38) ---

@router.get("/ops/shipments")
async def list_ops_shipments(
    status: str | None = None,
    reason_code: str | None = None,
    brand: str | None = None,
    language: str | None = None,
    contact_state: str | None = None,
    q: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    tenant_hash = _ops_tenant_hash()

    conv_ranked = (
        select(
            Conversation.id.label("conv_id"),
            Conversation.shipment_id.label("shipment_id"),
            Conversation.status.label("conv_status"),
            Conversation.mode.label("conv_mode"),
            Conversation.detected_language.label("detected_language"),
            Conversation.reminder_sent_at.label("reminder_sent_at"),
            Conversation.opted_out.label("opted_out"),
            func.row_number()
            .over(
                partition_by=Conversation.shipment_id,
                order_by=cast(Any, [desc(Conversation.updated_at), desc(Conversation.created_at)]),
            )
            .label("rn"),
        )
        .subquery()
    )
    lc = select(conv_ranked).where(conv_ranked.c.rn == 1).subquery("lc")

    effective_lang = func.coalesce(lc.c.detected_language, Shipment.preferred_language, "en")

    stmt = (
        select(
            Shipment,
            lc.c.conv_id,
            lc.c.conv_status,
            lc.c.conv_mode,
            lc.c.detected_language,
            lc.c.reminder_sent_at,
            lc.c.opted_out,
        )
        .outerjoin(lc, Shipment.id == lc.c.shipment_id)
    )

    stmt = stmt.where(Shipment.tenant_key_hash == tenant_hash)

    if status and status != "all":
        if status == "resolved":
            stmt = stmt.where(Shipment.resolution_status.in_(["rescued", "rto", "opted_out"]))
        else:
            stmt = stmt.where(Shipment.resolution_status == status)
    if reason_code and reason_code != "all":
        stmt = stmt.where(Shipment.reason_code == reason_code)
    if brand and brand != "all":
        stmt = stmt.where(Shipment.brand == brand)
    if contact_state == "contacted":
        stmt = stmt.where(lc.c.conv_id.is_not(None))
    elif contact_state == "uncontacted":
        stmt = stmt.where(lc.c.conv_id.is_(None))
    if language and language != "all":
        stmt = stmt.where(effective_lang == language)
    if q and q.strip():
        escaped = _escape_like(q.strip())
        pattern = f"%{escaped}%"
        stmt = stmt.where(
            or_(
                Shipment.awb.ilike(pattern, escape="\\"),
                Shipment.brand.ilike(pattern, escape="\\"),
                Shipment.address_city.ilike(pattern, escape="\\"),
                Shipment.ndr_id.ilike(pattern, escape="\\"),
                Shipment.customer_name.ilike(pattern, escape="\\"),
            )
        )

    count_stmt = select(func.count()).select_from(stmt.subquery())
    total_matching = (await db.execute(count_stmt)).scalar() or 0

    page_rows = (
        await db.execute(
            stmt.order_by(desc(Shipment.updated_at), desc(Shipment.id)).offset(offset).limit(limit)
        )
    ).all()

    page_conv_ids = [row.conv_id for row in page_rows if row.conv_id is not None]
    latest_msg_by_conv: dict[str, Message] = {}
    if page_conv_ids:
        msg_ranked = (
            select(
                Message.id.label("msg_id"),
                func.row_number()
                .over(partition_by=Message.conversation_id, order_by=desc(Message.created_at))
                .label("rn"),
            )
            .where(Message.conversation_id.in_(page_conv_ids))
            .subquery()
        )
        msgs = (
            await db.execute(
                select(Message)
                .join(msg_ranked, Message.id == msg_ranked.c.msg_id)
                .where(msg_ranked.c.rn == 1)
            )
        ).scalars().all()
        latest_msg_by_conv = {m.conversation_id: m for m in msgs}

    items = []
    for row in page_rows:
        s: Shipment = row[0]
        conv_id = row.conv_id
        conv_status = row.conv_status
        conv_mode = row.conv_mode or "ai"
        detected_lang = row.detected_language or s.preferred_language or "en"
        reminder_sent_at = row.reminder_sent_at
        opted_out = bool(row.opted_out) if row.opted_out is not None else False
        is_contacted = conv_id is not None
        last_msg = latest_msg_by_conv.get(conv_id) if conv_id else None

        escalation_reason = None
        if s.resolution_status == "escalated":
            if conv_status == "closed_abuse":
                escalation_reason = "Customer Frustrated"
            elif reminder_sent_at is not None:
                escalation_reason = "No Reply (1/1)"
            else:
                escalation_reason = "Ops Review"

        waiting_for_reply = bool(
            last_msg
            and last_msg.sender == "customer"
            and conv_id
            and not opted_out
            and conv_status not in {"resolved", "opted_out", "closed_abuse"}
        )

        item_name = (
            s.items_json[0].get("name")
            if isinstance(s.items_json, list) and s.items_json and isinstance(s.items_json[0], dict)
            else "Order item"
        )

        items.append(
            {
                "id": s.id,
                "awb": s.awb,
                "ndr_id": s.ndr_id,
                "brand": s.brand,
                "item_name": item_name,
                "reason_code": s.reason_code,
                "courier_remark": s.courier_remark,
                "attempt_no": s.attempt_no,
                "payment_mode": s.payment_mode,
                "cod_amount": s.cod_amount,
                "customer_name": s.customer_name,
                "customer_phone_masked": mask_phone_display(s.customer_phone),
                "city": s.address_city,
                "pincode": s.address_pincode,
                "resolution_status": s.resolution_status,
                "final_action": s.final_action,
                "language": detected_lang,
                "is_contacted": is_contacted,
                "conversation_id": conv_id,
                "conversation_status": conv_status,
                "conversation_mode": conv_mode,
                "reminder_sent": reminder_sent_at is not None,
                "opted_out": opted_out,
                "waiting_for_reply": waiting_for_reply,
                "escalation_reason": escalation_reason,
                "last_message_sender": last_msg.sender if last_msg else None,
                "last_message_at": _iso_utc(last_msg.created_at) if last_msg else None,
                "updated_at": _iso_utc(s.updated_at),
            }
        )

    return {
        "items": items,
        "count": len(items),
        "total_matching": total_matching,
        "offset": offset,
        "limit": limit,
    }


# --- 3. Shipment Detail, Audited Phone Reveal, Thread, Outbox & Timeline ---

@router.get("/ops/shipments/{awb}")
async def get_ops_shipment_detail(
    awb: str,
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    tenant_hash = _ops_tenant_hash()
    shipment = await _find_ops_shipment(db, awb, tenant_hash)
    if not shipment:
        raise HTTPException(status_code=404, detail=f"Shipment {awb} not found")

    conv = (
        await db.execute(
            select(Conversation)
            .where(Conversation.shipment_id == shipment.id)
            .order_by(desc(Conversation.updated_at))
            .limit(1)
        )
    ).scalar_one_or_none()

    messages_out = []
    if conv:
        msgs = (
            await db.execute(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.created_at.asc())
            )
        ).scalars().all()
        messages_out = [
            {
                "id": m.id,
                "sender": m.sender,
                "text": m.text,
                "redacted_text": m.redacted_text,
                "language": m.language,
                "metadata": m.metadata_json,
                "created_at": _iso_utc(m.created_at),
            }
            for m in msgs
        ]

    timeline = (
        await db.execute(
            select(TimelineEvent)
            .where(TimelineEvent.shipment_id == shipment.id)
            .order_by(TimelineEvent.created_at.asc())
        )
    ).scalars().all()

    outbox_rows = (
        await db.execute(
            select(TmsOutbox)
            .where(
                TmsOutbox.tenant_key_hash == shipment.tenant_key_hash,
                TmsOutbox.awb == shipment.awb,
            )
            .order_by(TmsOutbox.created_at.asc())
        )
    ).scalars().all()

    brand_cfg = (
        await db.execute(select(BrandConfig).where(BrandConfig.brand_name == shipment.brand))
    ).scalar_one_or_none()

    return {
        "shipment": {
            "id": shipment.id,
            "awb": shipment.awb,
            "ndr_id": shipment.ndr_id,
            "brand": shipment.brand,
            "reason_code": shipment.reason_code,
            "courier_remark": shipment.courier_remark,
            "attempt_no": shipment.attempt_no,
            "attempted_at": _iso_utc(shipment.attempted_at),
            "payment_mode": shipment.payment_mode,
            "cod_amount": shipment.cod_amount,
            "customer_name": shipment.customer_name,
            "customer_phone": mask_phone_display(shipment.customer_phone),
            "phone_masked": True,
            "address": {
                "line1": shipment.address_line1,
                "city": shipment.address_city,
                "pincode": shipment.address_pincode,
            },
            "items": shipment.items_json,
            "resolution_status": shipment.resolution_status,
            "final_action": shipment.final_action,
        },
        "brand_config": {
            "tone": brand_cfg.tone,
            "allowed_actions": brand_cfg.allowed_actions,
            "supported_languages": brand_cfg.supported_languages,
            "support_contact": brand_cfg.support_contact,
            "auto_outreach_enabled": bool(brand_cfg.auto_outreach_enabled),
        }
        if brand_cfg
        else None,
        "conversation": {
            "id": conv.id,
            "status": conv.status,
            "mode": conv.mode,
            "detected_language": conv.detected_language,
            "opted_out": conv.opted_out,
            "reminder_sent_at": _iso_utc(conv.reminder_sent_at),
            "pending_action": conv.pending_action_json,
            "resolved_at": _iso_utc(conv.resolved_at),
            "chat_token": create_chat_token(conv.id, get_settings()),
        }
        if conv
        else None,
        "messages": messages_out,
        "timeline": [
            {
                "id": t.id,
                "event_type": t.event_type,
                "actor": t.actor,
                "summary": t.summary,
                "details": t.details_json,
                "created_at": _iso_utc(t.created_at),
            }
            for t in timeline
        ],
        "tms_outbox": [
            {
                "idempotency_key": o.idempotency_key,
                "action_type": o.action_type,
                "endpoint": o.endpoint,
                "status": o.status,
                "attempts": o.attempts,
                "last_http_status": o.last_http_status,
                "created_at": _iso_utc(o.created_at),
            }
            for o in outbox_rows
        ],
    }


@router.post("/ops/shipments/{awb}/reveal-phone")
async def reveal_shipment_phone(
    awb: str,
    request: Request,
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    """Explicit POST endpoint for PII phone reveal with server-derived actor + IP audit trail (AUD-01, AUD-25)."""
    shipment = await _find_ops_shipment(db, awb, _ops_tenant_hash())
    if not shipment:
        raise HTTPException(status_code=404, detail=f"Shipment {awb} not found")

    client_ip = _client_ip(request)
    db.add(
        TimelineEvent(
            shipment_id=shipment.id,
            awb=shipment.awb,
            event_type="pii_phone_revealed",
            actor="ops_human",
            summary=f"{user.name} revealed masked customer phone number (audit logged)",
            details_json={"actor_email": user.email, "actor_name": user.name, "client_ip": client_ip},
        )
    )
    await db.commit()
    return {
        "awb": shipment.awb,
        "customer_phone": shipment.customer_phone,
        "phone_masked": False,
        "revealed_by": user.email,
    }


# --- 4. Human Takeover, Manual Ops Reply, Opt-Out Undo & Manual TMS Write-Back ---

@router.post("/ops/conversations/{conversation_id}/takeover")
async def toggle_human_takeover(
    conversation_id: str,
    body: TakeoverReq,
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    conv = await _find_ops_conversation(db, conversation_id, _ops_tenant_hash())
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    conv.mode = body.mode
    event_type = "human_takeover" if body.mode == "human" else "ai_resumed"
    summary = (
        f"{user.name} took over conversation — AI auto-replies paused"
        if body.mode == "human"
        else f"{user.name} handed conversation back to AI agent"
    )
    db.add(
        TimelineEvent(
            shipment_id=conv.shipment_id,
            awb=conv.awb,
            event_type=event_type,
            actor="ops_human",
            summary=summary,
            details_json={"actor_email": user.email, "actor_name": user.name, "mode": body.mode},
        )
    )
    await db.commit()
    return {"conversation_id": conv.id, "mode": conv.mode}


@router.post("/ops/conversations/{conversation_id}/reply")
async def ops_human_reply(
    conversation_id: str,
    body: HumanReplyReq,
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    conv = await _find_ops_conversation(db, conversation_id, _ops_tenant_hash())
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.opted_out:
        raise HTTPException(status_code=409, detail="Customer has opted out (STOP); outbound messaging is blocked")

    shipment = (await db.execute(select(Shipment).where(Shipment.id == conv.shipment_id))).scalar_one()
    if conv.mode != "human":
        conv.mode = "human"
        db.add(
            TimelineEvent(
                shipment_id=conv.shipment_id,
                awb=conv.awb,
                event_type="human_takeover",
                actor="ops_human",
                summary=f"{user.name} took over conversation via manual reply",
                details_json={"actor_email": user.email, "actor_name": user.name},
            )
        )

    extra_pii = [shipment.customer_phone, shipment.customer_name, shipment.address_line1]
    msg = Message(
        conversation_id=conv.id,
        sender="human_ops",
        text=body.text,
        redacted_text=redact_for_logs(body.text, extra_pii),
        language=conv.detected_language,
        metadata_json={"actor_email": user.email, "actor_name": user.name},
    )
    db.add(msg)
    db.add(
        TimelineEvent(
            shipment_id=conv.shipment_id,
            awb=conv.awb,
            event_type="ops_human_replied",
            actor="ops_human",
            summary=f"{user.name} sent manual reply",
            details_json={"actor_email": user.email, "actor_name": user.name},
        )
    )
    await db.commit()
    await db.refresh(msg)
    return {
        "id": msg.id,
        "sender": msg.sender,
        "text": msg.text,
        "created_at": _iso_utc(msg.created_at),
    }


@router.post("/ops/conversations/{conversation_id}/undo-opt-out")
async def undo_conversation_opt_out(
    conversation_id: str,
    body: UndoOptOutReq,
    user: OpsUser = Depends(require_ops_admin),
    db: AsyncSession = Depends(get_db),
):
    """Audited opt-out reversal for customers who opted out accidentally and explicitly re-consented (AUD-11)."""
    conv = await _find_ops_conversation(db, conversation_id, _ops_tenant_hash())
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    shipment = (await db.execute(select(Shipment).where(Shipment.id == conv.shipment_id))).scalar_one()

    conv.opted_out = False
    if conv.status == "opted_out":
        conv.status = "active"
    if shipment.resolution_status == "opted_out":
        shipment.resolution_status = "active"
        if shipment.final_action == "opt_out":
            shipment.final_action = None

    db.add(
        TimelineEvent(
            shipment_id=shipment.id,
            awb=shipment.awb,
            event_type="opt_out_reversed",
            actor="ops_human",
            summary=f"{user.name} reversed opt-out lock after explicit customer consent",
            details_json={"actor_email": user.email, "actor_name": user.name, "reason": body.reason},
        )
    )
    await db.commit()
    return {"conversation_id": conv.id, "opted_out": False, "status": conv.status}


@router.post("/ops/shipments/{awb}/manual-action")
async def ops_manual_tms_action(
    awb: str,
    body: ManualActionReq,
    request: Request,
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    shipment = await _find_ops_shipment(db, awb, _ops_tenant_hash())
    if not shipment:
        raise HTTPException(status_code=404, detail="Shipment not found")

    brand_cfg = (
        await db.execute(select(BrandConfig).where(BrandConfig.brand_name == shipment.brand))
    ).scalar_one_or_none()
    if brand_cfg and body.action not in (brand_cfg.allowed_actions or []):
        raise HTTPException(
            status_code=403,
            detail=f"Action '{body.action}' is disabled by brand policy for {shipment.brand}",
        )

    conv = (
        await db.execute(
            select(Conversation)
            .where(Conversation.shipment_id == shipment.id)
            .order_by(desc(Conversation.updated_at))
            .limit(1)
        )
    ).scalar_one_or_none()

    # Preserve opted-out compliance unless ops explicitly reversed opt-out (AUD-15)
    if (conv and conv.opted_out) or shipment.resolution_status == "opted_out":
        if body.action != "rto":
            raise HTTPException(
                status_code=409,
                detail="Shipment is opted out (STOP). Reverse opt-out with customer consent before scheduling delivery actions.",
            )

    api_key = conv.tms_api_key if (conv and conv.tms_api_key) else get_settings().tms_api_key
    if not api_key:
        raise HTTPException(status_code=400, detail="No TMS API key associated with shipment")

    tms = request.app.state.tms_client
    outcome_payload: dict[str, Any] = {}
    try:
        if body.action == "reattempt":
            if not body.date or not body.slot:
                raise HTTPException(status_code=422, detail="date (YYYY-MM-DD) and slot are required")
            dcheck = validate_reattempt_date(explicit_date=body.date, slot=body.slot)
            if not dcheck.valid or dcheck.original_was_sunday:
                raise HTTPException(status_code=422, detail=f"Invalid re-attempt date/slot: {dcheck.reason}")
            outbox = await tms.schedule_reattempt(
                db, api_key, awb, date_iso=dcheck.date_iso, slot=body.slot, note=f"Manual ops action by {user.name}"
            )
            outcome_payload = {"date": dcheck.date_iso, "slot": body.slot}

        elif body.action == "address_update":
            if not (body.line1 and body.landmark and body.pincode):
                raise HTTPException(status_code=422, detail="line1, landmark, and pincode are required")
            if db.in_transaction():
                await db.commit()
            pin = await verify_pincode_serviceability(tms, api_key, body.pincode)
            if not (pin.valid and pin.serviceable):
                raise HTTPException(status_code=422, detail=f"Pincode {body.pincode} is invalid or unserviceable")
            city = body.city or shipment.address_city
            outbox = await tms.update_address(
                db,
                api_key,
                awb,
                line1=body.line1,
                landmark=body.landmark,
                city=city,
                pincode=pin.pincode,
            )
            outcome_payload = {"line1": body.line1, "city": city, "pincode": pin.pincode}

        elif body.action == "prepaid":
            outbox = await tms.switch_to_prepaid(db, api_key, awb)

        elif body.action == "rto":
            outbox = await tms.confirm_rto(db, api_key, awb, reason=body.reason or f"Confirmed by {user.name}")
    except TMSClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    apply_tms_write_outcome(
        shipment=shipment,
        conv=conv,
        action_type=body.action,
        payload=outcome_payload,
    )

    db.add(
        TimelineEvent(
            shipment_id=shipment.id,
            awb=shipment.awb,
            event_type="ops_manual_tms_write",
            actor="ops_human",
            summary=f"{user.name} executed manual TMS {body.action.replace('_', ' ')}",
            details_json={
                "actor_email": user.email,
                "actor_name": user.name,
                "action": body.action,
                "idempotency_key": outbox.idempotency_key,
            },
        )
    )
    await db.commit()
    return {"status": "ok", "action": body.action, "idempotency_key": outbox.idempotency_key}


# --- 5. Reminder Trigger & Simulated Outbound Voice Escalation ---

@router.post("/ops/conversations/{conversation_id}/remind")
async def trigger_single_reminder(
    conversation_id: str,
    request: Request,
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    conv = await _find_ops_conversation(db, conversation_id, _ops_tenant_hash())
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    orchestrator = request.app.state.orchestrator
    replies = await orchestrator.send_one_reminder(db, conversation_id=conversation_id)
    return {"sent": bool(replies), "messages": [{"text": r} for r in replies]}


@router.post("/ops/conversations/{conversation_id}/voice-call")
async def trigger_outbound_voice_escalation(
    conversation_id: str,
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    conv = await _find_ops_conversation(db, conversation_id, _ops_tenant_hash())
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.opted_out:
        raise HTTPException(status_code=409, detail="Customer has opted out (STOP); voice simulation blocked")

    shipment = (await db.execute(select(Shipment).where(Shipment.id == conv.shipment_id))).scalar_one()
    lang = conv.detected_language if conv.detected_language in {"en", "hinglish", "hi", "ta"} else "en"
    item = shipment.items_json[0]["name"] if shipment.items_json else "order"

    scripts = {
        "en": f"Hello, this is an automated delivery call from Dellivery regarding your {shipment.brand} {item} worth rupees {shipment.cod_amount}. Our courier missed you earlier. Say reschedule for tomorrow, update address, or send payment link.",
        "hinglish": f"Namaste, yeh Dellivery ki automated call hai aapke {shipment.brand} {item} order ke liye, jiski COD amount {shipment.cod_amount} rupaye hai. Kripya batayein ki hum kal delivery re-attempt karein ya aapko online payment link bhejein.",
        "hi": f"नमस्ते, यह डिलीवरी की ऑटोमेटेड कॉल है आपके {shipment.brand} {item} ऑर्डर के बारे में, जिसकी कीमत {shipment.cod_amount} रुपये है। कृपया बताएं कि क्या हम कल दोबारा डिलीवरी करें या ऑनलाइन भुगतान लिंक भेजें।",
        "ta": f"வணக்கம், இது டெலிவரி நிறுவனத்தின் தானியங்கி அழைப்பு. உங்கள் {shipment.brand} {item} ஆர்டருக்கு ரூபாய் {shipment.cod_amount} செலுத்த வேண்டியுள்ளது. நாளை மீண்டும் டெலிவரி செய்யலாமா அல்லது ஆன்லைன் கட்டண இணைப்பு அனுப்பலாமா?",
    }
    bcp47 = {"en": "en-IN", "hinglish": "hi-IN", "hi": "hi-IN", "ta": "ta-IN"}[lang]
    script_text = scripts[lang]

    db.add(
        TimelineEvent(
            shipment_id=shipment.id,
            awb=shipment.awb,
            event_type="voice_call_simulated",
            actor="ops_human",
            summary=f"{user.name} previewed simulated outbound AI voice script in {lang} ({bcp47}; browser TTS only, no PSTN call placed)",
            details_json={
                "actor_email": user.email,
                "language": lang,
                "voice_locale": bcp47,
                "channel": "simulated_voice_preview",
                "simulated": True,
            },
        )
    )
    await db.commit()
    return {
        "conversation_id": conv.id,
        "awb": shipment.awb,
        "language": lang,
        "voice_locale": bcp47,
        "script": script_text,
        "customer_phone_masked": mask_phone_display(shipment.customer_phone),
        "simulated": True,
    }


# --- 6. Brand Configs ---

@router.get("/ops/brands")
async def list_brand_configs(
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    rows = (await db.execute(select(BrandConfig).order_by(BrandConfig.brand_name.asc()))).scalars().all()
    return {
        "items": [
            {
                "brand_name": b.brand_name,
                "tone": b.tone,
                "allowed_actions": b.allowed_actions,
                "supported_languages": b.supported_languages,
                "support_contact": b.support_contact,
                "auto_outreach_enabled": bool(b.auto_outreach_enabled),
            }
            for b in rows
        ]
    }


@router.patch("/ops/brands/{brand_name}")
async def update_brand_config(
    brand_name: str,
    body: BrandConfigUpdateReq,
    user: OpsUser = Depends(require_ops_admin),
    db: AsyncSession = Depends(get_db),
):
    cfg = (
        await db.execute(select(BrandConfig).where(BrandConfig.brand_name == brand_name))
    ).scalar_one_or_none()
    if not cfg:
        raise HTTPException(status_code=404, detail=f"Brand {brand_name} not found")
    if body.tone is not None:
        cfg.tone = body.tone
    if body.allowed_actions is not None:
        cfg.allowed_actions = list(body.allowed_actions)
    if body.supported_languages is not None:
        cfg.supported_languages = list(body.supported_languages)
    if body.support_contact is not None:
        cfg.support_contact = body.support_contact
    if body.auto_outreach_enabled is not None:
        cfg.auto_outreach_enabled = body.auto_outreach_enabled
    await db.commit()
    return {
        "brand_name": cfg.brand_name,
        "tone": cfg.tone,
        "allowed_actions": cfg.allowed_actions,
        "supported_languages": cfg.supported_languages,
        "support_contact": cfg.support_contact,
        "auto_outreach_enabled": bool(cfg.auto_outreach_enabled),
    }


# --- 7. On-Demand TMS Poll & Header-Authenticated Webhook Ingestion ---

@router.post("/ops/sync-now")
async def ops_sync_now(
    body: SyncNowReq,
    request: Request,
    user: OpsUser = Depends(require_ops_auth),
):
    settings = get_settings()
    if not settings.tms_api_key:
        raise HTTPException(status_code=400, detail="TMS_API_KEY not configured")
    res = await sync_open_ndrs(
        request.app.state.tms_client,
        request.app.state.orchestrator,
        api_key=settings.tms_api_key,
        max_pages=body.max_pages,
        auto_start_conversations=body.auto_start_conversations,
    )
    return {"status": "ok", **res}


@router.post("/webhooks/tms")
async def tms_webhook_receiver(
    payload: dict[str, Any],
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Header-only X-Webhook-Secret validation (AUD-36) with strict payload validation (AUD-04)."""
    settings = get_settings()
    expected_secret = (settings.tms_webhook_secret or "").strip()
    provided_secret = (request.headers.get("X-Webhook-Secret") or "").strip()
    if not expected_secret or not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Webhook-Secret header")

    ndr = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(ndr, dict) or not ndr.get("awb"):
        return {"status": "ignored"}

    # Validate via strict Pydantic schema so malformed/non-finite webhooks return 422 (AUD-04)
    try:
        parse_ndr_payload(ndr)
    except (TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(status_code=422, detail=f"Malformed NDR payload: {exc}") from exc

    orchestrator = request.app.state.orchestrator
    webhook_api_key = settings.tms_api_key or "webhook-default"
    try:
        shipment = await orchestrator.upsert_shipment_from_ndr(
            db, webhook_api_key, ndr
        )
        await db.commit()
    except (TypeError, ValueError, OverflowError) as exc:
        await db.rollback()
        raise HTTPException(status_code=422, detail=f"Malformed NDR payload: {exc}") from exc

    # Per-brand / global auto-outreach on webhook ingestion (respects IST quiet hours & STOP) (AUD-22)
    auto_started = False
    if shipment.resolution_status != "opted_out" and settings.tms_api_key and not in_quiet_hours_ist(settings):
        brand_cfg = (
            await db.execute(select(BrandConfig).where(BrandConfig.brand_name == shipment.brand))
        ).scalar_one_or_none()
        brand_enabled = bool(brand_cfg.auto_outreach_enabled) if brand_cfg else False
        if settings.auto_start_outreach or brand_enabled:
            try:
                _, replies = await orchestrator.start_conversation(
                    db, awb=shipment.awb, tms_api_key=settings.tms_api_key
                )
                auto_started = bool(replies)
            except Exception:
                await db.rollback()

    return {"status": "ingested", "awb": shipment.awb, "auto_started": auto_started}
