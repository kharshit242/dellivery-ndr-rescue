from __future__ import annotations

import hmac
import statistics
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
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
from app.services.poller import sync_open_ndrs
from app.services.safety import mask_phone_display, redact_for_logs
from app.services.tms_client import TMSClientError
from app.services.validators import validate_reattempt_date, verify_pincode_serviceability

router = APIRouter(prefix="/api", tags=["ops"])

ESTIMATED_WHATSAPP_UTILITY_INR = 0.12


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _iso_utc(dt: datetime | None) -> str | None:
    u = _ensure_utc(dt)
    return u.isoformat().replace("+00:00", "Z") if u else None


# --- Request Schemas ---

class TakeoverReq(BaseModel):
    mode: Literal["ai", "human"]
    agent_name: str = "Fatima (NDR Desk)"


class HumanReplyReq(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    agent_name: str = "Fatima (NDR Desk)"


class ManualActionReq(BaseModel):
    action: Literal["reattempt", "address_update", "prepaid", "rto"]
    date: str | None = None
    slot: Literal["morning", "afternoon", "evening"] | None = None
    line1: str | None = None
    landmark: str | None = None
    city: str | None = None
    pincode: str | None = None
    reason: str | None = None
    agent_name: str = "Fatima (NDR Desk)"


class BrandConfigUpdateReq(BaseModel):
    tone: str | None = None
    allowed_actions: list[str] | None = None
    supported_languages: list[str] | None = None
    support_contact: str | None = None


class SyncNowReq(BaseModel):
    max_pages: int = Field(default=1, ge=1, le=5)
    auto_start_conversations: bool = False


# --- 1. Live KPIs & Unit Economics ---

@router.get("/ops/metrics")
async def get_ops_metrics(db: AsyncSession = Depends(get_db)):
    total_shipments = (await db.execute(select(func.count(Shipment.id)))).scalar() or 0
    contacted = (
        await db.execute(select(func.count(func.distinct(Conversation.shipment_id))))
    ).scalar() or 0
    uncontacted = max(0, total_shipments - contacted)
    in_progress = (
        await db.execute(
            select(func.count(func.distinct(Conversation.shipment_id))).where(
                Conversation.status.in_(["active", "awaiting_confirmation"]),
                Conversation.opted_out.is_(False),
            )
        )
    ).scalar() or 0

    status_rows = (
        await db.execute(
            select(Shipment.resolution_status, func.count(Shipment.id)).group_by(
                Shipment.resolution_status
            )
        )
    ).all()
    by_status = {status: count for status, count in status_rows}

    rescued = by_status.get("rescued", 0)
    rto = by_status.get("rto", 0)
    escalated = by_status.get("escalated", 0)
    opted_out = by_status.get("opted_out", 0)
    resolved = rescued + rto + opted_out
    rescued_pct = round((rescued / resolved * 100.0), 1) if resolved > 0 else 0.0

    resolved_convs = (
        await db.execute(
            select(Conversation.created_at, Conversation.resolved_at).where(
                Conversation.resolved_at.is_not(None)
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

    total_llm_inr = (
        await db.execute(select(func.coalesce(func.sum(LlmUsageLog.cost_inr), 0.0)))
    ).scalar() or 0.0
    total_tokens = (
        await db.execute(
            select(func.coalesce(func.sum(LlmUsageLog.input_tokens + LlmUsageLog.output_tokens), 0))
        )
    ).scalar() or 0

    whatsapp_est_inr = contacted * ESTIMATED_WHATSAPP_UTILITY_INR
    total_cost_inr = float(total_llm_inr) + whatsapp_est_inr
    cost_per_rescued_inr = round(total_cost_inr / rescued, 4) if rescued > 0 else 0.0
    llm_cost_per_rescued_inr = round(float(total_llm_inr) / rescued, 4) if rescued > 0 else 0.0

    reason_rows = (
        await db.execute(
            select(Shipment.reason_code, func.count(Shipment.id)).group_by(Shipment.reason_code)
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
        "rto": rto,
        "escalated": escalated,
        "opted_out": opted_out,
        "rescued_pct": rescued_pct,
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


# --- 2. Live Filterable Shipment Queue ---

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
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Shipment).order_by(desc(Shipment.updated_at))

    if status and status != "all":
        if status == "resolved":
            stmt = stmt.where(Shipment.resolution_status.in_(["rescued", "rto", "opted_out"]))
        else:
            stmt = stmt.where(Shipment.resolution_status == status)
    if reason_code and reason_code != "all":
        stmt = stmt.where(Shipment.reason_code == reason_code)
    if brand and brand != "all":
        stmt = stmt.where(Shipment.brand == brand)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Shipment.awb.ilike(pattern),
                Shipment.brand.ilike(pattern),
                Shipment.address_city.ilike(pattern),
                Shipment.ndr_id.ilike(pattern),
                Shipment.customer_name.ilike(pattern),
            )
        )

    all_shipments = (await db.execute(stmt)).scalars().all()
    shipment_ids = [s.id for s in all_shipments]

    latest_conv_by_shipment: dict[str, Conversation] = {}
    if shipment_ids:
        conv_ranked = (
            select(
                Conversation.id.label("conv_id"),
                func.row_number()
                .over(
                    partition_by=Conversation.shipment_id,
                    order_by=(desc(Conversation.updated_at), desc(Conversation.created_at)),
                )
                .label("rn"),
            )
            .where(Conversation.shipment_id.in_(shipment_ids))
            .subquery()
        )
        convs = (
            await db.execute(
                select(Conversation)
                .join(conv_ranked, Conversation.id == conv_ranked.c.conv_id)
                .where(conv_ranked.c.rn == 1)
            )
        ).scalars().all()
        latest_conv_by_shipment = {c.shipment_id: c for c in convs}

    conv_ids = [c.id for c in latest_conv_by_shipment.values()]
    latest_msg_by_conv: dict[str, Message] = {}
    if conv_ids:
        msg_ranked = (
            select(
                Message.id.label("msg_id"),
                func.row_number()
                .over(
                    partition_by=Message.conversation_id,
                    order_by=desc(Message.created_at),
                )
                .label("rn"),
            )
            .where(Message.conversation_id.in_(conv_ids))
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

    filtered = []
    for s in all_shipments:
        conv = latest_conv_by_shipment.get(s.id)

        is_contacted = conv is not None
        if contact_state == "contacted" and not is_contacted:
            continue
        if contact_state == "uncontacted" and is_contacted:
            continue

        detected_lang = conv.detected_language if conv else (s.preferred_language or "en")
        if language and language != "all" and detected_lang != language:
            continue

        last_msg = latest_msg_by_conv.get(conv.id) if conv else None

        escalation_reason = None
        if s.resolution_status == "escalated":
            if conv and conv.status == "closed_abuse":
                escalation_reason = "Customer Frustrated"
            elif conv and conv.reminder_sent_at is not None:
                escalation_reason = "No Reply (1/1)"
            else:
                escalation_reason = "Ops Review"

        waiting_for_reply = bool(
            last_msg
            and last_msg.sender == "customer"
            and conv
            and not conv.opted_out
            and conv.status not in {"resolved", "opted_out", "closed_abuse"}
        )

        item_name = (
            s.items_json[0].get("name")
            if isinstance(s.items_json, list) and s.items_json and isinstance(s.items_json[0], dict)
            else "Order item"
        )

        filtered.append(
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
                "conversation_id": conv.id if conv else None,
                "conversation_status": conv.status if conv else None,
                "conversation_mode": conv.mode if conv else "ai",
                "reminder_sent": bool(conv and conv.reminder_sent_at is not None),
                "opted_out": conv.opted_out if conv else False,
                "waiting_for_reply": waiting_for_reply,
                "escalation_reason": escalation_reason,
                "last_message_sender": last_msg.sender if last_msg else None,
                "last_message_at": _iso_utc(last_msg.created_at) if last_msg else None,
                "updated_at": _iso_utc(s.updated_at),
            }
        )

    total_matching = len(filtered)
    page_items = filtered[offset : offset + limit]
    return {
        "items": page_items,
        "count": len(page_items),
        "total_matching": total_matching,
    }


# --- 3. Shipment Detail, Conversation Thread, Outbox & Chronological Timeline ---

@router.get("/ops/shipments/{awb}")
async def get_ops_shipment_detail(
    awb: str,
    reveal_phone: bool = False,
    db: AsyncSession = Depends(get_db),
):
    shipment = (
        await db.execute(
            select(Shipment).where(Shipment.awb == awb).order_by(desc(Shipment.updated_at)).limit(1)
        )
    ).scalar_one_or_none()
    if not shipment:
        raise HTTPException(status_code=404, detail=f"Shipment {awb} not found")

    if reveal_phone:
        db.add(
            TimelineEvent(
                shipment_id=shipment.id,
                awb=shipment.awb,
                event_type="pii_phone_revealed",
                actor="ops_human",
                summary="Ops agent revealed masked customer phone number (audit logged)",
                details_json={},
            )
        )
        await db.commit()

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
            .where(TmsOutbox.awb == shipment.awb)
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
            "customer_phone": shipment.customer_phone if reveal_phone else mask_phone_display(shipment.customer_phone),
            "phone_masked": not reveal_phone,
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


# --- 4. Human Takeover, Manual Ops Reply & Manual TMS Write-Back ---

@router.post("/ops/conversations/{conversation_id}/takeover")
async def toggle_human_takeover(
    conversation_id: str,
    body: TakeoverReq,
    db: AsyncSession = Depends(get_db),
):
    conv = (
        await db.execute(select(Conversation).where(Conversation.id == conversation_id))
    ).scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    conv.mode = body.mode
    event_type = "human_takeover" if body.mode == "human" else "ai_resumed"
    summary = (
        f"{body.agent_name} took over conversation — AI auto-replies paused"
        if body.mode == "human"
        else f"{body.agent_name} handed conversation back to AI agent"
    )
    db.add(
        TimelineEvent(
            shipment_id=conv.shipment_id,
            awb=conv.awb,
            event_type=event_type,
            actor="ops_human",
            summary=summary,
            details_json={"agent_name": body.agent_name, "mode": body.mode},
        )
    )
    await db.commit()
    return {"conversation_id": conv.id, "mode": conv.mode}


@router.post("/ops/conversations/{conversation_id}/reply")
async def ops_human_reply(
    conversation_id: str,
    body: HumanReplyReq,
    db: AsyncSession = Depends(get_db),
):
    conv = (
        await db.execute(select(Conversation).where(Conversation.id == conversation_id))
    ).scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.opted_out:
        raise HTTPException(status_code=409, detail="Customer has opted out (STOP); messaging is blocked")

    shipment = (await db.execute(select(Shipment).where(Shipment.id == conv.shipment_id))).scalar_one()
    was_ai = conv.mode != "human"
    conv.mode = "human"
    if was_ai:
        db.add(
            TimelineEvent(
                shipment_id=shipment.id,
                awb=shipment.awb,
                event_type="human_takeover",
                actor="ops_human",
                summary=f"{body.agent_name} took over conversation — AI auto-replies paused",
                details_json={"agent_name": body.agent_name, "mode": "human"},
            )
        )
    msg = Message(
        conversation_id=conv.id,
        sender="human_ops",
        text=body.text,
        redacted_text=redact_for_logs(body.text, [shipment.customer_phone, shipment.address_line1]),
        language=conv.detected_language,
        metadata_json={"agent_name": body.agent_name},
    )
    db.add(msg)
    db.add(
        TimelineEvent(
            shipment_id=shipment.id,
            awb=shipment.awb,
            event_type="human_reply_sent",
            actor="ops_human",
            summary=f"{body.agent_name} sent manual reply",
            details_json={"agent_name": body.agent_name},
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


@router.post("/ops/shipments/{awb}/manual-action")
async def ops_manual_tms_action(
    awb: str,
    body: ManualActionReq,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    shipment = (
        await db.execute(select(Shipment).where(Shipment.awb == awb).order_by(desc(Shipment.updated_at)).limit(1))
    ).scalar_one_or_none()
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
            select(Conversation).where(Conversation.shipment_id == shipment.id).order_by(desc(Conversation.updated_at)).limit(1)
        )
    ).scalar_one_or_none()
    api_key = conv.tms_api_key if conv else get_settings().tms_api_key
    if not api_key:
        raise HTTPException(status_code=400, detail="No TMS API key associated with shipment")

    tms = request.app.state.tms_client
    try:
        if body.action == "reattempt":
            if not body.date or not body.slot:
                raise HTTPException(status_code=422, detail="date (YYYY-MM-DD) and slot are required")
            dcheck = validate_reattempt_date(explicit_date=body.date)
            if not dcheck.valid or dcheck.original_was_sunday:
                raise HTTPException(status_code=422, detail=f"Invalid re-attempt date: {dcheck.reason}")
            outbox = await tms.schedule_reattempt(
                db, api_key, awb, date_iso=dcheck.date_iso, slot=body.slot, note=f"Manual ops action by {body.agent_name}"
            )
            shipment.resolution_status = "rescued"
            shipment.final_action = "reattempt"

        elif body.action == "address_update":
            if not (body.line1 and body.landmark and body.pincode):
                raise HTTPException(status_code=422, detail="line1, landmark, and pincode are required")
            pin = await verify_pincode_serviceability(tms, api_key, body.pincode)
            if not (pin.valid and pin.serviceable):
                raise HTTPException(status_code=422, detail=f"Pincode {body.pincode} is invalid or unserviceable")
            outbox = await tms.update_address(
                db, api_key, awb, line1=body.line1, landmark=body.landmark, city=body.city or shipment.address_city, pincode=pin.pincode
            )
            shipment.address_line1 = body.line1
            shipment.address_pincode = pin.pincode
            shipment.resolution_status = "rescued"
            shipment.final_action = "address_update"

        elif body.action == "prepaid":
            outbox = await tms.switch_to_prepaid(db, api_key, awb)
            shipment.payment_mode = "PREPAID"
            shipment.resolution_status = "rescued"
            shipment.final_action = "prepaid"

        elif body.action == "rto":
            outbox = await tms.confirm_rto(db, api_key, awb, reason=body.reason or f"Confirmed by {body.agent_name}")
            shipment.resolution_status = "rto"
            shipment.final_action = "rto"
    except TMSClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if conv:
        conv.status = "resolved"
        conv.pending_action_json = None
        conv.resolved_at = datetime.now(timezone.utc)

    db.add(
        TimelineEvent(
            shipment_id=shipment.id,
            awb=shipment.awb,
            event_type="ops_manual_tms_write",
            actor="ops_human",
            summary=f"{body.agent_name} executed manual TMS {body.action.replace('_', ' ')}",
            details_json={"action": body.action, "idempotency_key": outbox.idempotency_key},
        )
    )
    await db.commit()
    return {"status": "ok", "action": body.action, "idempotency_key": outbox.idempotency_key}


# --- 5. Reminder Trigger & Outbound Voice Escalation ---

@router.post("/ops/conversations/{conversation_id}/remind")
async def trigger_single_reminder(
    conversation_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    orchestrator = request.app.state.orchestrator
    replies = await orchestrator.send_one_reminder(db, conversation_id=conversation_id)
    return {"sent": bool(replies), "messages": [{"text": r} for r in replies]}


@router.post("/ops/conversations/{conversation_id}/voice-call")
async def trigger_outbound_voice_escalation(
    conversation_id: str,
    db: AsyncSession = Depends(get_db),
):
    conv = (
        await db.execute(select(Conversation).where(Conversation.id == conversation_id))
    ).scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.opted_out:
        raise HTTPException(status_code=409, detail="Customer has opted out (STOP); voice call blocked")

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
            event_type="voice_call_initiated",
            actor="ai_agent",
            summary=f"Initiated outbound AI voice call fallback in {lang} ({bcp47}) for unresponsive customer",
            details_json={"language": lang, "voice_locale": bcp47, "channel": "outbound_voice_fallback"},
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
    }


# --- 6. Brand Configs ---

@router.get("/ops/brands")
async def list_brand_configs(db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(BrandConfig).order_by(BrandConfig.brand_name.asc()))).scalars().all()
    return {
        "items": [
            {
                "brand_name": b.brand_name,
                "tone": b.tone,
                "allowed_actions": b.allowed_actions,
                "supported_languages": b.supported_languages,
                "support_contact": b.support_contact,
            }
            for b in rows
        ]
    }


@router.patch("/ops/brands/{brand_name}")
async def update_brand_config(
    brand_name: str,
    body: BrandConfigUpdateReq,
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
        cfg.allowed_actions = body.allowed_actions
    if body.supported_languages is not None:
        cfg.supported_languages = body.supported_languages
    if body.support_contact is not None:
        cfg.support_contact = body.support_contact
    await db.commit()
    return {
        "brand_name": cfg.brand_name,
        "tone": cfg.tone,
        "allowed_actions": cfg.allowed_actions,
        "supported_languages": cfg.supported_languages,
        "support_contact": cfg.support_contact,
    }


# --- 7. On-Demand TMS Poll & Webhook Ingestion ---

@router.post("/ops/sync-now")
async def ops_sync_now(body: SyncNowReq, request: Request):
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
    settings = get_settings()
    expected_secret = (settings.tms_webhook_secret or "").strip()
    provided_secret = (
        request.headers.get("X-Webhook-Secret")
        or request.query_params.get("token")
        or ""
    ).strip()
    if not expected_secret or not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
        raise HTTPException(status_code=401, detail="Invalid or missing webhook secret")

    ndr = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(ndr, dict) or not ndr.get("awb"):
        return {"status": "ignored"}
    orchestrator = request.app.state.orchestrator
    shipment = await orchestrator.upsert_shipment_from_ndr(
        db, settings.tms_api_key or "webhook-default", ndr
    )
    await db.commit()
    return {"status": "ingested", "awb": shipment.awb}