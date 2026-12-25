from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import desc, select

from app.config import Settings
from app.db.models import Conversation, Message, Shipment, TimelineEvent, TmsOutbox
from app.db.session import AsyncSessionLocal
from app.services.orchestrator import NDROrchestrator
from app.services.safety import redact_for_logs
from app.services.tms_client import TMSClient, TMSClientError, hash_api_key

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
                if existing_conv is None and shipment.resolution_status != "opted_out":
                    brand_cfg = await orchestrator._get_brand_config(db, shipment.brand)
                    opening_text, lang = orchestrator.build_opening_message(shipment, brand_cfg)
                    extra_pii = [
                        shipment.customer_phone,
                        shipment.customer_name,
                        shipment.address_line1,
                    ]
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


async def retry_failed_outbox_writes(
    tms_client: TMSClient,
    *,
    default_api_key: str = "",
    max_attempts: int = 8,
    limit: int = 10,
    session_factory=AsyncSessionLocal,
) -> dict[str, int]:
    """
    Sweeps failed `tms_outbox` rows and retries them with their exact persisted Idempotency-Key.
    Ensures transient TMS outages (including during STOP opt-out) self-heal automatically.
    """
    retried = 0
    succeeded = 0
    failed = 0
    default_hash = hash_api_key(default_api_key) if default_api_key else None

    async with session_factory() as db:
        rows = (
            await db.execute(
                select(TmsOutbox)
                .where(
                    TmsOutbox.status == "failed",
                    TmsOutbox.attempts < max_attempts,
                )
                .order_by(TmsOutbox.updated_at.asc())
                .limit(limit)
            )
        ).scalars().all()

        for rec in rows:
            api_key = (
                await db.execute(
                    select(Conversation.tms_api_key)
                    .where(
                        Conversation.tenant_key_hash == rec.tenant_key_hash,
                        Conversation.awb == rec.awb,
                        Conversation.tms_api_key != "",
                    )
                    .order_by(desc(Conversation.updated_at))
                    .limit(1)
                )
            ).scalar_one_or_none()

            if not api_key and default_hash and rec.tenant_key_hash == default_hash:
                api_key = default_api_key

            if not api_key:
                continue

            retried += 1
            try:
                updated = await tms_client.retry_outbox_record(db, record=rec, api_key=api_key)
                succeeded += 1
                shipment = (
                    await db.execute(
                        select(Shipment).where(
                            Shipment.tenant_key_hash == rec.tenant_key_hash,
                            Shipment.awb == rec.awb,
                        )
                    )
                ).scalar_one_or_none()
                if shipment is not None:
                    db.add(
                        TimelineEvent(
                            shipment_id=shipment.id,
                            awb=shipment.awb,
                            event_type="tms_write_retry_succeeded",
                            actor="system",
                            summary=f"Auto-retried TMS {rec.action_type} succeeded on attempt {updated.attempts}",
                            details_json={
                                "action": rec.action_type,
                                "idempotency_key": rec.idempotency_key,
                                "attempts": updated.attempts,
                                "http_status": updated.last_http_status,
                            },
                        )
                    )
                    await db.commit()
            except TMSClientError as exc:
                failed += 1
                logger.warning(
                    "Outbox auto-retry failed (awb=%s action=%s key=%s): %s",
                    rec.awb,
                    rec.action_type,
                    rec.idempotency_key,
                    exc,
                )

    return {"retried": retried, "succeeded": succeeded, "failed": failed}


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
            outbox_res = await retry_failed_outbox_writes(
                tms_client, default_api_key=settings.tms_api_key or ""
            )
            if outbox_res["retried"]:
                logger.info("Outbox retry sweep: %s", outbox_res)
        except TMSClientError as exc:
            logger.warning("Transient TMS error during poll cycle: %s", exc)
        except Exception as exc:
            logger.exception("Unexpected error in background poller: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.tms_poll_interval_seconds)
        except asyncio.TimeoutError:
            continue