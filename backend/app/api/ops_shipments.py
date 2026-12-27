from __future__ import annotations

from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.ops_common import (
    _client_ip,
    _escape_like,
    _find_ops_shipment,
    _iso_utc,
    _ops_tenant_hash,
)
from app.config import get_settings
from app.db.models import (
    BrandConfig,
    Conversation,
    Message,
    Shipment,
    TimelineEvent,
    TmsOutbox,
)
from app.db.session import get_db
from app.services.safety import mask_phone_display
from app.services.security import OpsUser, create_chat_token, require_ops_auth

router = APIRouter()


@router.get("/ops/shipments")
async def list_ops_shipments(
    status: str | None = None,
    reason_code: str | None = None,
    brand: str | None = None,
    language: str | None = None,
    contact_state: str | None = None,
    q: str | None = None,
    include_eval: bool = False,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    tenant_hash = _ops_tenant_hash()
    if include_eval:
        if user.role != "ops_admin" or not get_settings().enable_eval_hooks:
            raise HTTPException(
                status_code=403,
                detail="Eval tenants filter requires ops_admin role and ENABLE_EVAL_HOOKS=true",
            )

    conv_ranked_base = select(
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
    if not include_eval:
        conv_ranked_base = conv_ranked_base.where(Conversation.tenant_key_hash == tenant_hash)
    conv_ranked = conv_ranked_base.subquery()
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
    if not include_eval:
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


@router.get("/ops/shipments/{awb}")
async def get_ops_shipment_detail(
    awb: str,
    include_eval: bool = False,
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    tenant_hash = _ops_tenant_hash()
    shipment = await _find_ops_shipment(db, awb, tenant_hash)
    if not shipment and include_eval:
        if user.role != "ops_admin" or not get_settings().enable_eval_hooks:
            raise HTTPException(
                status_code=403,
                detail="Eval tenants filter requires ops_admin role and ENABLE_EVAL_HOOKS=true",
            )
        shipment = (
            await db.execute(
                select(Shipment)
                .where(or_(Shipment.id == awb, Shipment.awb == awb))
                .order_by(desc(Shipment.updated_at))
                .limit(1)
            )
        ).scalar_one_or_none()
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
