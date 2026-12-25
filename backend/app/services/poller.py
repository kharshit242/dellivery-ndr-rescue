from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.config import Settings
from app.db.models import Conversation, Message
from app.db.session import AsyncSessionLocal
from app.services.orchestrator import NDROrchestrator
from app.services.safety import redact_for_logs
from app.services.tms_client import TMSClient, TMSClientError

logger = logging.getLogger("dellivery.poller")


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


async def sync_open_ndrs(
    tms_client: TMSClient,
    orchestrator: NDROrchestrator,
    *,
    api_key: str,
    max_pages: int = 2,
    auto_start_conversations: bool = False,
) -> dict[str, int]:
    """Polls paginated GET /v1/ndr (50/page) and upserts open NDR shipments."""
    ingested = 0
    started = 0
    if not api_key:
        return {"ingested": 0, "started": 0}

    async with AsyncSessionLocal() as db:
        async for ndr in tms_client.iter_ndrs(api_key, status="open", per_page=50, max_pages=max_pages):
            shipment = await orchestrator.upsert_shipment_from_ndr(db, api_key, ndr)
            ingested += 1
            if auto_start_conversations:
                existing_conv = (
                    await db.execute(
                        select(Conversation.id).where(Conversation.shipment_id == shipment.id).limit(1)
                    )
                ).scalar_one_or_none()
                if existing_conv is None:
                    opening_text, lang = orchestrator.build_opening_message(shipment)
                    conv = Conversation(
                        shipment_id=shipment.id,
                        awb=shipment.awb,
                        tenant_key_hash=shipment.tenant_key_hash,
                        tms_api_key=api_key,
                        status="active",
                        mode="ai",
                        detected_language=lang,
                    )
                    db.add(conv)
                    await db.flush()
                    extra_pii = [shipment.customer_phone, shipment.customer_name, shipment.address_line1]
                    db.add(
                        Message(
                            conversation_id=conv.id,
                            sender="agent",
                            text=opening_text,
                            redacted_text=redact_for_logs(opening_text, extra_pii),
                            language=lang,
                        )
                    )
                    started += 1
        await db.commit()
    return {"ingested": ingested, "started": started}


async def process_no_reply_reminders(
    orchestrator: NDROrchestrator, *, delay_minutes: int = 15
) -> dict[str, int]:
    """Sends max 1 reminder on silent conversations; escalates to ops after second silence."""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=delay_minutes)
    reminded = 0
    escalated = 0

    async with AsyncSessionLocal() as db:
        convs = (
            await db.execute(
                select(Conversation).where(
                    Conversation.status.in_(["active", "awaiting_confirmation"]),
                    Conversation.mode == "ai",
                    Conversation.opted_out.is_(False),
                )
            )
        ).scalars().all()

        for conv in convs:
            # Check if customer has replied at all since last agent message
            last_msg = (
                await db.execute(
                    select(Message)
                    .where(Message.conversation_id == conv.id)
                    .order_by(Message.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

            if not last_msg or last_msg.sender != "agent":
                continue

            last_at = _ensure_utc(last_msg.created_at)
            if last_at is None or last_at > cutoff:
                continue

            had_reminder = conv.reminder_sent_at is not None
            replies = await orchestrator.send_one_reminder(db, conversation_id=conv.id)
            if replies:
                reminded += 1
            elif had_reminder:
                escalated += 1

    return {"reminded": reminded, "escalated": escalated}


async def background_poll_loop(
    settings: Settings,
    tms_client: TMSClient,
    orchestrator: NDROrchestrator,
    stop_event: asyncio.Event,
) -> None:
    """Runs continuously on Cloud Run (--min-instances=1) without crashing on transient TMS 500s."""
    logger.info(
        "Background NDR poller started (interval=%ds, reminder_delay=%dm)",
        settings.tms_poll_interval_seconds,
        settings.reminder_delay_minutes,
    )
    while not stop_event.is_set():
        try:
            if settings.tms_api_key:
                res = await sync_open_ndrs(
                    tms_client,
                    orchestrator,
                    api_key=settings.tms_api_key,
                    max_pages=1,  # 50 NDRs/poll keeps TMS RPM headroom wide open
                    auto_start_conversations=False,
                )
                logger.info("NDR poll cycle synced %d records", res["ingested"])
            rem = await process_no_reply_reminders(
                orchestrator, delay_minutes=settings.reminder_delay_minutes
            )
            if rem["reminded"] or rem["escalated"]:
                logger.info("Reminder sweep: %s", rem)
        except TMSClientError as exc:
            logger.warning("Transient TMS error during poll cycle: %s", exc)
        except Exception as exc:
            logger.exception("Unexpected error in background poller: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.tms_poll_interval_seconds)
        except asyncio.TimeoutError:
            continue