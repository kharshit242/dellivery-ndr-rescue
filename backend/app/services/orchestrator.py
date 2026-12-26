from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BrandConfig, Conversation, Message, Shipment
from app.services.llm_client import AgentDecision, LLMClient
from app.services.ndr_ingestion import (
    get_brand_config,
    log_timeline,
    upsert_shipment_from_ndr,
)
from app.services.ndr_schema import parse_ndr_payload
from app.services.orchestrator_templates import (
    ABUSE_CLOSE_REPLIES,
    AFFIRMATIVE_CONFIRMATIONS,
    NO_PROMISE_REPLIES,
    OPENING_TEMPLATES,
    OPT_OUT_REPLIES,
    REMINDER_TEMPLATES,
    SYSTEM_PROMPT,
    build_opening_message,
    committed_action_reply,
    confirm_address_reply,
    confirm_prepaid_prompt,
    confirm_reattempt_reply,
    confirm_rto_prompt,
    invalid_pincode_reply,
    llm_outage_fallback_reply,
    missing_address_reply,
    msg_action_disabled,
    pick_date_slot_reply,
    placeholder_fallback_reply,
    resolve_brand_language,
    slot_passed_reply,
)
from app.services.outbox_effects import apply_tms_write_outcome
from app.services.safety import (
    is_opt_out_message,
    mask_for_llm,
    redact_for_logs,
    violates_no_promise_policy,
)
from app.services.state_machine import (
    transition_conversation_status,
    transition_shipment_status,
)
from app.services.tms_client import TMSClient, TMSClientError, hash_api_key
from app.services.validators import (
    available_slots_for_date,
    detect_language,
    extract_address_parts,
    extract_reattempt_parts,
    normalize_slot,
    today_ist,
    valid_reattempt_dates,
    validate_reattempt_date,
    verify_pincode_serviceability,
)

__all__ = [
    "ABUSE_CLOSE_REPLIES",
    "NDROrchestrator",
    "NO_PROMISE_REPLIES",
    "OPENING_TEMPLATES",
    "OPT_OUT_REPLIES",
    "REMINDER_TEMPLATES",
    "SYSTEM_PROMPT",
]

logger = logging.getLogger("dellivery.orchestrator")

_PLACEHOLDER_TOKEN_RE = re.compile(r"\[(?:SAVED_ADDRESS_LINE1|CUSTOMER_PII|REDACTED_[A-Z_]+|UNIT_\d+)\]")
_LANDMARK_PREFIX_RE = re.compile(r"^(?:near|landmark|opp\.?|opposite|behind|beside)\s*[:\-]?\s*", re.IGNORECASE)
_LANDMARK_SUFFIX_RE = re.compile(r"\s*(?:ke\s+paas|ke\s+pas|के\s+पास|அருகில்)\s*$", re.IGNORECASE)


def _is_direct_confirmation(text: str) -> bool:
    cleaned = re.sub(r"[.!?,।]+", "", text.strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned in AFFIRMATIVE_CONFIRMATIONS


def _clean_field(val: str | None) -> str | None:
    if not val:
        return None
    cleaned = val.strip().strip(",.")
    if not cleaned or _PLACEHOLDER_TOKEN_RE.search(cleaned):
        return None
    return cleaned


def _clean_landmark(val: str | None) -> str | None:
    cleaned = _clean_field(val)
    if not cleaned:
        return None
    cleaned = _LANDMARK_PREFIX_RE.sub("", cleaned)
    cleaned = _LANDMARK_SUFFIX_RE.sub("", cleaned)
    return cleaned.strip().strip(",.") or None


class NDROrchestrator:
    def __init__(self, tms_client: TMSClient, llm_client: LLMClient):
        self.tms = tms_client
        self.llm = llm_client
        self._start_locks: OrderedDict[tuple[str, str], asyncio.Lock] = OrderedDict()
        self._reminder_locks: OrderedDict[str, asyncio.Lock] = OrderedDict()

    async def _log_timeline(
        self,
        db: AsyncSession,
        shipment: Shipment,
        event_type: str,
        summary: str,
        *,
        actor: str = "ai_agent",
        details: dict[str, Any] | None = None,
    ) -> None:
        await log_timeline(db, shipment, event_type, summary, actor=actor, details=details)

    async def _get_brand_config(self, db: AsyncSession, brand_name: str) -> BrandConfig:
        return await get_brand_config(db, brand_name)

    @staticmethod
    def _parse_ndr_fields(ndr: dict[str, Any]) -> dict[str, Any]:
        return parse_ndr_payload(ndr)

    async def upsert_shipment_from_ndr(
        self, db: AsyncSession, tms_api_key: str, ndr: dict[str, Any]
    ) -> Shipment:
        return await upsert_shipment_from_ndr(db, tms_api_key, ndr)

    def _resolve_brand_language(self, lang: str, brand_cfg: BrandConfig) -> str:
        return resolve_brand_language(lang, brand_cfg)

    def build_opening_message(
        self, shipment: Shipment, brand_cfg: BrandConfig | None = None
    ) -> tuple[str, str]:
        return build_opening_message(shipment, brand_cfg)

    def _get_start_lock(self, tenant_hash: str, awb: str) -> asyncio.Lock:
        key = (tenant_hash, awb)
        lock = self._start_locks.get(key)
        if lock is not None:
            self._start_locks.move_to_end(key)
            return lock
        if len(self._start_locks) >= 2048:
            for k, lk in list(self._start_locks.items()):
                if not lk.locked():
                    self._start_locks.pop(k, None)
                    break
        lock = asyncio.Lock()
        self._start_locks[key] = lock
        return lock

    def _get_reminder_lock(self, conversation_id: str) -> asyncio.Lock:
        lock = self._reminder_locks.get(conversation_id)
        if lock is not None:
            self._reminder_locks.move_to_end(conversation_id)
            return lock
        if len(self._reminder_locks) >= 2048:
            for k, lk in list(self._reminder_locks.items()):
                if not lk.locked():
                    self._reminder_locks.pop(k, None)
                    break
        lock = asyncio.Lock()
        self._reminder_locks[conversation_id] = lock
        return lock

    async def start_conversation(
        self, db: AsyncSession, *, awb: str, tms_api_key: str
    ) -> tuple[Conversation, list[str]]:
        tenant_hash = hash_api_key(tms_api_key)
        lock = self._get_start_lock(tenant_hash, awb)
        async with lock:
            ndr = await self.tms.get_ndr_by_awb(tms_api_key, awb)
            ship_data: dict[str, Any] = {}
            if not ndr:
                ship_data = await self.tms.get_shipment(tms_api_key, awb)
                ndr = ship_data.get("ndr") or ship_data

            shipment = await self.upsert_shipment_from_ndr(db, tms_api_key, ndr)

            existing_convs = (
                await db.execute(
                    select(Conversation)
                    .where(
                        Conversation.shipment_id == shipment.id,
                        Conversation.tenant_key_hash == tenant_hash,
                    )
                    .order_by(Conversation.created_at.desc())
                )
            ).scalars().all()

            # 1. Hard Opt-Out Check: never send an opening message to an opted-out shipment
            tms_opted_out = bool(
                (isinstance(ndr, dict) and ndr.get("opted_out"))
                or (isinstance(ship_data, dict) and ship_data.get("opted_out"))
            )
            local_opted_out = (
                shipment.resolution_status == "opted_out"
                or any(c.opted_out or c.status == "opted_out" for c in existing_convs)
            )
            if tms_opted_out or local_opted_out:
                if transition_shipment_status(shipment, "opted_out") and not shipment.final_action:
                    shipment.final_action = "opt_out"
                opted_conv = next(
                    (c for c in existing_convs if c.opted_out or c.status == "opted_out"),
                    None,
                )
                if opted_conv is None:
                    opted_conv = Conversation(
                        shipment_id=shipment.id,
                        awb=shipment.awb,
                        tenant_key_hash=shipment.tenant_key_hash,
                        tms_api_key=tms_api_key,
                        status="opted_out",
                        mode="ai",
                        detected_language="en",
                        opted_out=True,
                    )
                    db.add(opted_conv)
                else:
                    opted_conv.tms_api_key = tms_api_key
                    opted_conv.opted_out = True
                    transition_conversation_status(opted_conv, "opted_out")
                await db.commit()
                await db.refresh(opted_conv)
                return opted_conv, []

            # 2. Deduplicate concurrent or repeated starts for an already-active conversation
            active_conv = next(
                (c for c in existing_convs if c.status in {"active", "awaiting_confirmation"}),
                None,
            )
            if active_conv is not None:
                active_conv.tms_api_key = tms_api_key
                first_agent_msg = (
                    await db.execute(
                        select(Message)
                        .where(
                            Message.conversation_id == active_conv.id,
                            Message.sender == "agent",
                        )
                        .order_by(Message.created_at.asc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                await db.commit()
                return active_conv, ([first_agent_msg.text] if first_agent_msg else [])

            brand_cfg = await self._get_brand_config(db, shipment.brand)
            opening_text, lang = self.build_opening_message(shipment, brand_cfg)

            conv = Conversation(
                shipment_id=shipment.id,
                awb=shipment.awb,
                tenant_key_hash=shipment.tenant_key_hash,
                tms_api_key=tms_api_key,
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
            await self._log_timeline(
                db,
                shipment,
                "outbound_sent",
                f"Sent tailored opening message ({shipment.reason_code}) in {lang}",
                actor="ai_agent",
                details={"conversation_id": conv.id, "language": lang},
            )
            await db.commit()
            await db.refresh(conv)
            return conv, [opening_text]

    async def send_one_reminder(self, db: AsyncSession, *, conversation_id: str) -> list[str]:
        """
        Sends AT MOST ONE reminder if silent (atomic across concurrent callers);
        never sends during human takeover; escalates to ops on a subsequent silent check.
        """
        lock = self._get_reminder_lock(conversation_id)
        if lock.locked():
            return []

        async with lock:
            conv = (
                await db.execute(select(Conversation).where(Conversation.id == conversation_id))
            ).scalar_one_or_none()
            if (
                not conv
                or conv.opted_out
                or conv.mode == "human"
                or conv.status in {"resolved", "opted_out", "closed_abuse", "escalated"}
            ):
                return []

            shipment = (
                await db.execute(select(Shipment).where(Shipment.id == conv.shipment_id))
            ).scalar_one()
            brand_cfg = await self._get_brand_config(db, shipment.brand)

            if conv.reminder_sent_at is not None:
                esc = await db.execute(
                    update(Conversation)
                    .where(
                        Conversation.id == conv.id,
                        Conversation.mode == "ai",
                        Conversation.opted_out.is_(False),
                        Conversation.status.in_(["active", "awaiting_confirmation"]),
                    )
                    .values(status="escalated")
                )
                if getattr(esc, "rowcount", 0) != 1:
                    await db.rollback()
                    return []
                transition_shipment_status(shipment, "escalated")
                await self._log_timeline(
                    db,
                    shipment,
                    "escalated_no_reply",
                    "No reply after 1 reminder; handed over to NDR ops desk",
                    actor="system",
                )
                await db.commit()
                return []

            now = datetime.now(UTC)
            claim = await db.execute(
                update(Conversation)
                .where(
                    Conversation.id == conv.id,
                    Conversation.reminder_sent_at.is_(None),
                    Conversation.opted_out.is_(False),
                    Conversation.mode == "ai",
                    Conversation.status.in_(["active", "awaiting_confirmation"]),
                )
                .values(reminder_sent_at=now)
            )
            if getattr(claim, "rowcount", 0) != 1:
                await db.rollback()
                return []

            lang = self._resolve_brand_language(
                conv.detected_language if conv.detected_language in REMINDER_TEMPLATES else "en",
                brand_cfg,
            )
            item_name = shipment.items_json[0]["name"] if shipment.items_json else "order item"
            reminder_text = REMINDER_TEMPLATES[lang].format(brand=shipment.brand, item=item_name)

            db.add(
                Message(
                    conversation_id=conv.id,
                    sender="agent",
                    text=reminder_text,
                    redacted_text=reminder_text,
                    language=lang,
                    metadata_json={"intent": "reminder"},
                )
            )
            await self._log_timeline(
                db,
                shipment,
                "reminder_sent",
                f"Sent 1 reminder ({lang}); next silence escalates to ops",
                actor="ai_agent",
            )
            await db.commit()
            return [reminder_text]

    async def handle_customer_message(
        self, db: AsyncSession, *, conversation_id: str, text: str
    ) -> list[str]:
        conv = (
            await db.execute(select(Conversation).where(Conversation.id == conversation_id))
        ).scalar_one_or_none()
        if not conv:
            raise ValueError(f"Conversation {conversation_id} not found")

        shipment = (
            await db.execute(select(Shipment).where(Shipment.id == conv.shipment_id))
        ).scalar_one()
        brand_cfg = await self._get_brand_config(db, shipment.brand)

        text = text[:2000]
        lang = self._resolve_brand_language(
            detect_language(text, fallback=conv.detected_language), brand_cfg
        )
        conv.detected_language = lang
        extra_pii = [shipment.customer_phone, shipment.customer_name, shipment.address_line1]

        db.add(
            Message(
                conversation_id=conv.id,
                sender="customer",
                text=text,
                redacted_text=redact_for_logs(text, extra_pii),
                language=lang,
            )
        )
        await self._log_timeline(
            db, shipment, "customer_replied", f"Customer replied ({lang})", actor="customer"
        )
        await db.commit()

        if conv.opted_out:
            return []
        if is_opt_out_message(text):
            return await self._execute_opt_out(db, conv, shipment, lang)
        if conv.status == "closed_abuse" or conv.mode == "human":
            return []

        if (
            conv.pending_action_json
            and conv.pending_action_json.get("ready_to_write")
            and _is_direct_confirmation(text)
        ):
            pending_action = str(conv.pending_action_json.get("action") or "")
            if pending_action not in brand_cfg.allowed_actions:
                conv.pending_action_json = None
                transition_conversation_status(conv, "active")
                reply = msg_action_disabled(pending_action, lang)
            else:
                reply = await self._commit_pending_action_to_tms(
                    db, conv, shipment, conv.pending_action_json, lang
                )
            db.add(
                Message(
                    conversation_id=conv.id,
                    sender="agent",
                    text=reply,
                    redacted_text=redact_for_logs(reply, extra_pii),
                    language=lang,
                    metadata_json={"intent": "confirm_pending", "fast_path": True},
                )
            )
            await db.commit()
            return [reply]

        masked_input, mask_ctx = mask_for_llm(text, extra_pii=extra_pii)

        history_rows = (
            await db.execute(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.created_at.asc())
            )
        ).scalars().all()
        recent_history = [
            {"sender": m.sender, "text": m.redacted_text}
            for m in history_rows[-8:]
        ]

        pending_safe = None
        if conv.pending_action_json:
            p = conv.pending_action_json
            pending_safe = {
                "action": p.get("action"),
                "status": p.get("status"),
                "ready_to_write": p.get("ready_to_write"),
                "has_line1": bool(p.get("line1")),
                "has_landmark": bool(p.get("landmark")),
                "has_pincode": bool(p.get("pincode")),
                "date": p.get("date"),
                "slot": p.get("slot"),
            }

        user_prompt = json.dumps(
            {
                "today_ist": today_ist().isoformat(),
                "available_slots_today_ist": available_slots_for_date(today_ist()),
                "valid_reattempt_dates_ist": [d.isoformat() for d in valid_reattempt_dates()],
                "brand": shipment.brand,
                "brand_tone": brand_cfg.tone,
                "allowed_actions": brand_cfg.allowed_actions,
                "supported_languages": brand_cfg.supported_languages,
                "reason_code": shipment.reason_code,
                "courier_remark": (
                    redact_for_logs(shipment.courier_remark, extra_pii)
                    if shipment.courier_remark
                    else None
                ),
                "cod_amount": shipment.cod_amount,
                "city": shipment.address_city,
                "items": [i.get("name") for i in (shipment.items_json or [])],
                "detected_language": lang,
                "pending_action": pending_safe,
                "recent_history": recent_history,
                "latest_customer_message": masked_input,
            },
            ensure_ascii=False,
        )

        # Close the implicit SELECT transaction before awaiting external LLM calls (AUD-21)
        if db.in_transaction():
            await db.commit()

        try:
            decision, llm_meta = await self.llm.decide(
                db,
                conversation_id=conv.id,
                system_prompt=SYSTEM_PROMPT,
                user_prompt=user_prompt,
            )
        except Exception as exc:
            logger.error("All LLM providers failed for conv=%s: %s", conv.id, exc)
            fallback_reply = llm_outage_fallback_reply(shipment.brand, lang)
            transition_conversation_status(conv, "escalated")
            transition_shipment_status(shipment, "escalated")
            db.add(
                Message(
                    conversation_id=conv.id,
                    sender="agent",
                    text=fallback_reply,
                    redacted_text=fallback_reply,
                    language=lang,
                    metadata_json={"intent": "llm_outage_fallback"},
                )
            )
            await self._log_timeline(
                db,
                shipment,
                "llm_outage_escalated",
                "LLM providers unavailable; sent graceful fallback and escalated to ops desk",
                actor="system",
                details={"error": str(exc)[:200]},
            )
            await db.commit()
            return [fallback_reply]

        if decision.intent == "opt_out":
            return await self._execute_opt_out(db, conv, shipment, lang)

        reply = await self._apply_decision(
            db, conv, shipment, brand_cfg, decision, text, mask_ctx, lang
        )

        if reply and violates_no_promise_policy(reply):
            logger.warning("Blocked unsafe promise in LLM output for conv=%s", conv.id)
            reply = NO_PROMISE_REPLIES.get(lang, NO_PROMISE_REPLIES["en"])

        if reply and _PLACEHOLDER_TOKEN_RE.search(reply):
            logger.warning("Blocked leaked placeholder token in reply for conv=%s", conv.id)
            reply = placeholder_fallback_reply(lang)

        replies: list[str] = []
        if reply:
            db.add(
                Message(
                    conversation_id=conv.id,
                    sender="agent",
                    text=reply,
                    redacted_text=redact_for_logs(reply, extra_pii),
                    language=lang,
                    metadata_json={"intent": decision.intent, **llm_meta},
                )
            )
            replies.append(reply)

        await db.commit()
        return replies

    async def _execute_opt_out(
        self, db: AsyncSession, conv: Conversation, shipment: Shipment, lang: str
    ) -> list[str]:
        conv.opted_out = True
        transition_conversation_status(conv, "opted_out")
        conv.pending_action_json = None
        conv.resolved_at = datetime.now(UTC)
        transition_shipment_status(shipment, "opted_out")
        if not shipment.final_action:
            shipment.final_action = "opt_out"

        reply = OPT_OUT_REPLIES.get(lang, OPT_OUT_REPLIES["en"])
        db.add(
            Message(
                conversation_id=conv.id,
                sender="agent",
                text=reply,
                redacted_text=reply,
                language=lang,
                metadata_json={"intent": "opt_out"},
            )
        )
        await self._log_timeline(
            db,
            shipment,
            "opted_out",
            "Customer opted out via STOP; local opt-out locked immediately",
            actor="ai_agent",
            details={"conversation_id": conv.id},
        )
        await db.commit()

        try:
            outbox = await self.tms.opt_out_shipment(db, conv.tms_api_key, shipment.awb)
            await self._log_timeline(
                db,
                shipment,
                "tms_write_succeeded",
                "TMS opt-out synced successfully",
                actor="tms",
                details={"action": "opt_out", "idempotency_key": outbox.idempotency_key},
            )
            await db.commit()
        except TMSClientError as exc:
            logger.warning(
                "TMS opt-out sync failed for awb=%s (local opt-out locked; queued for retry): %s",
                shipment.awb,
                exc,
            )
            await self._log_timeline(
                db,
                shipment,
                "tms_write_failed",
                "TMS opt-out temporarily unavailable; customer locked locally and queued for auto-retry",
                actor="system",
                details={"action": "opt_out", "error": str(exc)[:200]},
            )
            await db.commit()

        return [reply]

    async def _apply_decision(
        self,
        db: AsyncSession,
        conv: Conversation,
        shipment: Shipment,
        brand_cfg: BrandConfig,
        decision: AgentDecision,
        raw_customer_text: str,
        mask_ctx: Any,
        lang: str,
    ) -> str:
        if decision.intent == "close_politely":
            transition_conversation_status(conv, "closed_abuse")
            conv.pending_action_json = None
            transition_shipment_status(shipment, "escalated")
            await self._log_timeline(
                db,
                shipment,
                "escalated_abuse",
                "Closed politely due to customer frustration/abuse; escalated to ops (no TMS write-back)",
                actor="ai_agent",
            )
            return ABUSE_CLOSE_REPLIES.get(lang, ABUSE_CLOSE_REPLIES["en"]).format(
                contact=brand_cfg.support_contact
            )

        if decision.intent == "no_promise":
            conv.pending_action_json = None
            await self._log_timeline(
                db,
                shipment,
                "policy_guard_no_promise",
                "Declined discount/refund request; offered re-attempt or return",
                actor="ai_agent",
            )
            return NO_PROMISE_REPLIES.get(lang, NO_PROMISE_REPLIES["en"])

        if decision.intent == "redirect":
            return mask_ctx.restore(decision.reply_text) or decision.reply_text

        if decision.intent == "confirm_pending" and conv.pending_action_json:
            if conv.pending_action_json.get("ready_to_write"):
                pending_action = str(conv.pending_action_json.get("action") or "")
                if pending_action not in brand_cfg.allowed_actions:
                    conv.pending_action_json = None
                    transition_conversation_status(conv, "active")
                    return msg_action_disabled(pending_action, lang)
                return await self._commit_pending_action_to_tms(
                    db, conv, shipment, conv.pending_action_json, lang
                )

        if decision.intent == "reject_pending":
            conv.pending_action_json = None
            transition_conversation_status(conv, "active")
            return mask_ctx.restore(decision.reply_text) or decision.reply_text

        if decision.intent == "reattempt":
            if "reattempt" not in brand_cfg.allowed_actions:
                return msg_action_disabled("reattempt", lang)
            return await self._propose_reattempt(db, conv, shipment, decision, raw_customer_text, lang)

        if decision.intent == "address_update" or (
            conv.pending_action_json
            and conv.pending_action_json.get("action") == "address_update"
            and conv.pending_action_json.get("status") == "needs_pincode"
        ):
            if "address_update" not in brand_cfg.allowed_actions:
                return msg_action_disabled("address_update", lang)
            return await self._propose_address_update(
                db, conv, shipment, decision, raw_customer_text, mask_ctx, lang
            )

        if decision.intent == "prepaid":
            if "prepaid" not in brand_cfg.allowed_actions:
                return msg_action_disabled("prepaid", lang)
            conv.pending_action_json = {"action": "prepaid", "ready_to_write": True}
            transition_conversation_status(conv, "awaiting_confirmation")
            return confirm_prepaid_prompt(shipment.cod_amount, lang)

        if decision.intent == "rto":
            if "rto" not in brand_cfg.allowed_actions:
                return msg_action_disabled("rto", lang)
            conv.pending_action_json = {
                "action": "rto",
                "reason": decision.rto_reason or "Customer requested cancellation/return",
                "ready_to_write": True,
            }
            transition_conversation_status(conv, "awaiting_confirmation")
            return confirm_rto_prompt(shipment.brand, lang)

        return mask_ctx.restore(decision.reply_text) or decision.reply_text

    async def _propose_reattempt(
        self,
        db: AsyncSession,
        conv: Conversation,
        shipment: Shipment,
        decision: AgentDecision,
        raw_customer_text: str,
        lang: str,
    ) -> str:
        fb_offset, fb_slot = extract_reattempt_parts(raw_customer_text)
        slot = normalize_slot(decision.slot) or fb_slot
        day_offset = decision.day_offset if decision.day_offset is not None else fb_offset
        date_check = validate_reattempt_date(
            day_offset=day_offset,
            explicit_date=None if day_offset is not None else decision.explicit_date,
            slot=slot,
        )

        if date_check.reason == "slot_already_passed":
            return slot_passed_reply(
                slot, available_slots_for_date(today_ist()), valid_reattempt_dates(), today_ist(), lang
            )

        if not date_check.valid or not date_check.date_iso or not slot:
            return pick_date_slot_reply(valid_reattempt_dates(), lang)

        conv.pending_action_json = {
            "action": "reattempt",
            "date": date_check.date_iso,
            "slot": slot,
            "sunday_shifted": date_check.sunday_shifted,
            "ready_to_write": True,
        }
        transition_conversation_status(conv, "awaiting_confirmation")
        return confirm_reattempt_reply(date_check.date_iso, slot, date_check.sunday_shifted, lang)

    async def _propose_address_update(
        self,
        db: AsyncSession,
        conv: Conversation,
        shipment: Shipment,
        decision: AgentDecision,
        raw_customer_text: str,
        mask_ctx: Any,
        lang: str,
    ) -> str:
        pending_raw = conv.pending_action_json
        prev: dict[str, Any] = (
            pending_raw
            if isinstance(pending_raw, dict) and pending_raw.get("action") == "address_update"
            else {}
        )

        fb_line1, fb_landmark, fb_pin = extract_address_parts(raw_customer_text)
        new_line1 = _clean_field(mask_ctx.restore(decision.address_line1)) or fb_line1
        new_landmark = _clean_landmark(mask_ctx.restore(decision.address_landmark)) or fb_landmark
        raw_pin = fb_pin or _clean_field(decision.address_pincode)

        line1 = new_line1 or prev.get("line1")
        landmark = new_landmark or prev.get("landmark")
        pincode = raw_pin or prev.get("pincode")

        if raw_pin:
            if db.in_transaction():
                await db.commit()
            pin_res = await verify_pincode_serviceability(self.tms, conv.tms_api_key, raw_pin)
            await self._log_timeline(
                db,
                shipment,
                "pincode_checked",
                f"Checked pincode {pin_res.pincode}: valid={pin_res.valid}, serviceable={pin_res.serviceable}",
                actor="system",
                details={
                    "pincode": pin_res.pincode,
                    "valid": pin_res.valid,
                    "serviceable": pin_res.serviceable,
                },
            )
            if not (pin_res.valid and pin_res.serviceable):
                conv.pending_action_json = {
                    "action": "address_update",
                    "line1": line1,
                    "landmark": landmark,
                    "pincode": None,
                    "status": "needs_pincode",
                    "ready_to_write": False,
                }
                return invalid_pincode_reply(pin_res.pincode, lang)
            pincode = pin_res.pincode

        if not line1 or not landmark or not pincode:
            conv.pending_action_json = {
                "action": "address_update",
                "line1": line1,
                "landmark": landmark,
                "pincode": pincode,
                "ready_to_write": False,
            }
            return missing_address_reply(lang)

        conv.pending_action_json = {
            "action": "address_update",
            "line1": line1,
            "landmark": landmark,
            "city": shipment.address_city,
            "pincode": pincode,
            "ready_to_write": True,
        }
        transition_conversation_status(conv, "awaiting_confirmation")
        return confirm_address_reply(str(line1), str(landmark), shipment.address_city, str(pincode), lang)

    async def _commit_pending_action_to_tms(
        self,
        db: AsyncSession,
        conv: Conversation,
        shipment: Shipment,
        pending: dict[str, Any],
        lang: str,
    ) -> str:
        action = pending["action"]
        await self._log_timeline(
            db, shipment, "tms_write_attempted", f"Writing confirmed {action} to TMS", actor="ai_agent"
        )
        await db.commit()

        pay_link = ""
        if action == "reattempt":
            outbox = await self.tms.schedule_reattempt(
                db, conv.tms_api_key, shipment.awb, date_iso=pending["date"], slot=pending["slot"]
            )
        elif action == "address_update":
            outbox = await self.tms.update_address(
                db,
                conv.tms_api_key,
                shipment.awb,
                line1=pending["line1"],
                landmark=pending["landmark"],
                city=pending["city"],
                pincode=pending["pincode"],
            )
        elif action == "prepaid":
            outbox = await self.tms.switch_to_prepaid(db, conv.tms_api_key, shipment.awb)
            pay_link = str((outbox.response_payload or {}).get("payment_link") or "")
        elif action == "rto":
            outbox = await self.tms.confirm_rto(
                db, conv.tms_api_key, shipment.awb, reason=pending.get("reason", "Customer refused")
            )
        else:
            raise ValueError(f"Unsupported pending action: {action}")

        reply = committed_action_reply(action, pending, shipment.brand, pay_link, lang)
        apply_tms_write_outcome(
            shipment=shipment,
            conv=conv,
            action_type=action,
            payload=pending,
        )
        await self._log_timeline(
            db,
            shipment,
            "tms_write_succeeded",
            f"TMS write-back succeeded for {action}",
            actor="tms",
            details={
                "action": action,
                "idempotency_key": outbox.idempotency_key,
                "attempts": outbox.attempts,
            },
        )
        return reply
