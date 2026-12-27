from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BrandConfig, Conversation, Message, Shipment, TmsOutbox
from app.services.llm_client import AgentDecision, AgentExtraction
from app.services.ndr_ingestion import log_timeline
from app.services.orchestrator_templates import (
    ABUSE_CLOSE_REPLIES,
    AFFIRMATIVE_CONFIRMATIONS,
    CONFIRMATION_CTAS,
    NO_PROMISE_REPLIES,
    OPT_OUT_REPLIES,
    TurnOutcome,
    already_booked_reply,
    clarify_fallback_reply,
    committed_action_reply,
    confirm_address_reply,
    confirm_address_summary,
    confirm_prepaid_prompt,
    confirm_prepaid_summary,
    confirm_reattempt_reply,
    confirm_reattempt_summary,
    confirm_rto_prompt,
    confirm_rto_summary,
    followup_reattempt_prompt,
    invalid_pincode_reply,
    lookup_faq_snippet,
    missing_address_reply,
    msg_action_disabled,
    offer_reattempt_after_update_prompt,
    pick_date_slot_reply,
    reject_pending_reply,
    slot_passed_reply,
    tms_write_pending_reply,
    tms_write_rejected_reply,
)
from app.services.outbox_effects import apply_tms_write_outcome
from app.services.safety import PLACEHOLDER_TOKEN_RE, normalize_indic_digits
from app.services.state_machine import (
    transition_conversation_status,
    transition_shipment_status,
)
from app.services.tms_client import TMSClient, TMSClientError
from app.services.validators import (
    available_slots_for_date,
    extract_address_parts,
    extract_city_from_text,
    extract_reattempt_parts,
    extract_weekday_date,
    normalize_slot,
    pincode_region_changed,
    today_ist,
    valid_reattempt_dates,
    validate_reattempt_date,
    verify_pincode_serviceability,
)

logger = logging.getLogger("dellivery.orchestrator")

_LANDMARK_PREFIX_RE = re.compile(
    r"^(?:near|landmark|opp\.?|opposite|behind|beside|next\s+to|in\s+front\s+of)\s*[:\-]?\s*",
    re.IGNORECASE,
)
_LANDMARK_SUFFIX_RE = re.compile(
    r"\s*(?:ke\s+paas|ke\s+pas|ke\s+samne|के\s+पास|के\s+सामने|அருகில்|எதிரில்)\s*$",
    re.IGNORECASE,
)
_CONFIRM_MODIFIER_WORDS = {
    "but", "change", "instead", "update", "cancel", "no", "nope", "not", "wait", "actually",
    "except", "only", "morning", "afternoon", "evening", "tomorrow", "today", "parso", "kal",
    "subah", "dopahar", "shaam", "lekin", "par", "magar", "nahi", "nhi", "badal", "pincode",
    "pin", "address", "landmark", "slot", "date", "wrong", "make", "move", "shift",
    "नहीं", "लेकिन", "बदल", "ஆனால்", "வேண்டாம்", "மாற்று",
}

_EXPLICIT_REFUSAL_RE = re.compile(
    r"\b(?:i\s+refuse|refuse\s+(?:this|the|my|your)\s+(?:order|parcel|shipment|package|item|delivery)|"
    r"refusing\s+(?:this|the|my|your)|"
    r"send\s+(?:it|this|the\s+(?:order|parcel|shipment|package|item))\s+back|"
    r"take\s+(?:it|this|the\s+(?:order|parcel|shipment|package|item))\s+back|"
    r"return\s+(?:it|this|the\s+(?:order|parcel|shipment|package|item))|"
    r"cancel\s+(?:it|this|my\s+order|the\s+order|this\s+order|order)|"
    r"never\s+ordered|didn'?t\s+order|did\s+not\s+order|"
    r"(?:don'?t|do\s+not|dont)\s+want\s+(?:(?:this|it|the|your|my|any|damn|bloody|stupid|useless|fucking|that)\s+){0,3}"
    r"(?:order|parcel|shipment|package|item|product|delivery)\b|"
    r"(?:don'?t|do\s+not|dont)\s+want\s+(?:it|this)\b(?!\s+(?:message|messages|msg|call|calls|text|texts))|"
    r"wapas\s+(?:le\s+jao|lej[ao]+|bhej\s*do|bhejo|kar\s*do|karo)|"
    r"(?:return|cancel|radd|refuse)\s+kar\s*(?:do|de|dijiye|dena)|"
    r"(?:order|parcel)\s+(?:nahi|nhi)\s+chahiye|"
    r"(?:nahi|nhi)\s+chahiye\s+(?:ye|yeh)?\s*(?:order|parcel))\b"
    r"|वापस\s*(?:ले\s*जा|भेज)|रद्द\s*(?:कर|कीजिए|करें|करो)|रिटर्न\s*(?:कर|कीजिए|करें|करो)|ऑर्डर\s+नहीं\s+चाहिए|अस्वीकार"
    r"|திருப்பி\s*(?:அனுப்|எடு)|ரத்து\s*செய்|மறுக்கிறேன்|ஆர்டர்\s*வேண்டாம்",
    re.IGNORECASE,
)


def has_explicit_refusal(text: str) -> bool:
    """Detects explicit order refusal/return/cancel phrasing so angry refusals route to RTO."""
    return bool(text and _EXPLICIT_REFUSAL_RE.search(text))


def is_direct_confirmation(text: str) -> bool:
    """
    Matches ONLY pure confirmations (e.g., 'yes', 'haan', 'ok confirm').
    Rejects compound or modifying replies such as 'Yes, but change pincode to 411022'.
    """
    if not text or re.search(r"[0-9\u0966-\u096F\u0BE6-\u0BEF]", text):
        return False
    cleaned = re.sub(r"[.!?,।;:—–\-]+", " ", text.strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return False
    tokens = set(cleaned.split())
    if tokens & _CONFIRM_MODIFIER_WORDS:
        return False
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
    cleaned = cleaned.strip().strip(",.")
    if not cleaned or PLACEHOLDER_TOKEN_RE.search(cleaned):
        return None
    return cleaned


def _clean_city(val: str | None) -> str | None:
    cleaned = clean_field(val)
    if not cleaned:
        return None
    cleaned = re.sub(r"[0-9\u0966-\u096F\u0BE6-\u0BEF]", "", cleaned).strip(" ,.-")
    if len(cleaned) < 2:
        return None
    return cleaned


def _missing_address_fields(
    line1: str | None,
    landmark: str | None,
    pincode: str | None,
    *,
    city: str | None = None,
    city_required: bool = False,
) -> list[str]:
    missing: list[str] = []
    if not line1:
        missing.append("line1")
    if not landmark:
        missing.append("landmark")
    if city_required and not city:
        missing.append("city")
    if not pincode:
        missing.append("pincode")
    return missing


def _collected_address_fields(
    line1: str | None,
    landmark: str | None,
    pincode: str | None,
    *,
    city: str | None = None,
) -> list[str]:
    collected: list[str] = []
    if line1:
        collected.append("line1")
    if landmark:
        collected.append("landmark")
    if city:
        collected.append("city")
    if pincode:
        collected.append("pincode")
    return collected


def _faq_refs(faq_topic: str) -> list[str]:
    return [f"faq:{faq_topic}"] if faq_topic and faq_topic != "none" else []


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
            metadata_json={
                "intent": "opt_out",
                "stage_used": "deterministic_template",
                "outcome_code": "opt_out",
                "validation_reason": None,
                "grounding_refs": ["policy:opt_out"],
                "verbalizer_fallback_reason": None,
            },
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
    extraction: AgentExtraction | AgentDecision,
    raw_customer_text: str,
    lang: str,
    *,
    brand_cfg: BrandConfig | None = None,
    faq_topic: str = "none",
) -> TurnOutcome:
    pending_raw = conv.pending_action_json
    prev: dict[str, Any] = (
        pending_raw
        if isinstance(pending_raw, dict)
        and pending_raw.get("action") == "reattempt"
        and not pending_raw.get("ready_to_write")
        else {}
    )
    prev_attempts = int(prev.get("attempt_count") or 0)

    fb_offset, fb_slot = extract_reattempt_parts(raw_customer_text)
    wk_date = extract_weekday_date(raw_customer_text)
    new_slot = normalize_slot(extraction.slot) or fb_slot
    if wk_date is not None:
        # Deterministic weekday parsing overrides LLM date/offset errors (e.g., Tue booked as Wed)
        day_offset = None
        explicit_date: str | None = wk_date
    else:
        day_offset = extraction.day_offset if extraction.day_offset is not None else fb_offset
        explicit_date = None if day_offset is not None else (extraction.explicit_date or prev.get("date"))
    slot = new_slot or normalize_slot(prev.get("slot"))

    today = today_ist()
    valid_dates = valid_reattempt_dates(today)
    open_today = available_slots_for_date(today)
    faq_snippet = lookup_faq_snippet(faq_topic, lang)
    refs = ["policy:ist_cutoff", *_faq_refs(faq_topic)]

    date_check = validate_reattempt_date(
        day_offset=day_offset,
        explicit_date=explicit_date,
        slot=slot,
    )

    if date_check.reason == "slot_already_passed":
        attempts = prev_attempts + 1
        esc = attempts >= 3
        conv.pending_action_json = {
            "action": "reattempt",
            "status": "collecting_reattempt",
            "date": date_check.date_iso,
            "slot": None,
            "missing_fields": ["date", "slot"],
            "last_validation_reason": "slot_already_passed",
            "attempt_count": attempts,
            "ready_to_write": False,
        }
        if conv.status == "awaiting_confirmation":
            transition_conversation_status(conv, "active")
        return TurnOutcome(
            outcome_code="slot_passed",
            intent="reattempt",
            language=lang,
            reply_fallback=slot_passed_reply(slot, open_today, valid_dates, today, lang),
            verified_facts={
                "slot": slot,
                "open_today": open_today,
                "valid_dates": [d.isoformat() for d in valid_dates],
                "valid_day_numbers": [d.day for d in valid_dates],
                "support_contact": brand_cfg.support_contact if (esc and brand_cfg) else None,
            },
            missing_fields=["date", "slot"],
            validation_reason="slot_already_passed",
            attempt_count=attempts,
            faq_topic=faq_topic,
            faq_snippet=faq_snippet,
            grounding_refs=refs,
            escalate_to_ops=esc,
        )

    if not date_check.valid or not date_check.date_iso or not slot:
        has_valid_date = bool(date_check.valid and date_check.date_iso)
        missing: list[str] = []
        collected: list[str] = []
        if has_valid_date:
            collected.append("date")
        else:
            missing.append("date")
        if slot:
            collected.append("slot")
        else:
            missing.append("slot")

        if date_check.reason == "out_of_window":
            val_reason = "out_of_window"
        elif date_check.reason == "sunday_not_allowed":
            val_reason = "sunday_not_allowed"
        elif not new_slot and day_offset is None and not extraction.explicit_date:
            val_reason = "no_new_slot_extracted"
        else:
            val_reason = None

        progressed = bool((has_valid_date and not prev.get("date")) or (slot and not prev.get("slot")))
        attempts = prev_attempts if (progressed and val_reason is None) else (prev_attempts + 1)
        esc = attempts >= 3
        esc_contact = brand_cfg.support_contact if (esc and brand_cfg) else None

        conv.pending_action_json = {
            "action": "reattempt",
            "status": "collecting_reattempt",
            "date": date_check.date_iso if has_valid_date else None,
            "slot": slot,
            "missing_fields": missing,
            "last_validation_reason": val_reason,
            "attempt_count": attempts,
            "ready_to_write": False,
        }
        if conv.status == "awaiting_confirmation":
            transition_conversation_status(conv, "active")
        return TurnOutcome(
            outcome_code="pick_date_slot",
            intent="reattempt",
            language=lang,
            reply_fallback=pick_date_slot_reply(
                valid_dates,
                lang,
                missing_fields=missing,
                validation_reason=val_reason,
                escalation_contact=esc_contact,
            ),
            verified_facts={
                "valid_dates": [d.isoformat() for d in valid_dates],
                "valid_day_numbers": [d.day for d in valid_dates],
                "has_date": has_valid_date,
                "date": date_check.date_iso if has_valid_date else None,
                "slot": slot,
                "support_contact": esc_contact,
            },
            missing_fields=missing,
            already_collected_fields=collected,
            validation_reason=val_reason,
            attempt_count=attempts,
            faq_topic=faq_topic,
            faq_snippet=faq_snippet,
            grounding_refs=refs,
            escalate_to_ops=esc,
        )

    if date_check.sunday_shifted:
        refs.append("policy:sunday_shift")
    conv.pending_action_json = {
        "action": "reattempt",
        "status": "ready",
        "date": date_check.date_iso,
        "slot": slot,
        "sunday_shifted": date_check.sunday_shifted,
        "missing_fields": [],
        "last_validation_reason": None,
        "attempt_count": 0,
        "ready_to_write": True,
    }
    transition_conversation_status(conv, "awaiting_confirmation")
    return TurnOutcome(
        outcome_code="confirm_reattempt",
        intent="reattempt",
        language=lang,
        reply_fallback=confirm_reattempt_reply(date_check.date_iso, slot, date_check.sunday_shifted, lang),
        verified_facts={
            "date": date_check.date_iso,
            "slot": slot,
            "sunday_shifted": date_check.sunday_shifted,
        },
        faq_topic=faq_topic,
        faq_snippet=faq_snippet,
        grounding_refs=refs,
        confirmation_kind="reattempt",
        confirmation_summary_lines=confirm_reattempt_summary(
            date_check.date_iso, slot, date_check.sunday_shifted, lang
        ),
        confirmation_cta=CONFIRMATION_CTAS[lang],
    )


async def propose_address_update(
    tms: TMSClient,
    db: AsyncSession,
    conv: Conversation,
    shipment: Shipment,
    extraction: AgentExtraction | AgentDecision,
    raw_customer_text: str,
    mask_ctx: Any,
    lang: str,
    *,
    brand_cfg: BrandConfig | None = None,
    faq_topic: str = "none",
) -> TurnOutcome:
    pending_raw = conv.pending_action_json
    prev: dict[str, Any] = (
        pending_raw
        if isinstance(pending_raw, dict) and pending_raw.get("action") == "address_update"
        else {}
    )
    prev_attempts = int(prev.get("attempt_count") or 0)

    fb_line1, fb_landmark, fb_pin = extract_address_parts(raw_customer_text, allow_freeform=True)
    llm_line1 = clean_field(mask_ctx.restore(extraction.address_line1))
    # Do not let a weak freeform fallback clobber an already-saved line1 during a pure pincode correction turn
    if prev.get("status") == "needs_pincode" and prev.get("line1") and llm_line1 is None and fb_pin:
        fb_line1_strict, _, _ = extract_address_parts(raw_customer_text, allow_freeform=False)
        new_line1 = fb_line1_strict
    else:
        new_line1 = llm_line1 or fb_line1
    new_landmark = clean_landmark(mask_ctx.restore(extraction.address_landmark)) or fb_landmark
    raw_pin = fb_pin or clean_field(
        normalize_indic_digits(extraction.address_pincode) if extraction.address_pincode else None
    )
    llm_city = _clean_city(getattr(extraction, "address_city", None))
    fb_city = extract_city_from_text(raw_customer_text)
    new_city = llm_city or fb_city

    # Capture optional delivery slot/date given in the same message as an address update (single write per confirm)
    fu_offset, fu_slot = extract_reattempt_parts(raw_customer_text)
    fu_wk_date = extract_weekday_date(raw_customer_text)
    cand_fu_slot = normalize_slot(extraction.slot) or fu_slot
    followup_reattempt = prev.get("followup_reattempt")
    if cand_fu_slot and (fu_wk_date is not None or extraction.day_offset is not None or fu_offset is not None or extraction.explicit_date):
        fu_check = validate_reattempt_date(
            day_offset=None if fu_wk_date is not None else (extraction.day_offset if extraction.day_offset is not None else fu_offset),
            explicit_date=fu_wk_date if fu_wk_date is not None else extraction.explicit_date,
            slot=cand_fu_slot,
        )
        if fu_check.valid and fu_check.date_iso:
            followup_reattempt = {
                "date": fu_check.date_iso,
                "slot": cand_fu_slot,
                "sunday_shifted": fu_check.sunday_shifted,
            }

    line1 = new_line1 or prev.get("line1")
    landmark = new_landmark or prev.get("landmark")
    city = new_city or prev.get("city")
    pincode = raw_pin or prev.get("pincode")
    faq_snippet = lookup_faq_snippet(faq_topic, lang)
    refs = _faq_refs(faq_topic)

    if raw_pin:
        if db.in_transaction():
            await db.commit()
        pin_res = await verify_pincode_serviceability(tms, conv.tms_api_key, raw_pin)
        status_label = "serviceable" if (pin_res.valid and pin_res.serviceable) else (pin_res.reason or "invalid")
        refs.append(f"tms:pincode_check:{pin_res.pincode}={status_label}")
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
            val_reason = (
                "invalid_pincode_format"
                if pin_res.reason == "invalid_6_digit_format"
                else "unserviceable_pincode"
            )
            attempts = prev_attempts + 1
            esc = attempts >= 3
            esc_contact = brand_cfg.support_contact if (esc and brand_cfg) else None
            missing = _missing_address_fields(line1, landmark, None, city=city)
            collected = _collected_address_fields(line1, landmark, None, city=city)
            conv.pending_action_json = {
                "action": "address_update",
                "line1": line1,
                "landmark": landmark,
                "city": city,
                "pincode": None,
                "followup_reattempt": followup_reattempt,
                "status": "needs_pincode",
                "missing_fields": missing,
                "last_validation_reason": val_reason,
                "attempt_count": attempts,
                "ready_to_write": False,
            }
            if conv.status == "awaiting_confirmation":
                transition_conversation_status(conv, "active")
            return TurnOutcome(
                outcome_code="invalid_pincode",
                intent="address_update",
                language=lang,
                reply_fallback=invalid_pincode_reply(
                    pin_res.pincode, lang, escalation_contact=esc_contact
                ),
                verified_facts={
                    "pincode": pin_res.pincode,
                    "has_line1": bool(line1),
                    "has_landmark": bool(landmark),
                    "support_contact": esc_contact,
                },
                missing_fields=missing,
                already_collected_fields=collected,
                validation_reason=val_reason,
                attempt_count=attempts,
                faq_topic=faq_topic,
                faq_snippet=faq_snippet,
                grounding_refs=refs,
                escalate_to_ops=esc,
            )
        pincode = pin_res.pincode

    city_required = bool(pincode and pincode_region_changed(shipment.address_pincode, pincode))
    if not line1 or not landmark or not pincode or (city_required and not city):
        missing = _missing_address_fields(
            line1, landmark, pincode, city=city, city_required=city_required
        )
        collected = _collected_address_fields(line1, landmark, pincode, city=city)
        progressed = bool(
            (new_line1 and not prev.get("line1"))
            or (new_landmark and not prev.get("landmark"))
            or (new_city and not prev.get("city"))
            or (raw_pin and not prev.get("pincode"))
        )
        missing_reason: str | None
        if not progressed:
            missing_reason = "no_new_slot_extracted"
            attempts = prev_attempts + 1
        elif "pincode" in missing:
            missing_reason = "missing_pincode"
            attempts = prev_attempts
        else:
            missing_reason = None
            attempts = prev_attempts

        esc = attempts >= 3
        esc_contact = brand_cfg.support_contact if (esc and brand_cfg) else None
        conv.pending_action_json = {
            "action": "address_update",
            "line1": line1,
            "landmark": landmark,
            "city": city,
            "pincode": pincode,
            "followup_reattempt": followup_reattempt,
            "status": "needs_pincode" if ("pincode" in missing and (line1 or landmark)) else "collecting_address",
            "missing_fields": missing,
            "last_validation_reason": missing_reason,
            "attempt_count": attempts,
            "ready_to_write": False,
        }
        if conv.status == "awaiting_confirmation":
            transition_conversation_status(conv, "active")
        return TurnOutcome(
            outcome_code="missing_address_fields",
            intent="address_update",
            language=lang,
            reply_fallback=missing_address_reply(
                lang,
                missing_fields=missing,
                validation_reason=missing_reason,
                faq_snippet=faq_snippet,
                escalation_contact=esc_contact,
            ),
            verified_facts={
                "has_line1": bool(line1),
                "has_landmark": bool(landmark),
                "has_pincode": bool(pincode),
                "pincode": pincode,
                "support_contact": esc_contact,
            },
            missing_fields=missing,
            already_collected_fields=collected,
            validation_reason=missing_reason,
            attempt_count=attempts,
            faq_topic=faq_topic,
            faq_snippet=faq_snippet,
            grounding_refs=refs,
            escalate_to_ops=esc,
        )

    effective_city = str(city or shipment.address_city)
    conv.pending_action_json = {
        "action": "address_update",
        "line1": line1,
        "landmark": landmark,
        "city": effective_city,
        "pincode": pincode,
        "followup_reattempt": followup_reattempt,
        "status": "ready",
        "missing_fields": [],
        "last_validation_reason": None,
        "attempt_count": 0,
        "ready_to_write": True,
    }
    transition_conversation_status(conv, "awaiting_confirmation")
    # Stage 2 NEVER receives unmasked address_line1 — only has_verified_address, city, pincode, landmark
    return TurnOutcome(
        outcome_code="confirm_address_update",
        intent="address_update",
        language=lang,
        reply_fallback=confirm_address_reply(str(line1), str(landmark), effective_city, str(pincode), lang),
        verified_facts={
            "has_verified_address": True,
            "city": effective_city,
            "pincode": str(pincode),
            "landmark": str(landmark),
            "has_followup_reattempt": bool(followup_reattempt),
        },
        faq_topic=faq_topic,
        faq_snippet=faq_snippet,
        grounding_refs=refs,
        confirmation_kind="address_update",
        confirmation_summary_lines=confirm_address_summary(
            str(line1), str(landmark), effective_city, str(pincode), lang
        ),
        confirmation_cta=CONFIRMATION_CTAS[lang],
    )


async def build_already_booked_reply(
    db: AsyncSession, conv: Conversation, shipment: Shipment, lang: str
) -> str:
    """Returns a concise already-booked reply using the latest succeeded outbox payload (no duplicate write)."""
    action = shipment.final_action or ("rto" if shipment.resolution_status == "rto" else "reattempt")
    date_iso: str | None = None
    slot: str | None = None
    if action == "reattempt":
        outbox = (
            await db.execute(
                select(TmsOutbox)
                .where(
                    TmsOutbox.tenant_key_hash == conv.tenant_key_hash,
                    TmsOutbox.awb == shipment.awb,
                    TmsOutbox.action_type == "reattempt",
                    TmsOutbox.status == "succeeded",
                )
                .order_by(desc(TmsOutbox.updated_at))
                .limit(1)
            )
        ).scalar_one_or_none()
        payload = outbox.request_payload if (outbox and isinstance(outbox.request_payload, dict)) else {}
        raw_date = payload.get("date")
        raw_slot = payload.get("slot")
        date_iso = str(raw_date) if raw_date else None
        slot = str(raw_slot) if raw_slot else None
    return already_booked_reply(action, shipment.brand, lang, date_iso=date_iso, slot=slot)


async def commit_pending_action_to_tms_outcome(
    tms: TMSClient,
    db: AsyncSession,
    conv: Conversation,
    shipment: Shipment,
    pending: dict[str, Any],
    lang: str,
    *,
    support_contact: str = "support@dellivery.in",
    allow_reattempt_followup: bool = True,
) -> tuple[str, str]:
    action = pending["action"]
    await log_timeline(
        db, shipment, "tms_write_attempted", f"Writing confirmed {action} to TMS", actor="ai_agent"
    )
    await db.commit()

    pay_link = ""
    try:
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
    except TMSClientError as exc:
        is_permanent_4xx = (
            exc.status_code is not None and 400 <= exc.status_code < 500 and exc.status_code != 429
        )
        await log_timeline(
            db,
            shipment,
            "tms_write_failed",
            (
                f"TMS rejected {action} (HTTP {exc.status_code})"
                if is_permanent_4xx
                else f"TMS {action} temporarily unavailable; queued for auto-retry"
            ),
            actor="system",
            details={
                "action": action,
                "status_code": exc.status_code,
                "rejected": is_permanent_4xx,
                "error": str(exc)[:200],
            },
        )
        if is_permanent_4xx:
            conv.pending_action_json = None
            transition_conversation_status(conv, "active")
            return tms_write_rejected_reply(action, support_contact, lang), "tms_write_rejected"
        # Transient outage: keep pending_action_json so repeat confirmation reuses the same Idempotency-Key
        return tms_write_pending_reply(action, lang), "tms_write_pending"

    reply = committed_action_reply(action, pending, shipment.brand, pay_link, lang)
    followup = pending.get("followup_reattempt") if action == "address_update" else None
    apply_tms_write_outcome(
        shipment=shipment,
        conv=conv,
        action_type=action,
        payload=pending,
    )
    if isinstance(followup, dict) and followup.get("date") and followup.get("slot") and allow_reattempt_followup:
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
        reply = f"{reply}\n{followup_reattempt_prompt(str(followup['date']), str(followup['slot']), lang)}"
    elif (
        action in {"address_update", "prepaid"}
        and allow_reattempt_followup
        and shipment.resolution_status != "rescued"
        and not conv.opted_out
    ):
        # Prompt for a re-attempt slot right after address/prepaid update so the NDR reaches rescue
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
        reply = f"{reply}\n{offer_reattempt_after_update_prompt(valid_reattempt_dates(), lang)}"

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
    return reply, "committed_action"


async def commit_pending_action_to_tms(
    tms: TMSClient,
    db: AsyncSession,
    conv: Conversation,
    shipment: Shipment,
    pending: dict[str, Any],
    lang: str,
) -> str:
    reply, _ = await commit_pending_action_to_tms_outcome(
        tms, db, conv, shipment, pending, lang
    )
    return reply


def _pending_clarify_outcome(
    pending: dict[str, Any],
    *,
    intent: str,
    faq_topic: str,
    lang: str,
) -> TurnOutcome:
    """Mid-flow clarify/redirect with zero slots: keeps pending_action intact & reminds only missing fields."""
    action = str(pending.get("action") or "")
    missing = list(pending.get("missing_fields") or [])
    collected: list[str] = []
    facts: dict[str, Any] = {}
    if action == "address_update":
        if not missing:
            missing = _missing_address_fields(
                pending.get("line1"), pending.get("landmark"), pending.get("pincode"), city=pending.get("city")
            )
        collected = _collected_address_fields(
            pending.get("line1"), pending.get("landmark"), pending.get("pincode"), city=pending.get("city")
        )
        facts = {
            "has_line1": bool(pending.get("line1")),
            "has_landmark": bool(pending.get("landmark")),
            "has_city": bool(pending.get("city")),
            "has_pincode": bool(pending.get("pincode")),
        }
    elif action == "reattempt":
        if pending.get("date"):
            collected.append("date")
        elif "date" not in missing:
            missing.append("date")
        if pending.get("slot"):
            collected.append("slot")
        elif "slot" not in missing:
            missing.append("slot")
        facts = {"has_date": bool(pending.get("date")), "has_slot": bool(pending.get("slot"))}
    faq_snippet = lookup_faq_snippet(faq_topic, lang)
    return TurnOutcome(
        outcome_code=intent if intent in {"clarify", "redirect"} else "clarify",
        intent=intent,
        language=lang,
        reply_fallback=clarify_fallback_reply(lang, faq_snippet=faq_snippet, missing_fields=missing),
        verified_facts=facts,
        missing_fields=missing,
        already_collected_fields=collected,
        validation_reason=pending.get("last_validation_reason"),
        attempt_count=int(pending.get("attempt_count") or 0),
        faq_topic=faq_topic,
        faq_snippet=faq_snippet,
        grounding_refs=_faq_refs(faq_topic),
        # Skip Stage 2 on mid-flow clarify turns with no FAQ grounding match so policies are never invented
        skip_verbalizer=(intent != "redirect" and faq_topic == "none"),
    )


async def apply_agent_extraction(
    tms: TMSClient,
    db: AsyncSession,
    conv: Conversation,
    shipment: Shipment,
    brand_cfg: BrandConfig,
    extraction: AgentExtraction,
    raw_customer_text: str,
    mask_ctx: Any,
    lang: str,
) -> TurnOutcome:
    """
    Deterministic validation, state merge, and slot-extraction gating after Stage 1.
    Returns a typed TurnOutcome for Stage 2 verbalization (or deterministic bypass).
    """
    faq_topic = extraction.faq_topic or "none"
    intent = extraction.intent

    # 1. Terminal & safety intents win unconditionally (explicit refusal beats angry tone -> RTO)
    if intent == "close_politely" and has_explicit_refusal(raw_customer_text):
        intent = "rto"

    if intent == "close_politely":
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
        return TurnOutcome(
            outcome_code="close_politely",
            intent=intent,
            language=lang,
            reply_fallback=ABUSE_CLOSE_REPLIES.get(lang, ABUSE_CLOSE_REPLIES["en"]).format(
                contact=brand_cfg.support_contact
            ),
            grounding_refs=["policy:abuse_close"],
            skip_verbalizer=True,
        )

    if intent == "no_promise":
        conv.pending_action_json = None
        await log_timeline(
            db,
            shipment,
            "policy_guard_no_promise",
            "Declined discount/refund request; offered re-attempt or return",
            actor="ai_agent",
        )
        return TurnOutcome(
            outcome_code="no_promise",
            intent=intent,
            language=lang,
            reply_fallback=NO_PROMISE_REPLIES.get(lang, NO_PROMISE_REPLIES["en"]),
            grounding_refs=["policy:no_promise"],
            skip_verbalizer=True,
        )

    if intent == "rto":
        if "rto" not in brand_cfg.allowed_actions:
            return TurnOutcome(
                outcome_code="action_disabled",
                intent=intent,
                language=lang,
                reply_fallback=msg_action_disabled("rto", lang),
                grounding_refs=["brand_cfg:allowed_actions"],
                skip_verbalizer=True,
            )
        conv.pending_action_json = {
            "action": "rto",
            "reason": extraction.rto_reason or "Customer requested cancellation/return",
            "ready_to_write": True,
        }
        transition_conversation_status(conv, "awaiting_confirmation")
        return TurnOutcome(
            outcome_code="confirm_rto",
            intent=intent,
            language=lang,
            reply_fallback=confirm_rto_prompt(shipment.brand, lang),
            verified_facts={"brand": shipment.brand},
            grounding_refs=["brand_cfg:allowed_actions"],
            confirmation_kind="rto",
            confirmation_summary_lines=confirm_rto_summary(shipment.brand, lang),
            confirmation_cta=CONFIRMATION_CTAS[lang],
        )

    if intent == "reject_pending":
        conv.pending_action_json = None
        transition_conversation_status(conv, "active")
        return TurnOutcome(
            outcome_code="reject_pending",
            intent=intent,
            language=lang,
            reply_fallback=reject_pending_reply(lang),
            faq_topic=faq_topic,
            faq_snippet=lookup_faq_snippet(faq_topic, lang),
            grounding_refs=_faq_refs(faq_topic),
        )

    pending = conv.pending_action_json if isinstance(conv.pending_action_json, dict) else None

    # 2. Confirm pending OR premature 'Yes' while not ready_to_write
    if intent == "confirm_pending" and pending:
        if pending.get("ready_to_write"):
            pending_action = str(pending.get("action") or "")
            if pending_action not in brand_cfg.allowed_actions:
                conv.pending_action_json = None
                transition_conversation_status(conv, "active")
                return TurnOutcome(
                    outcome_code="action_disabled",
                    intent=intent,
                    language=lang,
                    reply_fallback=msg_action_disabled(pending_action, lang),
                    grounding_refs=["brand_cfg:allowed_actions"],
                    skip_verbalizer=True,
                )
            receipt, outcome_code = await commit_pending_action_to_tms_outcome(
                tms,
                db,
                conv,
                shipment,
                pending,
                lang,
                support_contact=brand_cfg.support_contact,
                allow_reattempt_followup=("reattempt" in brand_cfg.allowed_actions),
            )
            return TurnOutcome(
                outcome_code=outcome_code,
                intent=intent,
                language=lang,
                reply_fallback=receipt,
                grounding_refs=[f"tms:write:{pending_action}"],
                skip_verbalizer=True,
            )

        # Premature confirmation while partial: DO NOT clear state or commit
        p_action = str(pending.get("action") or "")
        attempts = int(pending.get("attempt_count") or 0) + 1
        esc = attempts >= 3
        esc_contact = brand_cfg.support_contact if esc else None
        if p_action == "address_update":
            p_pin = pending.get("pincode")
            city_req = bool(p_pin and pincode_region_changed(shipment.address_pincode, str(p_pin)))
            missing = _missing_address_fields(
                pending.get("line1"),
                pending.get("landmark"),
                p_pin,
                city=pending.get("city"),
                city_required=city_req,
            )
            collected = _collected_address_fields(
                pending.get("line1"), pending.get("landmark"), p_pin, city=pending.get("city")
            )
            conv.pending_action_json = {
                **pending,
                "missing_fields": missing,
                "last_validation_reason": "not_ready_to_confirm",
                "attempt_count": attempts,
                "ready_to_write": False,
            }
            return TurnOutcome(
                outcome_code="missing_address_fields",
                intent=intent,
                language=lang,
                reply_fallback=missing_address_reply(
                    lang,
                    missing_fields=missing,
                    validation_reason="not_ready_to_confirm",
                    escalation_contact=esc_contact,
                ),
                verified_facts={
                    "has_line1": bool(pending.get("line1")),
                    "has_landmark": bool(pending.get("landmark")),
                    "has_pincode": bool(pending.get("pincode")),
                    "support_contact": esc_contact,
                },
                missing_fields=missing,
                already_collected_fields=collected,
                validation_reason="not_ready_to_confirm",
                attempt_count=attempts,
                escalate_to_ops=esc,
            )
        if p_action == "reattempt":
            missing_r = list(pending.get("missing_fields") or [])
            if not missing_r:
                if not pending.get("date"):
                    missing_r.append("date")
                if not pending.get("slot"):
                    missing_r.append("slot")
            conv.pending_action_json = {
                **pending,
                "missing_fields": missing_r,
                "last_validation_reason": "not_ready_to_confirm",
                "attempt_count": attempts,
                "ready_to_write": False,
            }
            valid_dates = valid_reattempt_dates()
            return TurnOutcome(
                outcome_code="pick_date_slot",
                intent=intent,
                language=lang,
                reply_fallback=pick_date_slot_reply(
                    valid_dates,
                    lang,
                    missing_fields=missing_r,
                    validation_reason="not_ready_to_confirm",
                    escalation_contact=esc_contact,
                ),
                verified_facts={
                    "valid_dates": [d.isoformat() for d in valid_dates],
                    "valid_day_numbers": [d.day for d in valid_dates],
                    "support_contact": esc_contact,
                },
                missing_fields=missing_r,
                validation_reason="not_ready_to_confirm",
                attempt_count=attempts,
                grounding_refs=["policy:ist_cutoff"],
                escalate_to_ops=esc,
            )

    # Second confirmation with no pending action after reattempt/RTO was already committed
    if (
        intent == "confirm_pending"
        and not pending
        and shipment.resolution_status in {"rescued", "rto"}
    ):
        return TurnOutcome(
            outcome_code="already_booked",
            intent=intent,
            language=lang,
            reply_fallback=await build_already_booked_reply(db, conv, shipment, lang),
            grounding_refs=[f"shipment:status={shipment.resolution_status}"],
            skip_verbalizer=True,
        )

    # 3. Explicit intent switches (reattempt / prepaid)
    if intent == "prepaid":
        if "prepaid" not in brand_cfg.allowed_actions:
            return TurnOutcome(
                outcome_code="action_disabled",
                intent=intent,
                language=lang,
                reply_fallback=msg_action_disabled("prepaid", lang),
                grounding_refs=["brand_cfg:allowed_actions"],
                skip_verbalizer=True,
            )
        conv.pending_action_json = {"action": "prepaid", "ready_to_write": True}
        transition_conversation_status(conv, "awaiting_confirmation")
        return TurnOutcome(
            outcome_code="confirm_prepaid",
            intent=intent,
            language=lang,
            reply_fallback=confirm_prepaid_prompt(shipment.cod_amount, lang),
            verified_facts={"cod_amount": shipment.cod_amount},
            grounding_refs=["brand_cfg:allowed_actions"],
            confirmation_kind="prepaid",
            confirmation_summary_lines=confirm_prepaid_summary(shipment.cod_amount, lang),
            confirmation_cta=CONFIRMATION_CTAS[lang],
        )

    # 4. Slot-extraction gating for partial pending states
    pending_action = str(pending.get("action") or "") if pending else ""
    is_partial = bool(pending and not pending.get("ready_to_write"))
    is_addr_pending = is_partial and pending_action == "address_update"
    is_reattempt_pending = is_partial and pending_action == "reattempt"

    fb_line1, fb_landmark, fb_pin = extract_address_parts(
        raw_customer_text,
        allow_freeform=(is_addr_pending or intent == "address_update"),
    )
    has_address_slot = bool(
        clean_field(mask_ctx.restore(extraction.address_line1))
        or fb_line1
        or clean_landmark(mask_ctx.restore(extraction.address_landmark))
        or fb_landmark
        or _clean_city(getattr(extraction, "address_city", None))
        or extract_city_from_text(raw_customer_text)
        or fb_pin
        or clean_field(normalize_indic_digits(extraction.address_pincode) if extraction.address_pincode else None)
    )

    fb_offset, fb_slot = extract_reattempt_parts(raw_customer_text)
    has_reattempt_slot = bool(
        extraction.day_offset is not None
        or extraction.explicit_date
        or fb_offset is not None
        or normalize_slot(extraction.slot)
        or fb_slot
    )

    # Pure mid-flow clarify/redirect with ZERO extracted slots -> preserve pending state intact!
    if is_addr_pending and intent in {"clarify", "redirect"} and not has_address_slot:
        return _pending_clarify_outcome(pending or {}, intent=intent, faq_topic=faq_topic, lang=lang)
    if is_reattempt_pending and intent in {"clarify", "redirect"} and not has_reattempt_slot:
        return _pending_clarify_outcome(pending or {}, intent=intent, faq_topic=faq_topic, lang=lang)

    if intent == "reattempt" or (
        is_reattempt_pending and (has_reattempt_slot or intent == "provide_slot")
    ):
        if "reattempt" not in brand_cfg.allowed_actions:
            return TurnOutcome(
                outcome_code="action_disabled",
                intent=intent,
                language=lang,
                reply_fallback=msg_action_disabled("reattempt", lang),
                grounding_refs=["brand_cfg:allowed_actions"],
                skip_verbalizer=True,
            )
        return await propose_reattempt(
            conv, extraction, raw_customer_text, lang, brand_cfg=brand_cfg, faq_topic=faq_topic
        )

    if intent == "address_update" or (
        is_addr_pending and (has_address_slot or intent == "provide_slot")
    ):
        if "address_update" not in brand_cfg.allowed_actions:
            return TurnOutcome(
                outcome_code="action_disabled",
                intent=intent,
                language=lang,
                reply_fallback=msg_action_disabled("address_update", lang),
                grounding_refs=["brand_cfg:allowed_actions"],
                skip_verbalizer=True,
            )
        return await propose_address_update(
            tms,
            db,
            conv,
            shipment,
            extraction,
            raw_customer_text,
            mask_ctx,
            lang,
            brand_cfg=brand_cfg,
            faq_topic=faq_topic,
        )

    faq_snippet = lookup_faq_snippet(faq_topic, lang)
    return TurnOutcome(
        outcome_code="redirect" if intent == "redirect" else "clarify",
        intent=intent,
        language=lang,
        reply_fallback=clarify_fallback_reply(lang, faq_snippet=faq_snippet),
        faq_topic=faq_topic,
        faq_snippet=faq_snippet,
        grounding_refs=_faq_refs(faq_topic),
        # Skip Stage 2 on clarify turns with no FAQ grounding match so policies are never invented
        skip_verbalizer=(intent != "redirect" and faq_topic == "none"),
    )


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
    """Backward-compatible wrapper around apply_agent_extraction."""
    extraction = AgentExtraction(
        intent=decision.intent,
        language=decision.language,
        day_offset=decision.day_offset,
        explicit_date=decision.explicit_date,
        slot=decision.slot,
        address_line1=decision.address_line1,
        address_landmark=decision.address_landmark,
        address_pincode=decision.address_pincode,
        rto_reason=decision.rto_reason,
    )
    outcome = await apply_agent_extraction(
        tms, db, conv, shipment, brand_cfg, extraction, raw_customer_text, mask_ctx, lang
    )
    if outcome.outcome_code in {"clarify", "redirect", "reject_pending"} and decision.reply_text:
        return mask_ctx.restore(decision.reply_text) or outcome.reply_fallback
    return outcome.reply_fallback
