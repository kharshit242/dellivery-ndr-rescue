from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BrandConfig, Conversation, Message, Shipment
from app.services.llm_client import AgentDecision
from app.services.ndr_ingestion import log_timeline
from app.services.orchestrator_templates import (
    ABUSE_CLOSE_REPLIES,
    AFFIRMATIVE_CONFIRMATIONS,
    NO_PROMISE_REPLIES,
    OPT_OUT_REPLIES,
    committed_action_reply,
    confirm_address_reply,
    confirm_prepaid_prompt,
    confirm_reattempt_reply,
    confirm_rto_prompt,
    invalid_pincode_reply,
    missing_address_reply,
    msg_action_disabled,
    pick_date_slot_reply,
    slot_passed_reply,
)
from app.services.outbox_effects import apply_tms_write_outcome
from app.services.state_machine import (
    transition_conversation_status,
    transition_shipment_status,
)
from app.services.tms_client import TMSClient, TMSClientError
from app.services.validators import (
    available_slots_for_date,
    extract_address_parts,
    extract_reattempt_parts,
    normalize_slot,
    today_ist,
    valid_reattempt_dates,
    validate_reattempt_date,
    verify_pincode_serviceability,
)

logger = logging.getLogger("dellivery.orchestrator")

PLACEHOLDER_TOKEN_RE = re.compile(r"\[(?:SAVED_ADDRESS_LINE1|CUSTOMER_PII|REDACTED_[A-Z_]+|UNIT_\d+)\]")
_LANDMARK_PREFIX_RE = re.compile(r"^(?:near|landmark|opp\.?|opposite|behind|beside)\s*[:\-]?\s*", re.IGNORECASE)
_LANDMARK_SUFFIX_RE = re.compile(r"\s*(?:ke\s+paas|ke\s+pas|के\s+पास|அருகில்)\s*$", re.IGNORECASE)


def is_direct_confirmation(text: str) -> bool:
    cleaned = re.sub(r"[.!?,।]+", "", text.strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned in AFFIRMATIVE_CONFIRMATIONS


def clean_field(val: str | None) -> str | None:
    if not val:
        return None
    cleaned = val.strip().strip(",.")
    if not cleaned or PLACEHOLDER_TOKEN_RE.search(cleaned):
        return None
    return cleaned


def clean_landmark(val: str | None) -> str | None:
    cleaned = clean_field(val)
    if not cleaned:
        return None
    cleaned = _LANDMARK_PREFIX_RE.sub("", cleaned)
    cleaned = _LANDMARK_SUFFIX_RE.sub("", cleaned)
    return cleaned.strip().strip(",.") or None


async def execute_opt_out(
    tms: TMSClient,
    db: AsyncSession,
    conv: Conversation,
    shipment: Shipment,
    lang: str,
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
    await log_timeline(
        db,
        shipment,
        "opted_out",
        "Customer opted out via STOP; local opt-out locked immediately",
        actor="ai_agent",
        details={"conversation_id": conv.id},
    )
    await db.commit()

    try:
        outbox = await tms.opt_out_shipment(db, conv.tms_api_key, shipment.awb)
        await log_timeline(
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
        await log_timeline(
            db,
            shipment,
            "tms_write_failed",
            "TMS opt-out temporarily unavailable; customer locked locally and queued for auto-retry",
            actor="system",
            details={"action": "opt_out", "error": str(exc)[:200]},
        )
        await db.commit()

    return [reply]


async def propose_reattempt(
    conv: Conversation,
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


async def propose_address_update(
    tms: TMSClient,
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
    new_line1 = clean_field(mask_ctx.restore(decision.address_line1)) or fb_line1
    new_landmark = clean_landmark(mask_ctx.restore(decision.address_landmark)) or fb_landmark
    raw_pin = fb_pin or clean_field(decision.address_pincode)

    line1 = new_line1 or prev.get("line1")
    landmark = new_landmark or prev.get("landmark")
    pincode = raw_pin or prev.get("pincode")

    if raw_pin:
        if db.in_transaction():
            await db.commit()
        pin_res = await verify_pincode_serviceability(tms, conv.tms_api_key, raw_pin)
        await log_timeline(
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


async def commit_pending_action_to_tms(
    tms: TMSClient,
    db: AsyncSession,
    conv: Conversation,
    shipment: Shipment,
    pending: dict[str, Any],
    lang: str,
) -> str:
    action = pending["action"]
    await log_timeline(
        db, shipment, "tms_write_attempted", f"Writing confirmed {action} to TMS", actor="ai_agent"
    )
    await db.commit()

    pay_link = ""
    if action == "reattempt":
        outbox = await tms.schedule_reattempt(
            db, conv.tms_api_key, shipment.awb, date_iso=pending["date"], slot=pending["slot"]
        )
    elif action == "address_update":
        outbox = await tms.update_address(
            db,
            conv.tms_api_key,
            shipment.awb,
            line1=pending["line1"],
            landmark=pending["landmark"],
            city=pending["city"],
            pincode=pending["pincode"],
        )
    elif action == "prepaid":
        outbox = await tms.switch_to_prepaid(db, conv.tms_api_key, shipment.awb)
        pay_link = str((outbox.response_payload or {}).get("payment_link") or "")
    elif action == "rto":
        outbox = await tms.confirm_rto(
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
    await log_timeline(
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


async def apply_agent_decision(
    tms: TMSClient,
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
        await log_timeline(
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
        await log_timeline(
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
            return await commit_pending_action_to_tms(
                tms, db, conv, shipment, conv.pending_action_json, lang
            )

    if decision.intent == "reject_pending":
        conv.pending_action_json = None
        transition_conversation_status(conv, "active")
        return mask_ctx.restore(decision.reply_text) or decision.reply_text

    if decision.intent == "reattempt":
        if "reattempt" not in brand_cfg.allowed_actions:
            return msg_action_disabled("reattempt", lang)
        return await propose_reattempt(conv, decision, raw_customer_text, lang)

    if decision.intent == "address_update" or (
        conv.pending_action_json
        and conv.pending_action_json.get("action") == "address_update"
        and conv.pending_action_json.get("status") == "needs_pincode"
    ):
        if "address_update" not in brand_cfg.allowed_actions:
            return msg_action_disabled("address_update", lang)
        return await propose_address_update(
            tms, db, conv, shipment, decision, raw_customer_text, mask_ctx, lang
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
