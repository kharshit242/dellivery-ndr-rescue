from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BrandConfig, Conversation, Message, Shipment
from app.services.llm_client import AgentDecision, AgentExtraction, LLMClient
from app.services.ndr_ingestion import (
    get_brand_config,
    log_timeline,
    upsert_shipment_from_ndr,
)
from app.services.ndr_schema import parse_ndr_payload
from app.services.orchestrator_actions import (
    apply_agent_decision,
    apply_agent_extraction,
    build_already_booked_reply,
    commit_pending_action_to_tms,
    commit_pending_action_to_tms_outcome,
    execute_opt_out,
    propose_address_update,
    propose_reattempt,
)
from app.services.orchestrator_actions import (
    is_direct_confirmation as _is_direct_confirmation,
)
from app.services.orchestrator_templates import (
    ABUSE_CLOSE_REPLIES,
    EXTRACT_SYSTEM_PROMPT,
    NO_PROMISE_REPLIES,
    OPENING_TEMPLATES,
    OPT_OUT_REPLIES,
    REMINDER_TEMPLATES,
    SYSTEM_PROMPT,
    TONE_STYLE_GUIDES,
    VERBALIZE_SYSTEM_PROMPT,
    TurnOutcome,
    assemble_confirmation_reply,
    build_opening_message,
    check_confirmation_intro,
    llm_outage_fallback_reply,
    msg_action_disabled,
    placeholder_fallback_reply,
    resolve_brand_language,
)
from app.services.safety import (
    PLACEHOLDER_TOKEN_RE as _PLACEHOLDER_TOKEN_RE,
)
from app.services.safety import (
    contains_premature_commitment,
    is_opt_out_message,
    mask_for_llm,
    redact_for_logs,
    violates_no_promise_policy,
)
from app.services.state_machine import (
    transition_conversation_status,
    transition_shipment_status,
)
from app.services.tms_client import TMSClient, hash_api_key
from app.services.validators import (
    available_slots_for_date,
    detect_language,
    has_english_only_lead_in,
    today_ist,
    valid_reattempt_dates,
    verify_script_match,
    verify_verbalized_reply,
)

__all__ = [
    "ABUSE_CLOSE_REPLIES",
    "EXTRACT_SYSTEM_PROMPT",
    "NDROrchestrator",
    "NO_PROMISE_REPLIES",
    "OPENING_TEMPLATES",
    "OPT_OUT_REPLIES",
    "REMINDER_TEMPLATES",
    "SYSTEM_PROMPT",
    "VERBALIZE_SYSTEM_PROMPT",
]

logger = logging.getLogger("dellivery.orchestrator")


def _norm_compare(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _sanitize_verified_facts_for_stage2(facts: dict[str, Any]) -> dict[str, Any]:
    """Guarantees raw address_line1 never reaches Stage 2 even if added later."""
    return {k: v for k, v in facts.items() if k not in {"line1", "address_line1", "customer_phone", "customer_name"} and v is not None}


class NDROrchestrator:
    def __init__(self, tms_client: TMSClient, llm_client: LLMClient):
        self.tms = tms_client
        self.llm = llm_client
        self._start_locks: OrderedDict[tuple[str, str], asyncio.Lock] = OrderedDict()
        self._reminder_locks: OrderedDict[str, asyncio.Lock] = OrderedDict()
        self._conv_locks: OrderedDict[str, asyncio.Lock] = OrderedDict()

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

    def _get_conv_lock(self, conversation_id: str) -> asyncio.Lock:
        lock = self._conv_locks.get(conversation_id)
        if lock is not None:
            self._conv_locks.move_to_end(conversation_id)
            return lock
        if len(self._conv_locks) >= 2048:
            for k, lk in list(self._conv_locks.items()):
                if not lk.locked():
                    self._conv_locks.pop(k, None)
                    break
        lock = asyncio.Lock()
        self._conv_locks[conversation_id] = lock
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

            closed_abuse_conv = next(
                (c for c in existing_convs if c.status == "closed_abuse"),
                None,
            )
            if closed_abuse_conv is not None:
                closed_abuse_conv.tms_api_key = tms_api_key
                await db.commit()
                await db.refresh(closed_abuse_conv)
                return closed_abuse_conv, []

            brand_cfg = await self._get_brand_config(db, shipment.brand)
            if shipment.resolution_status in {"rescued", "rto"}:
                resolved_conv = next(
                    (c for c in existing_convs if c.status == "resolved"),
                    None,
                )
                if resolved_conv is not None:
                    resolved_conv.tms_api_key = tms_api_key
                    lang = self._resolve_brand_language(resolved_conv.detected_language, brand_cfg)
                    status_line = await build_already_booked_reply(db, resolved_conv, shipment, lang)
                    await db.commit()
                    await db.refresh(resolved_conv)
                    return resolved_conv, [status_line]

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

    async def _run_stage2_verbalize(
        self,
        db: AsyncSession,
        *,
        conv: Conversation,
        shipment: Shipment,
        brand_cfg: BrandConfig,
        outcome: TurnOutcome,
        lang: str,
        masked_input: str,
        recent_history_4: list[dict[str, str]],
        last_agent_text: str | None,
        remaining_budget: float,
    ) -> tuple[str, str, str | None, dict[str, Any]]:
        """
        Runs Stage 2 grounded verbalization with strict timeout budget, non-duplication,
        token leak, false-confirmation, no-promise, and multilingual fact checks.
        Returns (reply_text, stage_used, verbalizer_fallback_reason, verbalize_meta).
        """
        if outcome.skip_verbalizer:
            return outcome.reply_fallback, "stage1_extract+deterministic_template", None, {}

        verbalize_timeout = min(4.0, remaining_budget)
        if verbalize_timeout <= 0.4:
            return (
                outcome.reply_fallback,
                "stage1_extract+deterministic_fallback",
                "budget_exhausted",
                {},
            )

        payload: dict[str, Any] = {
            "brand": shipment.brand,
            "brand_tone": brand_cfg.tone,
            "tone_style_guide": TONE_STYLE_GUIDES.get(
                brand_cfg.tone, TONE_STYLE_GUIDES["warm_professional"]
            ),
            "language": lang,
            "outcome_code": outcome.outcome_code,
            "confirmation_kind": outcome.confirmation_kind,
            "verified_facts": _sanitize_verified_facts_for_stage2(outcome.verified_facts),
            "missing_fields": outcome.missing_fields,
            "already_collected_fields": outcome.already_collected_fields,
            "validation_reason": outcome.validation_reason,
            "attempt_count": outcome.attempt_count,
            "escalation_offered": outcome.escalate_to_ops,
            "faq_topic": outcome.faq_topic,
            "faq_snippet": outcome.faq_snippet,
            "grounding_refs": outcome.grounding_refs,
            "recent_history": recent_history_4,
        }
        # Guardrail: include current masked_input on clarify/redirect and mixed FAQ turns
        if outcome.outcome_code in {"clarify", "redirect"} or (
            outcome.faq_topic != "none" and outcome.faq_snippet
        ):
            payload["latest_customer_message"] = masked_input

        try:
            verbalized, verb_meta = await self.llm.verbalize(
                db,
                conversation_id=conv.id,
                system_prompt=VERBALIZE_SYSTEM_PROMPT,
                user_prompt=json.dumps(payload, ensure_ascii=False),
                timeout_seconds=verbalize_timeout,
            )
        except Exception as exc:
            logger.warning(
                "Stage 2 verbalizer failed for conv=%s (%s); using deterministic fallback (no escalation)",
                conv.id,
                type(exc).__name__,
            )
            return (
                outcome.reply_fallback,
                "stage1_extract+deterministic_fallback",
                f"error:{type(exc).__name__}",
                {},
            )

        candidate = (verbalized.reply_text or "").strip()
        if not candidate:
            return outcome.reply_fallback, "stage1_extract+deterministic_fallback", "empty_reply", verb_meta
        if _PLACEHOLDER_TOKEN_RE.search(candidate):
            return (
                outcome.reply_fallback,
                "stage1_extract+deterministic_fallback",
                "placeholder_token_leak",
                verb_meta,
            )
        if violates_no_promise_policy(candidate):
            return (
                outcome.reply_fallback,
                "stage1_extract+deterministic_fallback",
                "no_promise_violation",
                verb_meta,
            )
        if lang == "hinglish" and has_english_only_lead_in(candidate):
            return outcome.reply_fallback, "stage1_extract+deterministic_fallback", "english_lead_in", verb_meta

        if outcome.confirmation_kind:
            if contains_premature_commitment(candidate, lang):
                return (
                    outcome.reply_fallback,
                    "stage1_extract+deterministic_fallback",
                    "premature_commitment",
                    verb_meta,
                )
            if not verify_script_match(candidate, lang):
                return (
                    outcome.reply_fallback,
                    "stage1_extract+deterministic_fallback",
                    "script_mismatch",
                    verb_meta,
                )
            intro_ok, intro_reason = check_confirmation_intro(candidate, outcome)
            if not intro_ok:
                return (
                    outcome.reply_fallback,
                    "stage1_extract+deterministic_fallback",
                    intro_reason,
                    verb_meta,
                )
            assembled = assemble_confirmation_reply(
                candidate,
                outcome.confirmation_summary_lines,
                outcome.confirmation_cta or "",
            )
            return assembled, "stage1_extract+stage2_verbalize", None, verb_meta

        fact_ok, fact_reason = verify_verbalized_reply(
            candidate,
            lang=lang,
            outcome_code=outcome.outcome_code,
            verified_facts=outcome.verified_facts,
            missing_fields=outcome.missing_fields,
        )
        if not fact_ok:
            return outcome.reply_fallback, "stage1_extract+deterministic_fallback", fact_reason, verb_meta

        # Last-resort safety net against verbatim repeated replies
        if last_agent_text and _norm_compare(candidate) == _norm_compare(last_agent_text):
            if _norm_compare(outcome.reply_fallback) != _norm_compare(last_agent_text):
                return (
                    outcome.reply_fallback,
                    "stage1_extract+deterministic_fallback",
                    "duplicate_reply",
                    verb_meta,
                )

        return candidate, "stage1_extract+stage2_verbalize", None, verb_meta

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
        prev_lang = self._resolve_brand_language(conv.detected_language, brand_cfg)
        lang = self._resolve_brand_language(
            detect_language(text, fallback=prev_lang), brand_cfg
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

        # Stage 0 (0 LLM calls, lock-free): opt-out and human/abuse checks run immediately so STOP never waits
        if conv.opted_out:
            return []
        if is_opt_out_message(text):
            return await self._execute_opt_out(db, conv, shipment, lang)
        if conv.status == "closed_abuse" or conv.mode == "human":
            return []

        conv_lock = self._get_conv_lock(conv.id)
        async with conv_lock:
            # Re-read state inside the lock so concurrent 'yes'/STOP/takeover never race
            await db.refresh(conv, attribute_names=["opted_out", "mode", "status", "pending_action_json"])
            await db.refresh(shipment)
            if conv.opted_out or conv.status == "closed_abuse" or conv.mode == "human":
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
                    outcome_code = "action_disabled"
                    refs = ["brand_cfg:allowed_actions"]
                else:
                    reply, outcome_code = await commit_pending_action_to_tms_outcome(
                        self.tms,
                        db,
                        conv,
                        shipment,
                        conv.pending_action_json,
                        lang,
                        support_contact=brand_cfg.support_contact,
                        allow_reattempt_followup=("reattempt" in brand_cfg.allowed_actions),
                    )
                    refs = [f"tms:write:{pending_action}"]
                reply_preview = redact_for_logs(reply, extra_pii)[:200]
                db.add(
                    Message(
                        conversation_id=conv.id,
                        sender="agent",
                        text=reply,
                        redacted_text=redact_for_logs(reply, extra_pii),
                        language=lang,
                        metadata_json={
                            "intent": "confirm_pending",
                            "fast_path": True,
                            "stage_used": "stage0_fast_path",
                            "outcome_code": outcome_code,
                            "validation_reason": None,
                            "grounding_refs": refs,
                            "verbalizer_fallback_reason": None,
                        },
                    )
                )
                await self._log_timeline(
                    db,
                    shipment,
                    "agent_replied",
                    f"AI replied ({lang}): {reply_preview}",
                    actor="ai_agent",
                    details={
                        "conversation_id": conv.id,
                        "intent": "confirm_pending",
                        "outcome_code": outcome_code,
                        "stage_used": "stage0_fast_path",
                        "reply_preview": reply_preview,
                    },
                )
                try:
                    await db.commit()
                except IntegrityError:
                    await db.rollback()
                    return []
                return [reply]

            if (
                not conv.pending_action_json
                and _is_direct_confirmation(text)
                and shipment.resolution_status in {"rescued", "rto"}
            ):
                reply = await build_already_booked_reply(db, conv, shipment, lang)
                reply_preview = redact_for_logs(reply, extra_pii)[:200]
                db.add(
                    Message(
                        conversation_id=conv.id,
                        sender="agent",
                        text=reply,
                        redacted_text=redact_for_logs(reply, extra_pii),
                        language=lang,
                        metadata_json={
                            "intent": "confirm_pending",
                            "fast_path": True,
                            "stage_used": "stage0_already_booked",
                            "outcome_code": "already_booked",
                            "validation_reason": None,
                            "grounding_refs": [f"shipment:status={shipment.resolution_status}"],
                            "verbalizer_fallback_reason": None,
                        },
                    )
                )
                await self._log_timeline(
                    db,
                    shipment,
                    "agent_replied",
                    f"AI replied ({lang}): {reply_preview}",
                    actor="ai_agent",
                    details={
                        "conversation_id": conv.id,
                        "intent": "confirm_pending",
                        "outcome_code": "already_booked",
                        "stage_used": "stage0_already_booked",
                        "reply_preview": reply_preview,
                    },
                )
                try:
                    await db.commit()
                except IntegrityError:
                    await db.rollback()
                    return []
                return [reply]

            masked_input, mask_ctx = mask_for_llm(text, extra_pii=extra_pii)

            history_rows = (
                await db.execute(
                    select(Message)
                    .where(Message.conversation_id == conv.id)
                    .order_by(Message.created_at.asc())
                )
            ).scalars().all()
            recent_history_8 = [
                {"sender": m.sender, "text": m.redacted_text}
                for m in history_rows[-8:]
            ]
            recent_history_4 = [
                {"sender": m.sender, "text": m.redacted_text}
                for m in history_rows[-4:]
            ]
            last_agent_text = next(
                (m.text for m in reversed(history_rows) if m.sender == "agent"),
                None,
            )

            pending_safe = None
            if isinstance(conv.pending_action_json, dict):
                p = conv.pending_action_json
                pending_safe = {
                    "action": p.get("action"),
                    "status": p.get("status"),
                    "ready_to_write": bool(p.get("ready_to_write")),
                    "missing_fields": list(p.get("missing_fields") or []),
                    "last_validation_reason": p.get("last_validation_reason"),
                    "attempt_count": int(p.get("attempt_count") or 0),
                    "has_line1": bool(p.get("line1")),
                    "has_landmark": bool(p.get("landmark")),
                    "has_city": bool(p.get("city")),
                    "has_pincode": bool(p.get("pincode")),
                    "has_date": bool(p.get("date")),
                    "has_slot": bool(p.get("slot")),
                    "date": p.get("date"),
                    "slot": p.get("slot"),
                }

            today_d = today_ist()
            extract_user_prompt = json.dumps(
                {
                    "today_ist": today_d.isoformat(),
                    "today_weekday_ist": today_d.strftime("%a"),
                    "available_slots_today_ist": available_slots_for_date(today_d),
                    "valid_reattempt_dates_ist": [
                        f"{d.isoformat()} ({d.strftime('%a')})" for d in valid_reattempt_dates(today_d)
                    ],
                    "brand": shipment.brand,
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
                    "recent_history": recent_history_8,
                    "latest_customer_message": masked_input,
                },
                ensure_ascii=False,
            )

            # Close implicit SELECT transaction before awaiting external LLM calls (AUD-21)
            if db.in_transaction():
                await db.commit()

            turn_start = time.monotonic()
            try:
                extraction, extract_meta = await self.llm.extract(
                    db,
                    conversation_id=conv.id,
                    system_prompt=EXTRACT_SYSTEM_PROMPT,
                    user_prompt=extract_user_prompt,
                )
            except Exception as exc:
                logger.error("Stage 1 LLM providers failed for conv=%s: %s", conv.id, type(exc).__name__)
                await db.refresh(conv, attribute_names=["opted_out", "mode", "status"])
                if conv.opted_out or conv.mode == "human" or conv.status == "closed_abuse":
                    return []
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
                        metadata_json={
                            "intent": "llm_outage_fallback",
                            "stage_used": "stage1_outage",
                            "outcome_code": "llm_outage_fallback",
                            "validation_reason": None,
                            "grounding_refs": ["policy:outage_escalate"],
                            "verbalizer_fallback_reason": type(exc).__name__,
                        },
                    )
                )
                await self._log_timeline(
                    db,
                    shipment,
                    "llm_outage_escalated",
                    "LLM providers unavailable; sent graceful fallback and escalated to ops desk",
                    actor="system",
                    details={"error": type(exc).__name__},
                )
                await db.commit()
                return [fallback_reply]

            # Re-read opted_out/mode immediately after Stage 1 LLM call (STOP or takeover may have arrived!)
            await db.refresh(conv, attribute_names=["opted_out", "mode", "status", "pending_action_json"])
            if conv.opted_out or conv.mode == "human" or conv.status == "closed_abuse":
                return []

            if extraction.intent == "opt_out":
                return await self._execute_opt_out(db, conv, shipment, lang)

            outcome = await apply_agent_extraction(
                self.tms, db, conv, shipment, brand_cfg, extraction, text, mask_ctx, lang
            )
            tone_ref = f"brand_cfg:tone={brand_cfg.tone}"
            if tone_ref not in outcome.grounding_refs:
                outcome.grounding_refs.append(tone_ref)

            if not outcome.skip_verbalizer and db.in_transaction():
                await db.commit()

            remaining_budget = self.llm.OVERALL_DEADLINE_SECONDS - (time.monotonic() - turn_start)
            reply, stage_used, verbalizer_fallback_reason, verb_meta = await self._run_stage2_verbalize(
                db,
                conv=conv,
                shipment=shipment,
                brand_cfg=brand_cfg,
                outcome=outcome,
                lang=lang,
                masked_input=masked_input,
                recent_history_4=recent_history_4,
                last_agent_text=last_agent_text,
                remaining_budget=remaining_budget,
            )

            # Re-read opted_out/mode after Stage 2 before emitting any reply.
            # Do not bail out on our own close_politely transition set in apply_agent_extraction.
            await db.refresh(conv, attribute_names=["opted_out", "mode", "status"])
            if (
                conv.opted_out
                or conv.mode == "human"
                or (conv.status == "closed_abuse" and outcome.outcome_code != "close_politely")
            ):
                return []

            if reply and violates_no_promise_policy(reply):
                logger.warning("Blocked unsafe promise in final output for conv=%s", conv.id)
                reply = NO_PROMISE_REPLIES.get(lang, NO_PROMISE_REPLIES["en"])
                verbalizer_fallback_reason = verbalizer_fallback_reason or "final_no_promise_guard"

            if reply and _PLACEHOLDER_TOKEN_RE.search(reply):
                logger.warning("Blocked leaked placeholder token in final reply for conv=%s", conv.id)
                reply = placeholder_fallback_reply(lang)
                verbalizer_fallback_reason = verbalizer_fallback_reason or "final_placeholder_guard"

            combined_meta: dict[str, Any] = {
                "intent": extraction.intent,
                "stage_used": stage_used,
                "outcome_code": outcome.outcome_code,
                "validation_reason": outcome.validation_reason,
                "grounding_refs": list(outcome.grounding_refs),
                "verbalizer_fallback_reason": verbalizer_fallback_reason,
                "provider": verb_meta.get("provider") or extract_meta.get("provider"),
                "model": verb_meta.get("model") or extract_meta.get("model"),
                "input_tokens": int(extract_meta.get("input_tokens") or 0) + int(verb_meta.get("input_tokens") or 0),
                "output_tokens": int(extract_meta.get("output_tokens") or 0) + int(verb_meta.get("output_tokens") or 0),
                "cost_inr": round(
                    float(extract_meta.get("cost_inr") or 0.0) + float(verb_meta.get("cost_inr") or 0.0), 5
                ),
                "latency_ms": int(extract_meta.get("latency_ms") or 0) + int(verb_meta.get("latency_ms") or 0),
            }

            replies: list[str] = []
            if reply:
                reply_preview = redact_for_logs(reply, extra_pii)[:200]
                db.add(
                    Message(
                        conversation_id=conv.id,
                        sender="agent",
                        text=reply,
                        redacted_text=redact_for_logs(reply, extra_pii),
                        language=lang,
                        metadata_json=combined_meta,
                    )
                )
                if outcome.confirmation_kind:
                    action_lbl = outcome.confirmation_kind.replace("_", " ")
                    await self._log_timeline(
                        db,
                        shipment,
                        "action_proposed",
                        f"Proposed {action_lbl} ({lang}); awaiting confirmation — {reply_preview}",
                        actor="ai_agent",
                        details={
                            "conversation_id": conv.id,
                            "intent": extraction.intent,
                            "outcome_code": outcome.outcome_code,
                            "confirmation_kind": outcome.confirmation_kind,
                            "stage_used": stage_used,
                            "reply_preview": reply_preview,
                        },
                    )
                else:
                    await self._log_timeline(
                        db,
                        shipment,
                        "agent_replied",
                        f"AI replied ({lang}): {reply_preview}",
                        actor="ai_agent",
                        details={
                            "conversation_id": conv.id,
                            "intent": extraction.intent,
                            "outcome_code": outcome.outcome_code,
                            "stage_used": stage_used,
                            "reply_preview": reply_preview,
                        },
                    )
                replies.append(reply)

            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
                return []
            return replies

    async def _execute_opt_out(
        self, db: AsyncSession, conv: Conversation, shipment: Shipment, lang: str
    ) -> list[str]:
        return await execute_opt_out(self.tms, db, conv, shipment, lang)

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
        return await apply_agent_decision(
            self.tms, db, conv, shipment, brand_cfg, decision, raw_customer_text, mask_ctx, lang
        )

    async def _propose_reattempt(
        self,
        db: AsyncSession,
        conv: Conversation,
        shipment: Shipment,
        extraction: AgentExtraction | AgentDecision,
        raw_customer_text: str,
        lang: str,
    ) -> TurnOutcome:
        return await propose_reattempt(conv, extraction, raw_customer_text, lang)

    async def _propose_address_update(
        self,
        db: AsyncSession,
        conv: Conversation,
        shipment: Shipment,
        extraction: AgentExtraction | AgentDecision,
        raw_customer_text: str,
        mask_ctx: Any,
        lang: str,
    ) -> TurnOutcome:
        return await propose_address_update(
            self.tms, db, conv, shipment, extraction, raw_customer_text, mask_ctx, lang
        )

    async def _commit_pending_action_to_tms(
        self,
        db: AsyncSession,
        conv: Conversation,
        shipment: Shipment,
        pending: dict[str, Any],
        lang: str,
    ) -> str:
        return await commit_pending_action_to_tms(self.tms, db, conv, shipment, pending, lang)
