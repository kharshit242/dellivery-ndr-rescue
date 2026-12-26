from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.ops_common import (
    HumanReplyReq,
    ManualActionReq,
    TakeoverReq,
    UndoOptOutReq,
    _find_ops_conversation,
    _find_ops_shipment,
    _iso_utc,
    _ops_tenant_hash,
)
from app.config import get_settings
from app.db.models import BrandConfig, Conversation, Message, Shipment, TimelineEvent, TmsOutbox
from app.db.session import get_db
from app.services.outbox_effects import apply_tms_write_outcome
from app.services.safety import mask_phone_display, redact_for_logs
from app.services.security import OpsUser, require_ops_admin, require_ops_auth
from app.services.state_machine import (
    transition_conversation_status,
    transition_shipment_status,
)
from app.services.tms_client import TMSClientError
from app.services.validators import validate_reattempt_date, verify_pincode_serviceability

router = APIRouter()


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
    if conv.status == "closed_abuse":
        raise HTTPException(status_code=409, detail="Conversation closed due to abuse; outbound messaging is blocked")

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
        transition_conversation_status(conv, "active", allow_opted_out_reopen=True)
    if shipment.resolution_status == "opted_out":
        transition_shipment_status(shipment, "active", allow_opted_out_reopen=True)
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
            .where(
                Conversation.shipment_id == shipment.id,
                Conversation.status != "superseded",
            )
            .order_by(desc(Conversation.updated_at))
            .limit(1)
        )
    ).scalar_one_or_none()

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
    outbox: TmsOutbox
    try:
        if body.action == "reattempt":
            if not body.date or not body.slot:
                raise HTTPException(status_code=422, detail="date (YYYY-MM-DD) and slot are required")
            dcheck = validate_reattempt_date(explicit_date=body.date, slot=body.slot)
            if not dcheck.valid or dcheck.original_was_sunday or not dcheck.date_iso:
                raise HTTPException(status_code=422, detail=f"Invalid re-attempt date/slot: {dcheck.reason}")
            outbox = await tms.schedule_reattempt(
                db, api_key, shipment.awb, date_iso=dcheck.date_iso, slot=body.slot, note=f"Manual ops action by {user.name}"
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
                shipment.awb,
                line1=body.line1,
                landmark=body.landmark,
                city=city,
                pincode=pin.pincode,
            )
            outcome_payload = {"line1": body.line1, "city": city, "pincode": pin.pincode}
        elif body.action == "prepaid":
            outbox = await tms.switch_to_prepaid(db, api_key, shipment.awb)
        else:
            outbox = await tms.confirm_rto(db, api_key, shipment.awb, reason=body.reason or f"Confirmed by {user.name}")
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
    if conv.status == "closed_abuse":
        raise HTTPException(status_code=409, detail="Conversation closed due to abuse; voice simulation blocked")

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
