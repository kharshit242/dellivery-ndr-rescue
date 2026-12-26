from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Conversation, Message, Shipment
from app.db.session import get_db
from app.services.security import (
    OpsUser,
    create_chat_token,
    require_chat_or_ops_access,
    require_ops_auth,
    verify_ops_token,
)
from app.services.tms_client import TMSClientError, hash_api_key

router = APIRouter(prefix="/api/chat", tags=["customer_chat"])


class SandboxNdrReq(BaseModel):
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    language: str | None = "hinglish"
    customer_name: str = Field(default="Aarav Verma", min_length=1, max_length=120)


class SendChatMessageReq(BaseModel):
    text: str = Field(min_length=1, max_length=4000)

    @field_validator("text")
    @classmethod
    def _strip_non_empty(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Message text cannot be empty")
        return s


def _map_tms_error(exc: TMSClientError) -> HTTPException:
    if exc.status_code in (400, 401, 403, 404, 422):
        return HTTPException(status_code=exc.status_code, detail=str(exc))
    return HTTPException(
        status_code=503,
        detail="Delivery system is temporarily unavailable. Your request could not be saved — please try again in a moment.",
    )


@router.post("/sandbox-ndr")
async def create_sandbox_ndr_and_start_chat(
    body: SandboxNdrReq,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Demo simulator: mints a fresh synthetic NDR in TMS sandbox and issues a scoped chat token."""
    settings = get_settings()
    if not settings.enable_sandbox_simulator:
        auth = (request.headers.get("Authorization") or "").strip()
        bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not verify_ops_token(bearer, settings):
            raise HTTPException(
                status_code=403,
                detail="Sandbox simulator is disabled. Set ENABLE_SANDBOX_SIMULATOR=true or authenticate as Ops.",
            )
    if not settings.tms_api_key:
        raise HTTPException(status_code=400, detail="TMS_API_KEY not configured")

    tms = request.app.state.tms_client
    orchestrator = request.app.state.orchestrator

    try:
        created = await tms.create_sandbox_ndr(
            settings.tms_api_key,
            reason_code=body.reason_code,
            language=body.language or "hinglish",
            customer_name=body.customer_name,
        )
        awb = created.get("awb") or (created.get("data") or {}).get("awb")
        if not awb:
            raise HTTPException(status_code=502, detail="TMS sandbox did not return an AWB")

        conv, replies = await orchestrator.start_conversation(
            db, awb=awb, tms_api_key=settings.tms_api_key
        )
    except TMSClientError as exc:
        raise _map_tms_error(exc) from exc

    return {
        "awb": awb,
        "conversation_id": conv.id,
        "chat_token": create_chat_token(conv.id, settings),
        "messages": [{"text": r} for r in replies],
    }


@router.post("/start/{awb}")
async def start_or_resume_chat_for_awb(
    awb: str,
    request: Request,
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    """Ops-authenticated outreach start/resume for an existing AWB."""
    settings = get_settings()
    if not settings.tms_api_key:
        raise HTTPException(status_code=400, detail="TMS_API_KEY not configured")

    tenant_hash = hash_api_key(settings.tms_api_key)
    ship = (
        await db.execute(
            select(Shipment)
            .where(
                Shipment.tenant_key_hash == tenant_hash,
                or_(Shipment.id == awb, Shipment.awb == awb),
            )
            .order_by(desc(Shipment.updated_at))
            .limit(1)
        )
    ).scalar_one_or_none()
    resolved_awb = ship.awb if ship else awb

    existing = (
        await db.execute(
            select(Conversation)
            .where(
                Conversation.tenant_key_hash == tenant_hash,
                Conversation.awb == resolved_awb,
                Conversation.status.in_(["active", "awaiting_confirmation"]),
            )
            .order_by(desc(Conversation.updated_at))
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing:
        return {
            "awb": resolved_awb,
            "conversation_id": existing.id,
            "chat_token": create_chat_token(existing.id, settings),
            "resumed": True,
        }

    orchestrator = request.app.state.orchestrator
    try:
        conv, replies = await orchestrator.start_conversation(
            db, awb=resolved_awb, tms_api_key=settings.tms_api_key
        )
    except TMSClientError as exc:
        raise _map_tms_error(exc) from exc

    return {
        "awb": resolved_awb,
        "conversation_id": conv.id,
        "chat_token": create_chat_token(conv.id, settings),
        "resumed": False,
        "messages": [{"text": r} for r in replies],
    }


@router.get("/{conversation_id}")
async def get_chat_thread(
    conversation_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    require_chat_or_ops_access(request, conversation_id)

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
                "created_at": m.created_at.isoformat() if m.created_at else None,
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
    require_chat_or_ops_access(request, conversation_id)

    orchestrator = request.app.state.orchestrator
    try:
        replies = await orchestrator.handle_customer_message(
            db, conversation_id=conversation_id, text=body.text
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TMSClientError as exc:
        raise _map_tms_error(exc) from exc
    return {"messages": [{"text": r} for r in replies]}
