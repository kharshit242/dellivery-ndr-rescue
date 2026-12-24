from __future__ import annotations

from datetime import timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Conversation, Message, Shipment
from app.db.session import get_db

router = APIRouter(prefix="/api/chat", tags=["customer_chat"])


class SandboxNdrReq(BaseModel):
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    language: str | None = "hinglish"
    customer_name: str = "Aarav Verma"


class SendChatMessageReq(BaseModel):
    text: str


@router.post("/sandbox-ndr")
async def create_sandbox_ndr_and_start_chat(
    body: SandboxNdrReq,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """One-click demo: mints a live NDR in TMS sandbox and starts a WhatsApp chat immediately."""
    settings = get_settings()
    if not settings.tms_api_key:
        raise HTTPException(status_code=400, detail="TMS_API_KEY not configured")

    tms = request.app.state.tms_client
    orchestrator = request.app.state.orchestrator

    created = await tms.create_sandbox_ndr(
        settings.tms_api_key,
        reason_code=body.reason_code,
        language=body.language,
        customer_name=body.customer_name,
    )
    awb = created.get("awb") or (created.get("data") or {}).get("awb")
    if not awb:
        raise HTTPException(status_code=502, detail="TMS sandbox did not return an AWB")

    conv, replies = await orchestrator.start_conversation(
        db, awb=awb, tms_api_key=settings.tms_api_key
    )
    return {
        "awb": awb,
        "conversation_id": conv.id,
        "messages": [{"text": r} for r in replies],
    }


@router.post("/start/{awb}")
async def start_or_resume_chat_for_awb(
    awb: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    existing = (
        await db.execute(
            select(Conversation).where(Conversation.awb == awb).order_by(desc(Conversation.updated_at)).limit(1)
        )
    ).scalar_one_or_none()
    if existing:
        return {"awb": awb, "conversation_id": existing.id, "resumed": True}

    settings = get_settings()
    if not settings.tms_api_key:
        raise HTTPException(status_code=400, detail="TMS_API_KEY not configured")

    orchestrator = request.app.state.orchestrator
    conv, replies = await orchestrator.start_conversation(
        db, awb=awb, tms_api_key=settings.tms_api_key
    )
    return {
        "awb": awb,
        "conversation_id": conv.id,
        "resumed": False,
        "messages": [{"text": r} for r in replies],
    }


@router.get("/{conversation_id}")
async def get_chat_thread(conversation_id: str, db: AsyncSession = Depends(get_db)):
    conv = (
        await db.execute(select(Conversation).where(Conversation.id == conversation_id))
    ).scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    shipment = (await db.execute(select(Shipment).where(Shipment.id == conv.shipment_id))).scalar_one()
    msgs = (
        await db.execute(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.created_at.asc())
        )
    ).scalars().all()

    return {
        "conversation_id": conv.id,
        "awb": conv.awb,
        "brand": shipment.brand,
        "reason_code": shipment.reason_code,
        "cod_amount": shipment.cod_amount,
        "items": shipment.items_json,
        "status": conv.status,
        "mode": conv.mode,
        "detected_language": conv.detected_language,
        "opted_out": conv.opted_out,
        "messages": [
            {
                "id": m.id,
                "sender": m.sender,
                "text": m.text,
                "language": m.language,
                "created_at": (
                    (m.created_at if m.created_at.tzinfo else m.created_at.replace(tzinfo=timezone.utc))
                    .isoformat()
                    .replace("+00:00", "Z")
                    if m.created_at
                    else None
                ),
            }
            for m in msgs
        ],
    }


@router.post("/{conversation_id}/messages")
async def send_customer_chat_message(
    conversation_id: str,
    body: SendChatMessageReq,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    orchestrator = request.app.state.orchestrator
    try:
        replies = await orchestrator.handle_customer_message(
            db, conversation_id=conversation_id, text=body.text
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"messages": [{"text": r} for r in replies]}