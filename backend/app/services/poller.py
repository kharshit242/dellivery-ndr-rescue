from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import and_, desc, func, or_, select, text
from sqlalchemy.exc import DataError, IntegrityError

from app.config import Settings
from app.db.models import BrandConfig, Conversation, Message, PollerState, Shipment, TimelineEvent, TmsOutbox
from app.db.session import AsyncSessionLocal
from app.services.ndr_ingestion import get_brand_config
from app.services.orchestrator import NDROrchestrator
from app.services.orchestrator_templates import (
    committed_action_reply,
    followup_reattempt_prompt,
    offer_reattempt_after_update_prompt,
)
from app.services.outbox_effects import apply_tms_write_outcome
from app.services.safety import redact_for_logs
from app.services.state_machine import transition_conversation_status
from app.services.tms_client import DELIVERY_ACTION_TYPES, TMSClient, TMSClientError, hash_api_key
from app.services.validators import valid_reattempt_dates

logger = logging.getLogger("dellivery.poller")
IST = ZoneInfo("Asia/Kolkata")


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _in_quiet_hours_ist(settings: Settings) -> bool:
    hour = datetime.now(IST).hour
    start_h = settings.outreach_quiet_start_hour_ist
    end_h = settings.outreach_quiet_end_hour_ist
    if start_h > end_h:
        return hour >= start_h or hour < end_h
    return start_h <= hour < end_h


def in_quiet_hours_ist(settings: Settings) -> bool:
    return _in_quiet_hours_ist(settings)


def _cursor_key(api_key: str) -> str:
    return f"ndr_poll:{hash_api_key(api_key)}"


async def _load_cursor_page(api_key: str, session_factory=AsyncSessionLocal) -> int:
    key = _cursor_key(api_key)
    async with session_factory() as db:
        row = (await db.execute(select(PollerState).where(PollerState.key == key))).scalar_one_or_none()
        return max(1, int(row.cursor_page)) if row else 1


async def _save_cursor_page(api_key: str, next_page: int, session_factory=AsyncSessionLocal) -> None:
    key = _cursor_key(api_key)
    safe_page = max(1, int(next_page))
    async with session_factory() as db:
        row = (await db.execute(select(PollerState).where(PollerState.key == key))).scalar_one_or_none()
        if row is None:
            db.add(PollerState(key=key, cursor_page=safe_page))
        else:
            row.cursor_page = safe_page
            row.updated_at = datetime.now(UTC)
        await db.commit()


async def sync_open_ndrs(
    tms_client: TMSClient,
    orchestrator: NDROrchestrator,
    *,
    api_key: str,
    start_page: int = 1,
    max_pages: int | None = 4,
    auto_start_conversations: bool = False,
    respect_brand_auto_outreach: bool = False,
    session_factory=AsyncSessionLocal,
) -> dict[str, int | None]:
    """
    Polls paginated GET /v1/ndr (50/page) starting at `start_page`, upserting each NDR
    inside its own savepoint so one malformed record never aborts the page (AUD-04, AUD-05).
    """
    ingested = 0
    skipped = 0
    started = 0
    if not api_key:
        return {"ingested": 0, "skipped": 0, "started": 0, "next_page": 1}

    seen_ids: set[str] = set()
    page = max(1, start_page)
    pages_fetched = 0
    next_page_cursor: int | None = 1
    awbs_to_start: list[str] = []

    async with session_factory() as db:
        brand_auto_enabled: set[str] = set()
        if respect_brand_auto_outreach and not auto_start_conversations:
            rows = (
                await db.execute(
                    select(BrandConfig.brand_name).where(BrandConfig.auto_outreach_enabled.is_(True))
                )
            ).scalars().all()
            brand_auto_enabled = set(rows)

        while True:
            if max_pages is not None and pages_fetched >= max_pages:
                next_page_cursor = page
                break
            items, next_page = await tms_client.list_ndrs_page(
                api_key, status="open", page=page, per_page=50
            )
            pages_fetched += 1
            if not items:
                if next_page is None:
                    next_page_cursor = 1
                    break
                page = next_page
                continue

            for ndr in items:
                ndr_key = str(ndr.get("ndr_id") or ndr.get("awb"))
                if ndr_key in seen_ids:
                    continue
                seen_ids.add(ndr_key)

                try:
                    async with db.begin_nested():
                        shipment = await orchestrator.upsert_shipment_from_ndr(db, api_key, ndr)
                    ingested += 1
                    should_start_shipment = auto_start_conversations or (
                        respect_brand_auto_outreach and shipment.brand in brand_auto_enabled
                    )
                    if should_start_shipment and shipment.resolution_status in {"pending", "active"}:
                        existing_active = (
                            await db.execute(
                                select(Conversation.id)
                                .where(
                                    Conversation.shipment_id == shipment.id,
                                    Conversation.status.in_(["active", "awaiting_confirmation", "closed_abuse"]),
                                )
                                .limit(1)
                            )
                        ).scalar_one_or_none()
                        if existing_active is None:
                            awbs_to_start.append(shipment.awb)
                except ValidationError as exc:
                    skipped += 1
                    err_summary = [
                        {
                            "loc": ".".join(str(p) for p in err.get("loc", ())),
                            "type": err.get("type"),
                        }
                        for err in exc.errors(include_input=False)
                    ]
                    logger.warning(
                        "Skipping malformed NDR %s during sync: validation_errors=%s",
                        redact_for_logs(ndr_key)[:64],
                        err_summary,
                    )
                except (ValueError, TypeError, KeyError, OverflowError, IntegrityError, DataError) as exc:
                    skipped += 1
                    logger.warning(
                        "Skipping malformed NDR %s during sync (%s)",
                        redact_for_logs(ndr_key)[:64],
                        type(exc).__name__,
                    )

            await db.commit()

            if next_page is None:
                next_page_cursor = 1
                break
            page = next_page

    # Reuse orchestrator.start_conversation so lock, brand policy, and opt-out rules stay single-sourced (AUD-43)
    if awbs_to_start:
        for awb in awbs_to_start:
            try:
                async with session_factory() as db:
                    _, replies = await orchestrator.start_conversation(db, awb=awb, tms_api_key=api_key)
                    if replies:
                        started += 1
            except Exception as exc:
                logger.warning("Auto-outreach failed for awb=%s (%s)", awb, type(exc).__name__)

    return {
        "ingested": ingested,
        "skipped": skipped,
        "started": started,
        "next_page": next_page_cursor,
    }


async def process_no_reply_reminders(
    orchestrator: NDROrchestrator,
    *,
    delay_minutes: int = 15,
    session_factory=AsyncSessionLocal,
) -> dict[str, int]:
    """Sends max 1 reminder on silent conversations; escalates to ops after second silence."""
    now = datetime.now(UTC)
    cutoff = now - timedelta(minutes=delay_minutes)
    reminded = 0
    escalated = 0

    async with session_factory() as db:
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
    stale_pending_minutes: int = 2,
    session_factory=AsyncSessionLocal,
) -> dict[str, int]:
    """
    Sweeps transient `failed` AND crash-orphaned `pending` `tms_outbox` rows (skipping `superseded`
    and permanent `rejected` rows), reuses their exact persisted Idempotency-Key, syncs
    Shipment + Conversation, and sends the customer confirmation receipt on delivery success.
    """
    retried = 0
    succeeded = 0
    failed = 0
    superseded = 0
    default_hash = hash_api_key(default_api_key) if default_api_key else None
    stale_pending_cutoff = datetime.now(UTC) - timedelta(minutes=max(0, stale_pending_minutes))

    async with session_factory() as db:
        rows = (
            await db.execute(
                select(TmsOutbox)
                .where(
                    or_(
                        TmsOutbox.status == "failed",
                        and_(
                            TmsOutbox.status == "pending",
                            TmsOutbox.updated_at <= stale_pending_cutoff,
                        ),
                    ),
                    TmsOutbox.attempts < max_attempts,
                )
                .order_by(TmsOutbox.updated_at.asc())
                .limit(limit)
            )
        ).scalars().all()

        for rec in rows:
            # Defense-in-depth (AUD-02): never replay a failed delivery write if a newer delivery write exists
            if rec.action_type in DELIVERY_ACTION_TYPES:
                newer = (
                    await db.execute(
                        select(TmsOutbox)
                        .where(
                            TmsOutbox.tenant_key_hash == rec.tenant_key_hash,
                            TmsOutbox.awb == rec.awb,
                            TmsOutbox.action_type.in_(DELIVERY_ACTION_TYPES),
                            TmsOutbox.id != rec.id,
                            or_(
                                and_(
                                    TmsOutbox.created_at >= rec.created_at,
                                    TmsOutbox.status.in_(["succeeded", "pending"]),
                                ),
                                and_(
                                    TmsOutbox.created_at > rec.created_at,
                                    TmsOutbox.status == "failed",
                                ),
                            ),
                        )
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if newer is not None:
                    rec.status = "superseded"
                    superseded += 1
                    await db.commit()
                    continue

            conv = (
                await db.execute(
                    select(Conversation)
                    .where(
                        Conversation.tenant_key_hash == rec.tenant_key_hash,
                        Conversation.awb == rec.awb,
                        Conversation.status != "superseded",
                    )
                    .order_by(desc(Conversation.updated_at))
                    .limit(1)
                )
            ).scalar_one_or_none()

            api_key = conv.tms_api_key if (conv and conv.tms_api_key) else None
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
                    req_payload = rec.request_payload if isinstance(rec.request_payload, dict) else {}
                    followup = (
                        conv.pending_action_json.get("followup_reattempt")
                        if conv is not None
                        and rec.action_type == "address_update"
                        and isinstance(conv.pending_action_json, dict)
                        and conv.pending_action_json.get("action") == "address_update"
                        else None
                    )
                    apply_tms_write_outcome(
                        shipment=shipment,
                        conv=conv,
                        action_type=rec.action_type,
                        payload=req_payload,
                    )
                    if conv is not None and rec.action_type in DELIVERY_ACTION_TYPES:
                        pay_link = str((updated.response_payload or {}).get("payment_link") or "")
                        lang = conv.detected_language if conv.detected_language in {"en", "hinglish", "hi", "ta"} else "en"
                        receipt = committed_action_reply(
                            rec.action_type, req_payload, shipment.brand, pay_link, lang
                        )
                        allow_reattempt_followup = False
                        if rec.action_type in {"address_update", "prepaid"} and not conv.opted_out:
                            brand_cfg = await get_brand_config(db, shipment.brand)
                            allow_reattempt_followup = "reattempt" in brand_cfg.allowed_actions
                        if (
                            allow_reattempt_followup
                            and isinstance(followup, dict)
                            and followup.get("date")
                            and followup.get("slot")
                        ):
                            conv.pending_action_json = {
                                "action": "reattempt",
                                "status": "ready",
                                "date": followup["date"],
                                "slot": followup["slot"],
                                "sunday_shifted": bool(followup.get("sunday_shifted")),
                                "missing_fields": [],
                                "last_validation_reason": None,
                                "attempt_count": 0,
                                "ready_to_write": True,
                            }
                            transition_conversation_status(conv, "awaiting_confirmation")
                            receipt = f"{receipt}\n{followup_reattempt_prompt(str(followup['date']), str(followup['slot']), lang)}"
                        elif (
                            allow_reattempt_followup
                            and rec.action_type in {"address_update", "prepaid"}
                            and shipment.resolution_status != "rescued"
                        ):
                            conv.pending_action_json = {
                                "action": "reattempt",
                                "status": "collecting_reattempt",
                                "date": None,
                                "slot": None,
                                "missing_fields": ["date", "slot"],
                                "last_validation_reason": None,
                                "attempt_count": 0,
                                "ready_to_write": False,
                            }
                            transition_conversation_status(conv, "active")
                            receipt = f"{receipt}\n{offer_reattempt_after_update_prompt(valid_reattempt_dates(), lang)}"
                        extra_pii = [shipment.customer_phone, shipment.customer_name, shipment.address_line1]
                        db.add(
                            Message(
                                conversation_id=conv.id,
                                sender="agent",
                                text=receipt,
                                redacted_text=redact_for_logs(receipt, extra_pii),
                                language=lang,
                                metadata_json={
                                    "intent": "confirm_pending",
                                    "stage_used": "outbox_retry_receipt",
                                    "outcome_code": "committed_action",
                                    "validation_reason": None,
                                    "grounding_refs": [f"tms:write:{rec.action_type}", "source:outbox_retry"],
                                    "verbalizer_fallback_reason": None,
                                },
                            )
                        )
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
                    "Outbox auto-retry failed (awb=%s action=%s key=%s status=%s): %s",
                    rec.awb,
                    rec.action_type,
                    rec.idempotency_key,
                    rec.status,
                    exc,
                )

    return {
        "retried": retried,
        "succeeded": succeeded,
        "failed": failed,
        "superseded": superseded,
    }


async def purge_expired_conversation_keys(
    retention_hours: int = 48,
    session_factory=AsyncSessionLocal,
) -> dict[str, int]:
    """
    Clears encrypted Conversation.tms_api_key after a post-resolution grace TTL once
    zero pending/failed rows remain in tms_outbox for that (tenant_key_hash, awb) (AUD-13).
    """
    cutoff = datetime.now(UTC) - timedelta(hours=max(1, retention_hours))
    cleared = 0
    async with session_factory() as db:
        pending_outbox = (
            select(TmsOutbox.id)
            .where(
                TmsOutbox.tenant_key_hash == Conversation.tenant_key_hash,
                TmsOutbox.awb == Conversation.awb,
                TmsOutbox.status.in_(["pending", "failed"]),
            )
            .exists()
        )
        rows = (
            await db.execute(
                select(Conversation).where(
                    Conversation.tms_api_key != "",
                    Conversation.status.in_(["resolved", "opted_out", "closed_abuse", "superseded"]),
                    func.coalesce(Conversation.resolved_at, Conversation.updated_at) <= cutoff,
                    ~pending_outbox,
                )
            )
        ).scalars().all()
        for conv in rows:
            conv.tms_api_key = ""
            cleared += 1
        if cleared:
            await db.commit()
    return {"cleared": cleared}


@asynccontextmanager
async def _postgres_poller_lock(session_factory=AsyncSessionLocal):
    """Advisory leader lock on PostgreSQL pinned to one autocommit connection (AUD-42)."""
    bind = session_factory.kw.get("bind") if hasattr(session_factory, "kw") else None
    if bind is None:
        from app.db.session import engine as default_engine

        bind = default_engine
    if bind is None or bind.dialect.name != "postgresql":
        yield True
        return
    async with bind.connect() as conn:
        autocommit_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        acquired = bool(
            (await autocommit_conn.execute(text("SELECT pg_try_advisory_lock(hashtext('dellivery_ndr_poller'))"))).scalar()
        )
        try:
            yield acquired
        finally:
            if acquired:
                try:
                    await autocommit_conn.execute(text("SELECT pg_advisory_unlock(hashtext('dellivery_ndr_poller'))"))
                except Exception:
                    logger.warning("Failed to release Postgres poller advisory lock")


async def run_poll_cycle(
    settings: Settings,
    tms_client: TMSClient,
    orchestrator: NDROrchestrator,
    *,
    start_page: int | None = None,
    max_pages: int = 2,
    session_factory=AsyncSessionLocal,
) -> dict[str, object]:
    """
    Executes ingestion (with DB-persisted cursor), reminder sweep, outbox retry, and key cleanup
    in isolated try/except stages under a PostgreSQL advisory lock (AUD-04, AUD-05, AUD-42).
    """
    async with _postgres_poller_lock(session_factory) as lock_acquired:
        if not lock_acquired:
            logger.debug("Skipping poll cycle: another replica holds dellivery_ndr_poller lock")
            return {"skipped_lock_held": True}

        effective_start = start_page
        if effective_start is None and settings.tms_api_key:
            try:
                effective_start = await _load_cursor_page(settings.tms_api_key, session_factory=session_factory)
            except Exception:
                effective_start = 1
        next_page = effective_start or 1
        sync_res: dict[str, int | None] | None = None
        rem_res: dict[str, int] | None = None
        outbox_res: dict[str, int] | None = None

        if settings.tms_api_key:
            try:
                outside_quiet_hours = not _in_quiet_hours_ist(settings)
                should_auto_start = settings.auto_start_outreach and outside_quiet_hours
                sync_res = await sync_open_ndrs(
                    tms_client,
                    orchestrator,
                    api_key=settings.tms_api_key,
                    start_page=next_page,
                    max_pages=max_pages,
                    auto_start_conversations=should_auto_start,
                    respect_brand_auto_outreach=outside_quiet_hours,
                    session_factory=session_factory,
                )
                next_page = int(sync_res.get("next_page") or 1)
                await _save_cursor_page(settings.tms_api_key, next_page, session_factory=session_factory)
                logger.info(
                    "NDR poll cycle synced %d records (skipped=%d, next_page=%d)",
                    sync_res["ingested"],
                    sync_res["skipped"],
                    next_page,
                )
            except TMSClientError as exc:
                logger.warning("Transient TMS error during NDR sync stage: %s", exc)
            except Exception as exc:
                logger.error("Unexpected error during NDR sync stage (%s)", type(exc).__name__)

        try:
            rem_res = await process_no_reply_reminders(
                orchestrator,
                delay_minutes=settings.reminder_delay_minutes,
                session_factory=session_factory,
            )
            if rem_res["reminded"] or rem_res["escalated"]:
                logger.info("Reminder sweep: %s", rem_res)
        except Exception as exc:
            logger.error("Unexpected error during reminder sweep stage (%s)", type(exc).__name__)

        try:
            outbox_res = await retry_failed_outbox_writes(
                tms_client,
                default_api_key=settings.tms_api_key or "",
                session_factory=session_factory,
            )
            if outbox_res["retried"] or outbox_res["superseded"]:
                logger.info("Outbox retry sweep: %s", outbox_res)
        except Exception as exc:
            logger.error("Unexpected error during outbox retry stage (%s)", type(exc).__name__)

        purge_res: dict[str, int] | None = None
        try:
            purge_res = await purge_expired_conversation_keys(
                retention_hours=settings.tms_key_retention_hours,
                session_factory=session_factory,
            )
            if purge_res["cleared"]:
                logger.info("Purged expired conversation TMS keys: %s", purge_res)
        except Exception as exc:
            logger.error("Unexpected error during conversation key cleanup stage (%s)", type(exc).__name__)

        return {
            "sync": sync_res,
            "reminders": rem_res,
            "outbox": outbox_res,
            "key_purge": purge_res,
            "next_page": next_page,
        }


async def background_poll_loop(
    settings: Settings,
    tms_client: TMSClient,
    orchestrator: NDROrchestrator,
    stop_event: asyncio.Event,
) -> None:
    """Runs continuously on Cloud Run (--min-instances=1) with rotating pagination and stage isolation."""
    logger.info(
        "Background NDR poller started (interval=%ds, reminder_delay=%dm, auto_outreach=%s)",
        settings.tms_poll_interval_seconds,
        settings.reminder_delay_minutes,
        settings.auto_start_outreach,
    )
    while not stop_event.is_set():
        await run_poll_cycle(
            settings,
            tms_client,
            orchestrator,
            start_page=None,
            max_pages=2,
        )

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.tms_poll_interval_seconds)
        except TimeoutError:
            continue
