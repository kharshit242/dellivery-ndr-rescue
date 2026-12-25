from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.session import get_db
from app.services.tms_client import TMSClientError

router = APIRouter(prefix="/api/eval", tags=["eval"])


class StartConversationReq(BaseModel):
    awb: str = Field(min_length=1, max_length=64)
    tms_api_key: str = Field(min_length=1, max_length=256)


class MessageOut(BaseModel):
    text: str


class StartConversationResp(BaseModel):
    conversation_id: str
    messages: list[MessageOut]


class CustomerMessageReq(BaseModel):
    text: str = Field(min_length=1, max_length=4000)

    @field_validator("text")
    @classmethod
    def _strip_non_empty(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Message text cannot be empty")
        return s


class CustomerMessageResp(BaseModel):
    messages: list[MessageOut]


def _ensure_eval_enabled() -> None:
    if not get_settings().enable_eval_hooks:
        raise HTTPException(status_code=404, detail="Eval hooks disabled")


def _tms_error_status(exc: TMSClientError) -> int:
    if exc.status_code is not None and 400 <= exc.status_code < 500:
        return exc.status_code
    return 502


@router.post("/conversations", response_model=StartConversationResp)
async def eval_start_conversation(
    body: StartConversationReq,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_ensure_eval_enabled),
):
    orchestrator = request.app.state.orchestrator
    try:
        conv, replies = await orchestrator.start_conversation(
            db, awb=body.awb, tms_api_key=body.tms_api_key
        )
    except TMSClientError as exc:
        raise HTTPException(status_code=_tms_error_status(exc), detail=str(exc)) from exc
    return StartConversationResp(
        conversation_id=conv.id,
        messages=[MessageOut(text=r) for r in replies],
    )


@router.post("/conversations/{conversation_id}/messages", response_model=CustomerMessageResp)
async def eval_deliver_message(
    conversation_id: str,
    body: CustomerMessageReq,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_ensure_eval_enabled),
):
    orchestrator = request.app.state.orchestrator
    try:
        replies = await orchestrator.handle_customer_message(
            db, conversation_id=conversation_id, text=body.text
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TMSClientError as exc:
        raise HTTPException(status_code=_tms_error_status(exc), detail=str(exc)) from exc
    return CustomerMessageResp(messages=[MessageOut(text=r) for r in replies])