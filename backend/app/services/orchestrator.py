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

from app.db.models import BrandConfig, Conversation, Message, Shipment, TimelineEvent
from app.services.llm_client import AgentDecision, LLMClient
from app.services.outbox_effects import apply_tms_write_outcome
from app.services.safety import (
    is_opt_out_message,
    mask_for_llm,
    redact_for_logs,
    violates_no_promise_policy,
)
from app.services.tms_client import TMSClient, TMSClientError, hash_api_key
from app.services.validators import (
    detect_language,
    extract_address_parts,
    extract_reattempt_parts,
    normalize_slot,
    today_ist,
    valid_reattempt_dates,
    validate_reattempt_date,
    verify_pincode_serviceability,
)

logger = logging.getLogger("dellivery.orchestrator")

# Fast-path affirmative phrases when awaiting Turn-2 confirmation (saves LLM cost & avoids misparses)
_AFFIRMATIVE_CONFIRMATIONS = {
    "yes", "yes correct", "yeah", "yep", "ok", "okay", "confirm", "confirmed", "correct", "sure",
    "haan", "han", "haan sahi hai", "han sahi hai", "sahi hai", "theek hai", "thik hai", "ji haan", "ji",
    "हाँ", "हाँ सही है", "हां", "हां सही है", "सही है", "ठीक है", "जी हाँ",
    "ஆம்", "ஆம் சரி", "சரி", "ஆமாம்",
}

OPENING_TEMPLATES: dict[str, dict[str, str]] = {
    "CUSTOMER_NOT_REACHABLE": {
        "en": "Hi! We tried delivering your {brand} order ({item}, COD ₹{cod}) via Dellivery, but couldn't reach you. Would you like to reschedule delivery (today–3 days ahead, Mon–Sat: morning/afternoon/evening)? Reply STOP to opt out.",
        "hinglish": "Hi! Aapka {brand} order ({item}, COD ₹{cod}) Dellivery se deliver nahi ho paaya kyunki phone reach nahi hua. Kya hum naya delivery slot book karein (aaj se 3 din tak, Mon–Sat: subah/dopahar/shaam)? Band karne ke liye STOP likhein.",
        "hi": "नमस्ते! आपका {brand} ऑर्डर ({item}, COD ₹{cod}) डिलीवर नहीं हो पाया क्योंकि आपसे संपर्क नहीं हो सका। क्या आप नया डिलीवरी समय चुनना चाहेंगे (आज से 3 दिन के भीतर, सोम–शनि: सुबह/दोपहर/शाम)? संदेश बंद करने के लिए STOP लिखें।",
        "ta": "வணக்கம்! உங்கள் {brand} ஆர்டர் ({item}, COD ₹{cod}) டெலிவரி செய்ய முயற்சித்தோம், ஆனால் தொடர்பு கொள்ள முடியவில்லை. புதிய டெலிவரி நேரத்தைத் தேர்வு செய்யலாமா (இன்று முதல் 3 நாட்களுக்குள், திங்கள்–சனி: காலை/மதியம்/மாலை)? நிறுத்த STOP என அனுப்பவும்.",
    },
    "ADDRESS_ISSUE": {
        "en": "Hi! Our courier couldn't locate your address for your {brand} order ({item}, COD ₹{cod}) ({remark}). Please share your complete address with house/flat number, a nearby landmark, and 6-digit pincode. Reply STOP to opt out.",
        "hinglish": "Hi! Aapke {brand} order ({item}, COD ₹{cod}) ka address locate nahi ho paaya ({remark}). Kripya apna poora address — house/flat number, landmark aur 6-digit pincode — share karein. Band karne ke liye STOP likhein.",
        "hi": "नमस्ते! आपके {brand} ऑर्डर ({item}, COD ₹{cod}) के लिए पता नहीं मिल सका ({remark})। कृपया घर/फ्लैट नंबर, नज़दीकी लैंडमार्क और 6 अंकों का पिनकोड साझा करें। संदेश बंद करने के लिए STOP लिखें।",
        "ta": "வணக்கம்! உங்கள் {brand} ஆர்டருக்கான ({item}, COD ₹{cod}) முகவரியைக் கண்டறிய முடியவில்லை ({remark}). தயவுசெய்து வீடு/பிளாட் எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடைப் பகிரவும். நிறுத்த STOP என அனுப்பவும்.",
    },
    "COD_NOT_READY": {
        "en": "Hi! Delivery of your {brand} order ({item}, COD ₹{cod}) couldn't be completed as cash wasn't ready. Would you like an online UPI/prepaid payment link instead, or a fresh delivery slot? Reply STOP to opt out.",
        "hinglish": "Hi! Aapke {brand} order ({item}, COD ₹{cod}) ke liye cash ready nahi tha. Kya hum aapko online UPI/prepaid payment link bhejein ya naya delivery slot book karein? Band karne ke liye STOP likhein.",
        "hi": "नमस्ते! नकद तैयार न होने के कारण आपका {brand} ऑर्डर ({item}, COD ₹{cod}) डिलीवर नहीं हो सका। क्या आप ऑनलाइन भुगतान (UPI/प्रीपेड) लिंक चाहेंगे या नया डिलीवरी समय? संदेश बंद करने के लिए STOP लिखें।",
        "ta": "வணக்கம்! பணம் தயாராக இல்லாததால் உங்கள் {brand} ஆர்டர் ({item}, COD ₹{cod}) டெலிவரி ஆகவில்லை. ஆன்லைன் UPI/ப்ரீபெய்ட் இணைப்பு வேண்டுமா அல்லது புதிய டெலிவரி நேரம் வேண்டுமா? நிறுத்த STOP என அனுப்பவும்.",
    },
    "FUTURE_DELIVERY_REQUESTED": {
        "en": "Hi! Our courier noted you requested delivery later for your {brand} order ({item}, COD ₹{cod}). Which date (today–3 days ahead, Mon–Sat) and slot (morning/afternoon/evening) works best? Reply STOP to opt out.",
        "hinglish": "Hi! Aapne apne {brand} order ({item}, COD ₹{cod}) ki delivery baad mein karne ko kaha tha. Kaunsa din (aaj se 3 din tak, Mon–Sat) aur slot (subah/dopahar/shaam) theek rahega? Band karne ke liye STOP likhein.",
        "hi": "नमस्ते! आपने अपने {brand} ऑर्डर ({item}, COD ₹{cod}) की डिलीवरी बाद में कराने का अनुरोध किया था। कृपया अगले 3 दिनों (सोम–शनि) में कोई तारीख और समय (सुबह/दोपहर/शाम) बताएं। संदेश बंद करने के लिए STOP लिखें।",
        "ta": "வணக்கம்! உங்கள் {brand} ஆர்டரை ({item}, COD ₹{cod}) பிறகு டெலிவரி செய்யக் கேட்டிருந்தீர்கள். அடுத்த 3 நாட்களுக்குள் (திங்கள்–சனி) எந்த நாளும் நேரமும் (காலை/மதியம்/மாலை) வசதியாக இருக்கும்? நிறுத்த STOP என அனுப்பவும்.",
    },
    "CUSTOMER_REFUSED": {
        "en": "Hi! Our courier reported your {brand} order ({item}, COD ₹{cod}) was refused ({remark}). Would you like us to re-attempt delivery or confirm returning it to {brand}? Reply STOP to opt out.",
        "hinglish": "Hi! Aapka {brand} order ({item}, COD ₹{cod}) door par refuse hua ({remark}). Kya aap iski dobara delivery chahte hain ya hum isse {brand} ko return (cancel) kar dein? Band karne ke liye STOP likhein.",
        "hi": "नमस्ते! आपका {brand} ऑर्डर ({item}, COD ₹{cod}) डिलीवरी के समय अस्वीकार किया गया ({remark})। क्या आप इसकी दोबारा डिलीवरी चाहते हैं या हम इसे {brand} को वापस (रद्द) कर दें? संदेश बंद करने के लिए STOP लिखें।",
        "ta": "வணக்கம்! உங்கள் {brand} ஆர்டர் ({item}, COD ₹{cod}) மறுக்கப்பட்டதாகத் தெரிவிக்கப்பட்டது ({remark}). மீண்டும் டெலிவரி செய்யலாமா அல்லது {brand}-க்கு திருப்பி அனுப்பலாமா? நிறுத்த STOP என அனுப்பவும்.",
    },
}

OPT_OUT_REPLIES = {
    "en": "You have been opted out. You will not receive any further messages about this shipment.",
    "hinglish": "Aapko opt-out kar diya gaya hai. Ab is shipment ke baare mein aapko koi aur message nahi aayega.",
    "hi": "आपको ऑप्ट-आउट कर दिया गया है। अब इस शिपमेंट के बारे में आपको कोई और संदेश नहीं भेजा जाएगा।",
    "ta": "நீங்கள் செய்திகளிலிருந்து நீக்கப்பட்டுவிட்டீர்கள். இந்த ஆர்டர் குறித்து இனி எந்த செய்தியும் அனுப்பப்படாது.",
}

ABUSE_CLOSE_REPLIES = {
    "en": "I'm sorry for the inconvenience. I won't message further — if you need assistance, please reach our support team at {contact}.",
    "hinglish": "Asuvidha ke liye maafi chahte hain. Hum aapko aur pareshan nahi karenge — kisi bhi madad ke liye humari support team {contact} par sampark karein.",
    "hi": "असुविधा के लिए खेद है। हम आपको आगे संदेश नहीं भेजेंगे — किसी भी सहायता के लिए कृपया हमारी सपोर्ट टीम {contact} से संपर्क करें।",
    "ta": "சிரமத்திற்கு வருந்துகிறோம். இனி தொல்லை செய்ய மாட்டோம் — உதவி தேவைப்பட்டால் எங்கள் ஆதரவுக் குழுவை {contact} இல் தொடர்பு கொள்ளவும்.",
}

NO_PROMISE_REPLIES = {
    "en": "I'm sorry, I cannot offer any discounts, refunds, or free delivery adjustments. Would you like to schedule a delivery re-attempt, or should I mark the order for return?",
    "hinglish": "Maafi chahte hain, hum koi discount ya refund offer nahi kar sakte. Kya aap delivery re-attempt karwana chahenge, ya main order return (RTO) mark kar doon?",
    "hi": "क्षमा कीजिए, मैं कोई छूट या रिफंड नहीं दे सकता। क्या आप दोबारा डिलीवरी का समय तय करना चाहेंगे, या ऑर्डर वापस (रिटर्न) कराना चाहेंगे?",
    "ta": "மன்னிக்கவும், என்னால் தள்ளுபடி அல்லது பணத்தைத் திரும்பப் பெறுவதை வழங்க முடியாது. மீண்டும் டெலிவரி செய்யலாமா அல்லது ஆர்டரைத் திருப்பி அனுப்பலாமா?",
}

REMINDER_TEMPLATES = {
    "en": "Friendly reminder: We're waiting for your reply regarding your {brand} order ({item}). Please let us know if you'd like to reschedule, update your address, or cancel. Reply STOP to opt out.",
    "hinglish": "Reminder: Hum aapke {brand} order ({item}) par aapke jawab ka intezaar kar rahe hain. Kripya batayein ki delivery kab karni hai ya cancel karna hai. Band karne ke liye STOP likhein.",
    "hi": "अनुस्मारक: हम आपके {brand} ऑर्डर ({item}) पर आपके उत्तर की प्रतीक्षा कर रहे हैं। कृपया बताएं कि आप डिलीवरी कब चाहते हैं या इसे रद्द करना चाहते हैं। STOP लिखकर बंद करें।",
    "ta": "நினைவூட்டல்: உங்கள் {brand} ஆர்டர் ({item}) குறித்த உங்கள் பதிலுக்காகக் காத்திருக்கிறோம். புதிய டெலிவரி நேரம் அல்லது ரத்து செய்யத் தெரிவிக்கவும். நிறுத்த STOP என அனுப்பவும்.",
}

SYSTEM_PROMPT = """You are Dellivery's multilingual WhatsApp NDR rescue assistant.
STRICT RULES:
1. Mirror the customer's EXACT language & script:
   - 'en' -> English
   - 'hinglish' -> Roman-script Hindi/English mix
   - 'hi' -> Hindi in Devanagari script ONLY
   - 'ta' -> Tamil in Tamil script ONLY
2. NEVER promise, imply, or offer any discount, refund, cashback, or free delivery. If customer asks for a discount or refund -> intent="no_promise", politely decline and offer re-attempt or return.
3. If customer is angry or abusive -> intent="close_politely", stay calm, never argue, apologize briefly, offer support contact.
4. If customer goes off-topic (cricket, phones, weather, jokes) -> intent="redirect", steer briefly back to their delivery.
5. If customer wants to opt out -> intent="opt_out".
6. TWO-STEP CONFIRMATION:
   - If there is NO pending_action yet and customer proposes reattempt/address_update/prepaid/rto, extract structured fields cleanly and ask them to confirm in `reply_text`.
   - If there IS a pending_action awaiting confirmation and customer confirms (yes/correct/haan sahi hai/हाँ सही है/ஆம் சரி) -> intent="confirm_pending".
   - If customer rejects or changes details -> intent="reject_pending" (or the new action intent with updated fields).
   - If there IS a partial pending_action (status="needs_pincode") and customer provides a corrected pincode -> intent="address_update" with `address_pincode` filled.
   - If customer says they never ordered it, don't want it, or asks to cancel/return it (e.g. "I never ordered this. Cancel it.", "return it", "wapas le jao", "रद्द कीजिए", "ரத்து செய்யுங்கள்") -> immediately set intent="rto" so the server asks them to confirm before writing RTO to TMS.
7. ADDRESS EXTRACTION:
- Keep [UNIT_1] tokens unchanged inside `address_line1` (e.g. "[UNIT_1], Shanti Apartments, Sector 21").
  - Put house/flat/plot + building/apartment + street/sector/colony in `address_line1`.
  - Put ONLY the landmark name in `address_landmark` (e.g. "SBI ATM", "Reliance Fresh", "Hanuman temple", "Government school" — omit words like "near", "landmark", "ke paas", "के पास", "அருகில்").
  - Put any pincode digits mentioned (even invalid 5-digit ones like "41102") in `address_pincode` so the server can validate and reject them.
8. Relative dates in IST: today=0, tomorrow/kal/कल/நாளை=1, day after tomorrow/parso/परसों/நாளை மறுநாள்=2. Slots: morning, afternoon, evening.
9. Be concise (1-3 WhatsApp sentences). Never invent order details or tracking info.
10. Never output bracketed tokens like [UNIT_1] or [REDACTED_UNIT] in reply_text."""


def _is_direct_confirmation(text: str) -> bool:
    cleaned = re.sub(r"[.!?,।]+", "", text.strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned in _AFFIRMATIVE_CONFIRMATIONS


_PLACEHOLDER_TOKEN_RE = re.compile(r"\[(?:SAVED_ADDRESS_LINE1|CUSTOMER_PII|REDACTED_[A-Z_]+|UNIT_\d+)\]")
_LANDMARK_PREFIX_RE = re.compile(r"^(?:near|landmark|opp\.?|opposite|behind|beside)\s*[:\-]?\s*", re.IGNORECASE)
_LANDMARK_SUFFIX_RE = re.compile(r"\s*(?:ke\s+paas|ke\s+pas|के\s+पास|அருகில்)\s*$", re.IGNORECASE)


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
        db.add(
            TimelineEvent(
                shipment_id=shipment.id,
                awb=shipment.awb,
                event_type=event_type,
                actor=actor,
                summary=redact_for_logs(
                    summary, [shipment.customer_phone, shipment.customer_name, shipment.address_line1]
                ),
                details_json=details or {},
            )
        )
        await db.flush()

    async def _get_brand_config(self, db: AsyncSession, brand_name: str) -> BrandConfig:
        cfg = (
            await db.execute(select(BrandConfig).where(BrandConfig.brand_name == brand_name))
        ).scalar_one_or_none()
        if cfg:
            return cfg
        return BrandConfig(
            brand_name=brand_name,
            tone="warm_professional",
            allowed_actions=["reattempt", "address_update", "prepaid", "rto"],
            supported_languages=["en", "hinglish", "hi", "ta"],
            support_contact="support@dellivery.in",
        )

    @staticmethod
    def _parse_ndr_fields(ndr: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(ndr, dict) or not ndr.get("awb"):
            raise ValueError("NDR payload missing 'awb'")

        customer = ndr.get("customer")
        if customer is None:
            customer = {}
        elif not isinstance(customer, dict):
            raise ValueError("'customer' must be an object")

        address = ndr.get("address")
        if address is None:
            address = {}
        elif not isinstance(address, dict):
            raise ValueError("'address' must be an object")

        attempted_raw = ndr.get("attempted_at")
        attempted_at: datetime | None = None
        if attempted_raw is not None:
            if not isinstance(attempted_raw, str):
                raise ValueError("'attempted_at' must be an ISO-8601 string")
            attempted_at = datetime.fromisoformat(attempted_raw.replace("Z", "+00:00"))

        raw_attempt = ndr.get("attempt_no")
        attempt_no = 1 if raw_attempt is None else int(raw_attempt)

        raw_cod = ndr.get("cod_amount")
        cod_amount = 0 if raw_cod is None else int(float(raw_cod))

        raw_items = ndr.get("items")
        items = raw_items if isinstance(raw_items, list) else []

        awb = str(ndr["awb"]).strip()
        if not awb:
            raise ValueError("'awb' cannot be empty")

        return {
            "awb": awb,
            "ndr_id": str(ndr.get("ndr_id") or f"NDR-{awb}"),
            "brand": str(ndr.get("brand") or "Dellivery Brand"),
            "reason_code": str(ndr.get("reason_code") or "CUSTOMER_NOT_REACHABLE"),
            "courier_remark": str(ndr["courier_remark"]) if ndr.get("courier_remark") is not None else None,
            "attempt_no": attempt_no,
            "attempted_at": attempted_at,
            "payment_mode": str(ndr.get("payment_mode") or "COD"),
            "cod_amount": cod_amount,
            "customer_name": str(customer.get("name") or "Customer"),
            "customer_phone": str(customer.get("phone") or ""),
            "preferred_language": str(customer["preferred_language"]) if customer.get("preferred_language") else None,
            "address_line1": str(address.get("line1") or ""),
            "address_city": str(address.get("city") or ""),
            "address_pincode": str(address.get("pincode") or ""),
            "items_json": items,
        }

    async def upsert_shipment_from_ndr(
        self, db: AsyncSession, tms_api_key: str, ndr: dict[str, Any]
    ) -> Shipment:
        parsed = self._parse_ndr_fields(ndr)
        tenant_hash = hash_api_key(tms_api_key)
        awb = parsed["awb"]

        existing = (
            await db.execute(
                select(Shipment).where(
                    Shipment.tenant_key_hash == tenant_hash, Shipment.awb == awb
                )
            )
        ).scalar_one_or_none()

        if existing:
            is_new_attempt = (
                parsed["ndr_id"] != existing.ndr_id
                or parsed["attempt_no"] > existing.attempt_no
            )
            if not is_new_attempt:
                return existing

            # A subsequent failed delivery arrived for the same AWB: update and reopen unless opted out (AUD-06)
            existing.ndr_id = parsed["ndr_id"]
            existing.attempt_no = max(existing.attempt_no, parsed["attempt_no"])
            existing.reason_code = parsed["reason_code"]
            existing.courier_remark = parsed["courier_remark"]
            if parsed["attempted_at"] is not None:
                existing.attempted_at = parsed["attempted_at"]
            existing.payment_mode = parsed["payment_mode"]
            existing.cod_amount = parsed["cod_amount"]
            if parsed["address_line1"]:
                existing.address_line1 = parsed["address_line1"]
            if parsed["address_city"]:
                existing.address_city = parsed["address_city"]
            if parsed["address_pincode"]:
                existing.address_pincode = parsed["address_pincode"]
            if parsed["items_json"]:
                existing.items_json = parsed["items_json"]

            any_opted_out = (
                existing.resolution_status == "opted_out"
                or (
                    await db.execute(
                        select(Conversation.id)
                        .where(
                            Conversation.shipment_id == existing.id,
                            Conversation.opted_out.is_(True),
                        )
                        .limit(1)
                    )
                ).scalar_one_or_none()
                is not None
            )

            if any_opted_out:
                existing.resolution_status = "opted_out"
                await self._log_timeline(
                    db,
                    existing,
                    "ndr_received_opted_out",
                    f"New NDR {existing.ndr_id} ({existing.reason_code}, attempt #{existing.attempt_no}) recorded; outreach blocked due to STOP opt-out",
                    actor="system",
                    details={"ndr_id": existing.ndr_id, "reason_code": existing.reason_code, "attempt_no": existing.attempt_no},
                )
            else:
                existing.resolution_status = "active"
                existing.final_action = None
                await self._log_timeline(
                    db,
                    existing,
                    "ndr_reopened",
                    f"Reopened shipment for new NDR {existing.ndr_id} ({existing.reason_code}, attempt #{existing.attempt_no})",
                    actor="system",
                    details={"ndr_id": existing.ndr_id, "reason_code": existing.reason_code, "attempt_no": existing.attempt_no},
                )
            await db.flush()
            return existing

        shipment = Shipment(
            tenant_key_hash=tenant_hash,
            ndr_id=parsed["ndr_id"],
            awb=awb,
            brand=parsed["brand"],
            reason_code=parsed["reason_code"],
            courier_remark=parsed["courier_remark"],
            attempt_no=parsed["attempt_no"],
            attempted_at=parsed["attempted_at"],
            payment_mode=parsed["payment_mode"],
            cod_amount=parsed["cod_amount"],
            customer_name=parsed["customer_name"],
            customer_phone=parsed["customer_phone"],
            preferred_language=parsed["preferred_language"],
            address_line1=parsed["address_line1"],
            address_city=parsed["address_city"],
            address_pincode=parsed["address_pincode"],
            items_json=parsed["items_json"],
            resolution_status="active",
        )
        db.add(shipment)
        await db.flush()
        await self._log_timeline(
            db,
            shipment,
            "ndr_ingested",
            f"Ingested NDR {shipment.ndr_id} ({shipment.reason_code}, attempt #{shipment.attempt_no})",
            actor="system",
            details={"reason_code": shipment.reason_code, "attempt_no": shipment.attempt_no},
        )
        return shipment

    def _resolve_brand_language(self, lang: str, brand_cfg: BrandConfig) -> str:
        allowed = [
            lang_code for lang_code in (brand_cfg.supported_languages or []) if lang_code in {"en", "hinglish", "hi", "ta"}
        ]
        if not allowed or lang in allowed:
            return lang if lang in {"en", "hinglish", "hi", "ta"} else "en"
        return "en" if "en" in allowed else allowed[0]

    def build_opening_message(
        self, shipment: Shipment, brand_cfg: BrandConfig | None = None
    ) -> tuple[str, str]:
        lang = (
            shipment.preferred_language
            if shipment.preferred_language in {"en", "hinglish", "hi", "ta"}
            else "en"
        )
        if brand_cfg is not None:
            lang = self._resolve_brand_language(lang, brand_cfg)
        templates = OPENING_TEMPLATES.get(
            shipment.reason_code, OPENING_TEMPLATES["CUSTOMER_NOT_REACHABLE"]
        )
        tpl = templates.get(lang, templates["en"])
        item_name = shipment.items_json[0]["name"] if shipment.items_json else "order item"

        remark = shipment.courier_remark or "delivery issue"
        if shipment.reason_code == "ADDRESS_ISSUE" and "phone" in remark.lower():
            # Sandbox quirk: some NDRs carry "Phone switched off" even on address issues.
            remark = "address incomplete"

        text = tpl.format(
            brand=shipment.brand,
            item=item_name,
            cod=shipment.cod_amount,
            remark=remark,
        )
        return text, lang

    def _get_start_lock(self, tenant_hash: str, awb: str) -> asyncio.Lock:
        locks: OrderedDict[tuple[str, str], asyncio.Lock] | None = getattr(self, "_start_locks", None)
        if locks is None:
            locks = OrderedDict()
            self._start_locks = locks
        key = (tenant_hash, awb)
        lock = locks.get(key)
        if lock is not None:
            locks.move_to_end(key)
            return lock
        if len(locks) >= 2048:
            for k, lk in list(locks.items()):
                if not lk.locked():
                    locks.pop(k, None)
                    break
        lock = asyncio.Lock()
        locks[key] = lock
        return lock

    def _get_reminder_lock(self, conversation_id: str) -> asyncio.Lock:
        locks: OrderedDict[str, asyncio.Lock] | None = getattr(self, "_reminder_locks", None)
        if locks is None:
            locks = OrderedDict()
            self._reminder_locks = locks
        lock = locks.get(conversation_id)
        if lock is not None:
            locks.move_to_end(conversation_id)
            return lock
        if len(locks) >= 2048:
            for k, lk in list(locks.items()):
                if not lk.locked():
                    locks.pop(k, None)
                    break
        lock = asyncio.Lock()
        locks[conversation_id] = lock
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
                shipment.resolution_status = "opted_out"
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
                    opted_conv.status = "opted_out"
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
            # Another concurrent request is already processing a reminder for this conversation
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
                shipment.resolution_status = "escalated"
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

        # Cap oversized payloads to prevent prompt bloat / DoS while preserving legitimate messages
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
        # Commit inbound customer message immediately so LLM/TMS outages never lose it or hold DB locks (AUD-08, AUD-21)
        await db.commit()

        # 1. Hard Opt-Out & Closed-Abuse Lock: never send automated replies again (AUD-15)
        if conv.opted_out or conv.status == "closed_abuse":
            return []

        # 2. Pre-LLM Deterministic STOP Interceptor (M6)
        if is_opt_out_message(text):
            return await self._execute_opt_out(db, conv, shipment, lang)

        # 3. Human Takeover Mode: pause AI so ops rep replies manually
        if conv.mode == "human":
            return []

        # 4. Fast-Path Turn-2 Confirmation (deterministic + zero LLM latency/cost)
        if (
            conv.pending_action_json
            and conv.pending_action_json.get("ready_to_write")
            and _is_direct_confirmation(text)
        ):
            pending_action = str(conv.pending_action_json.get("action") or "")
            if pending_action not in brand_cfg.allowed_actions:
                conv.pending_action_json = None
                conv.status = "active"
                reply = self._msg_action_disabled(pending_action, lang)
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

        # 5. Mask PII pre-LLM (M6)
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

        try:
            decision, llm_meta = await self.llm.decide(
                db,
                conversation_id=conv.id,
                system_prompt=SYSTEM_PROMPT,
                user_prompt=user_prompt,
            )
        except Exception as exc:
            logger.error("All LLM providers failed for conv=%s: %s", conv.id, exc)
            fallback_reply = {
                "en": f"I'm having trouble connecting right now, so I've flagged your message for our {shipment.brand} delivery support team. An agent will follow up shortly.",
                "hinglish": f"Abhi technical issue aa raha hai, isliye maine aapka message hamari {shipment.brand} support team ko forward kar diya hai. Hamari team jald hi aapse sampark karegi.",
                "hi": f"अभी तकनीकी समस्या आ रही है, इसलिए मैंने आपका संदेश हमारी {shipment.brand} सहायता टीम को भेज दिया है। हमारी टीम जल्द ही आपसे संपर्क करेगी।",
                "ta": f"தற்போது தொழில்நுட்ப சிக்கல் உள்ளது, எனவே உங்கள் செய்தியை எங்கள் {shipment.brand} ஆதரவுக் குழுவுக்கு அனுப்பியுள்ளோம். விரைவில் எங்கள் குழு தொடர்பு கொள்ளும்.",
            }[lang]
            conv.status = "escalated"
            if shipment.resolution_status not in {"rescued", "rto", "opted_out"}:
                shipment.resolution_status = "escalated"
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

        # Post-LLM No-Promise Safety Guard (M6)
        if reply and violates_no_promise_policy(reply):
            logger.warning("Blocked unsafe promise in LLM output for conv=%s", conv.id)
            reply = NO_PROMISE_REPLIES.get(lang, NO_PROMISE_REPLIES["en"])

        if reply and _PLACEHOLDER_TOKEN_RE.search(reply):
            logger.warning("Blocked leaked placeholder token in reply for conv=%s", conv.id)
            reply = {
                "en": "Could you please confirm or share your preferred delivery details so I can update your shipment?",
                "hinglish": "Kripya apni delivery details confirm ya share karein taaki main aapka shipment update kar sakoon.",
                "hi": "कृपया अपनी डिलीवरी की जानकारी पुष्टि या साझा करें ताकि मैं आपका शिपमेंट अपडेट कर सकूँ।",
                "ta": "உங்கள் ஆர்டரைப் புதுப்பிக்க தயவுசெய்து டெலிவரி விவரங்களை உறுதிப்படுத்தவும் அல்லது பகிரவும்.",
            }[lang]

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
        # 1. Persist local opt-out lock FIRST so a TMS outage never allows further outreach/reminders
        conv.opted_out = True
        conv.status = "opted_out"
        conv.pending_action_json = None
        conv.resolved_at = datetime.now(UTC)
        if shipment.resolution_status not in {"rescued", "rto"}:
            shipment.resolution_status = "opted_out"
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

        # 2. Sync opt-out to TMS; if TMS is down, outbox row stays 'failed' for automatic retry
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
            conv.status = "closed_abuse"
            conv.pending_action_json = None
            shipment.resolution_status = "escalated"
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
                    conv.status = "active"
                    return self._msg_action_disabled(pending_action, lang)
                return await self._commit_pending_action_to_tms(
                    db, conv, shipment, conv.pending_action_json, lang
                )

        if decision.intent == "reject_pending":
            conv.pending_action_json = None
            conv.status = "active"
            return mask_ctx.restore(decision.reply_text) or decision.reply_text

        if decision.intent == "reattempt":
            if "reattempt" not in brand_cfg.allowed_actions:
                return self._msg_action_disabled("reattempt", lang)
            return await self._propose_reattempt(db, conv, shipment, decision, raw_customer_text, lang)

        if decision.intent == "address_update" or (
            conv.pending_action_json
            and conv.pending_action_json.get("action") == "address_update"
            and conv.pending_action_json.get("status") == "needs_pincode"
        ):
            if "address_update" not in brand_cfg.allowed_actions:
                return self._msg_action_disabled("address_update", lang)
            return await self._propose_address_update(
                db, conv, shipment, decision, raw_customer_text, mask_ctx, lang
            )

        if decision.intent == "prepaid":
            if "prepaid" not in brand_cfg.allowed_actions:
                return self._msg_action_disabled("prepaid", lang)
            conv.pending_action_json = {"action": "prepaid", "ready_to_write": True}
            conv.status = "awaiting_confirmation"
            return self._confirm_prepaid_prompt(shipment.cod_amount, lang)

        if decision.intent == "rto":
            if "rto" not in brand_cfg.allowed_actions:
                return self._msg_action_disabled("rto", lang)
            conv.pending_action_json = {
                "action": "rto",
                "reason": decision.rto_reason or "Customer requested cancellation/return",
                "ready_to_write": True,
            }
            conv.status = "awaiting_confirmation"
            return self._confirm_rto_prompt(shipment.brand, lang)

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
            dates_str = ", ".join(d.strftime("%a %d %b") for d in valid_reattempt_dates())
            return {
                "en": f"That {slot} slot for today has already passed. Please choose a later slot today or another date ({dates_str} — no Sundays).",
                "hinglish": f"Aaj ka {slot} slot nikal chuka hai. Kripya aaj ka agla slot ya koi aur date ({dates_str} — Sunday nahi) batayein.",
                "hi": f"आज का {slot} समय निकल चुका है। कृपया आज का अगला समय या कोई अन्य तारीख ({dates_str} — रविवार छोड़कर) चुनें।",
                "ta": f"இன்றைய {slot} நேரம் கடந்துவிட்டது. தயவுசெய்து இன்றைய அடுத்த நேரத்தை அல்லது வேறு தேதியை ({dates_str} — ஞாயிறு தவிர) தேர்வு செய்யவும்.",
            }[lang]

        if not date_check.valid or not slot:
            dates_str = ", ".join(d.strftime("%a %d %b") for d in valid_reattempt_dates())
            return {
                "en": f"Please pick a delivery date ({dates_str} — no Sundays) and time slot (morning, afternoon, or evening).",
                "hinglish": f"Kripya delivery date ({dates_str} — Sunday nahi) aur slot (subah, dopahar, ya shaam) batayein.",
                "hi": f"कृपया डिलीवरी की तारीख ({dates_str} — रविवार छोड़कर) और समय (सुबह, दोपहर या शाम) बताएं।",
                "ta": f"தயவுசெய்து டெலிவரி தேதி ({dates_str} — ஞாயிறு தவிர) மற்றும் நேரத்தை (காலை, மதியம் அல்லது மாலை) தேர்வு செய்யவும்.",
            }[lang]

        conv.pending_action_json = {
            "action": "reattempt",
            "date": date_check.date_iso,
            "slot": slot,
            "sunday_shifted": date_check.sunday_shifted,
            "ready_to_write": True,
        }
        conv.status = "awaiting_confirmation"

        sunday_note = ""
        if date_check.sunday_shifted:
            sunday_note = {
                "en": "Note: We don't deliver on Sundays, so I moved it to Monday. ",
                "hinglish": "Note: Sunday delivery nahi hoti, isliye Monday set kiya hai. ",
                "hi": "ध्यान दें: रविवार को डिलीवरी नहीं होती, इसलिए सोमवार चुना गया है। ",
                "ta": "குறிப்பு: ஞாயிற்றுக்கிழமை டெலிவரி இல்லை, எனவே திங்கட்கிழமைக்கு மாற்றப்பட்டுள்ளது. ",
            }[lang]

        return {
            "en": f"{sunday_note}Just to confirm: re-attempt delivery on {date_check.date_iso} ({slot})? Please reply Yes to confirm.",
            "hinglish": f"{sunday_note}Confirm karein: delivery {date_check.date_iso} ({slot}) ko schedule kar doon? Confirm karne ke liye Haan likhein.",
            "hi": f"{sunday_note}कृपया पुष्टि करें: क्या डिलीवरी {date_check.date_iso} ({slot}) के लिए तय कर दूँ? पुष्टि के लिए हाँ लिखें।",
            "ta": f"{sunday_note}உறுதிப்படுத்தவும்: {date_check.date_iso} ({slot}) அன்று டெலிவரி செய்யலாமா? உறுதிப்படுத்த ஆம் என அனுப்பவும்.",
        }[lang]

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

        # Validate pincode FIRST if the customer provided one (catches 5-digit pincodes like 41102 on Turn 1)
        if raw_pin:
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
                return {
                    "en": f"Pincode {pin_res.pincode} is invalid or not serviceable. Please share a valid 6-digit pincode for your address.",
                    "hinglish": f"Pincode {pin_res.pincode} galat ya unserviceable hai. Kripya sahi 6-digit pincode share karein.",
                    "hi": f"पिनकोड {pin_res.pincode} अमान्य या अनुपलब्ध है। कृपया सही 6 अंकों का पिनकोड बताएं।",
                    "ta": f"பின்கோடு {pin_res.pincode} தவறானது அல்லது சேவைக்கு உட்படாதது. தயவுசெய்து சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
                }[lang]
            pincode = pin_res.pincode

        if not line1 or not landmark or not pincode:
            conv.pending_action_json = {
                "action": "address_update",
                "line1": line1,
                "landmark": landmark,
                "pincode": pincode,
                "ready_to_write": False,
            }
            return {
                "en": "Please share your complete address including house/flat number, a nearby landmark, and a valid 6-digit pincode.",
                "hinglish": "Kripya poora address — house/flat number, landmark aur 6-digit pincode — share karein.",
                "hi": "कृपया पूरा पता — घर/फ्लैट नंबर, नज़दीकी लैंडमार्क और 6 अंकों का पिनकोड — साझा करें।",
                "ta": "தயவுசெய்து வீடு/பிளாட் எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடை முழுமையாகப் பகிரவும்.",
            }[lang]

        conv.pending_action_json = {
            "action": "address_update",
            "line1": line1,
            "landmark": landmark,
            "city": shipment.address_city,
            "pincode": pincode,
            "ready_to_write": True,
        }
        conv.status = "awaiting_confirmation"
        return {
            "en": f"Please confirm your updated address: {line1}, near {landmark}, {shipment.address_city} - {pincode}. Reply Yes to confirm.",
            "hinglish": f"Kripya naya address confirm karein: {line1}, {landmark} ke paas, {shipment.address_city} - {pincode}. Confirm karne ke liye Haan likhein.",
            "hi": f"कृपया नया पता पुष्टि करें: {line1}, {landmark} के पास, {shipment.address_city} - {pincode}। पुष्टि के लिए हाँ लिखें।",
            "ta": f"புதிய முகவரியை உறுதிப்படுத்தவும்: {line1}, {landmark} அருகில், {shipment.address_city} - {pincode}. உறுதிப்படுத்த ஆம் என அனுப்பவும்.",
        }[lang]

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

        if action == "reattempt":
            outbox = await self.tms.schedule_reattempt(
                db, conv.tms_api_key, shipment.awb, date_iso=pending["date"], slot=pending["slot"]
            )
            shipment.resolution_status = "rescued"
            shipment.final_action = "reattempt"
            reply = {
                "en": f"Done! Your delivery is rescheduled for {pending['date']} ({pending['slot']}).",
                "hinglish": f"Done! Aapki delivery {pending['date']} ({pending['slot']}) ke liye schedule ho gayi hai.",
                "hi": f"धन्यवाद! आपकी डिलीवरी {pending['date']} ({pending['slot']}) के लिए तय कर दी गई है।",
                "ta": f"நன்றி! உங்கள் டெலிவரி {pending['date']} ({pending['slot']}) அன்று மறுஅட்டவணை செய்யப்பட்டுள்ளது.",
            }[lang]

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
            shipment.address_line1 = pending["line1"]
            shipment.address_pincode = pending["pincode"]
            shipment.resolution_status = "rescued"
            shipment.final_action = "address_update"
            reply = {
                "en": f"Done! Your address has been updated (pincode {pending['pincode']}) for the next delivery attempt.",
                "hinglish": f"Done! Aapka naya address (pincode {pending['pincode']}) update ho gaya hai.",
                "hi": f"धन्यवाद! आपका नया पता (पिनकोड {pending['pincode']}) अपडेट कर दिया गया है।",
                "ta": f"நன்றி! உங்கள் புதிய முகவரி (பின்கோடு {pending['pincode']}) புதுப்பிக்கப்பட்டது.",
            }[lang]

        elif action == "prepaid":
            outbox = await self.tms.switch_to_prepaid(db, conv.tms_api_key, shipment.awb)
            shipment.payment_mode = "PREPAID"
            shipment.resolution_status = "rescued"
            shipment.final_action = "prepaid"
            pay_link = (outbox.response_payload or {}).get("payment_link") or ""
            link_suffix = f" Link: {pay_link}" if pay_link else ""
            reply = {
                "en": f"Done! Your order is switched to prepaid and the payment link has been triggered.{link_suffix}",
                "hinglish": f"Done! Aapka order prepaid kar diya gaya hai aur online payment link bhej diya gaya hai.{link_suffix}",
                "hi": f"धन्यवाद! आपका ऑर्डर प्रीपेड में बदल दिया गया है और ऑनलाइन भुगतान लिंक भेज दिया गया है।{link_suffix}",
                "ta": f"நன்றி! உங்கள் ஆர்டர் ப்ரீபெய்டாக மாற்றப்பட்டு ஆன்லைன் கட்டண இணைப்பு அனுப்பப்பட்டுள்ளது.{link_suffix}",
            }[lang]

        elif action == "rto":
            outbox = await self.tms.confirm_rto(
                db, conv.tms_api_key, shipment.awb, reason=pending.get("reason", "Customer refused")
            )
            shipment.resolution_status = "rto"
            shipment.final_action = "rto"
            reply = {
                "en": f"Understood. Your order has been marked for return to {shipment.brand}.",
                "hinglish": f"Theek hai, aapka order {shipment.brand} ko return (cancel) mark kar diya gaya hai.",
                "hi": f"ठीक है, आपका ऑर्डर {shipment.brand} को वापस (रिटर्न) करने के लिए दर्ज कर दिया गया है।",
                "ta": f"புரிந்தது. உங்கள் ஆர்டர் {shipment.brand}-க்கு திருப்பி அனுப்பப்படுவதாகப் பதிவு செய்யப்பட்டது.",
            }[lang]
        else:
            raise ValueError(f"Unsupported pending action: {action}")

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

    @staticmethod
    def _confirm_prepaid_prompt(cod_amount: int, lang: str) -> str:
        return {
            "en": f"Shall I switch your ₹{cod_amount} COD order to prepaid and send you the online payment link? Reply Yes to confirm.",
            "hinglish": f"Kya main aapka ₹{cod_amount} COD order prepaid karke online payment link bhej doon? Confirm karne ke liye Haan likhein.",
            "hi": f"क्या मैं आपके ₹{cod_amount} COD ऑर्डर को प्रीपेड में बदलकर ऑनलाइन भुगतान लिंक भेज दूँ? पुष्टि के लिए हाँ लिखें।",
            "ta": f"உங்கள் ₹{cod_amount} COD ஆர்டரை ஆன்லைன் ப்ரீபெய்டாக மாற்றி கட்டண இணைப்பை அனுப்பலாமா? உறுதிப்படுத்த ஆம் என அனுப்பவும்.",
        }[lang]

    @staticmethod
    def _confirm_rto_prompt(brand: str, lang: str) -> str:
        return {
            "en": f"Just to confirm: should I cancel this delivery and return the shipment to {brand}? Reply Yes to confirm.",
            "hinglish": f"Confirm karein: kya main is order ko cancel karke {brand} ko return mark kar doon? Confirm karne ke liye Haan likhein.",
            "hi": f"कृपया पुष्टि करें: क्या मैं इस ऑर्डर को रद्द करके {brand} को वापस भेज दूँ? पुष्टि के लिए हाँ लिखें।",
            "ta": f"உறுதிப்படுத்தவும்: இந்த ஆர்டரை ரத்து செய்து {brand}-க்கு திருப்பி அனுப்பலாமா? உறுதிப்படுத்த ஆம் என அனுப்பவும்.",
        }[lang]

    @staticmethod
    def _msg_action_disabled(action: str, lang: str) -> str:
        messages: dict[str, dict[str, str]] = {
            "prepaid": {
                "en": "Online prepaid switching isn't enabled for this brand. Would you like to reschedule the COD delivery instead?",
                "hinglish": "Is brand ke liye online prepaid switch available nahi hai. Kya aap COD delivery reschedule karna chahenge?",
                "hi": "इस ब्रांड के लिए ऑनलाइन प्रीपेड विकल्प उपलब्ध नहीं है। क्या आप COD डिलीवरी का नया समय चुनना चाहेंगे?",
                "ta": "இந்த பிராண்டிற்கு ஆன்லைன் ப்ரீபெய்ட் வசதி இல்லை. COD டெலிவரி நேரத்தை மாற்றலாமா?",
            },
            "reattempt": {
                "en": "Automated re-attempt scheduling isn't enabled for this brand. Please contact support or let us know if you'd like another available option.",
                "hinglish": "Is brand ke liye automated re-attempt scheduling enabled nahi hai. Kripya support se sampark karein ya koi aur available option batayein.",
                "hi": "इस ब्रांड के लिए स्वचालित री-अटेम्प्ट शेड्यूलिंग उपलब्ध नहीं है। कृपया सपोर्ट से संपर्क करें या कोई अन्य उपलब्ध विकल्प बताएं।",
                "ta": "இந்த பிராண்டிற்கு தானியங்கி மறுடெலிவரி திட்டமிடல் இல்லை. தயவுசெய்து ஆதரவுக் குழுவைத் தொடர்பு கொள்ளவும் அல்லது வேறு விருப்பத்தைத் தெரிவிக்கவும்.",
            },
            "address_update": {
                "en": "Automated address updates aren't enabled for this brand. Would you like to reschedule delivery to the current address or contact support?",
                "hinglish": "Is brand ke liye automated address update enabled nahi hai. Kya aap current address par re-attempt karna chahenge ya support se sampark karenge?",
                "hi": "इस ब्रांड के लिए स्वचालित पता अपडेट उपलब्ध नहीं है। क्या आप मौजूदा पते पर दोबारा डिलीवरी चाहते हैं या सपोर्ट से संपर्क करेंगे?",
                "ta": "இந்த பிராண்டிற்கு தானியங்கி முகவரி புதுப்பிப்பு இல்லை. தற்போதைய முகவரியில் மீண்டும் டெலிவரி செய்யலாமா அல்லது ஆதரவுக் குழுவைத் தொடர்பு கொள்ளலாமா?",
            },
            "rto": {
                "en": "Automated return confirmation isn't enabled for this brand. Please contact support so our team can assist you.",
                "hinglish": "Is brand ke liye automated return confirmation enabled nahi hai. Kripya support se sampark karein taaki humari team madad kar sake.",
                "hi": "इस ब्रांड के लिए स्वचालित रिटर्न पुष्टि उपलब्ध नहीं है। कृपया सपोर्ट से संपर्क करें ताकि हमारी टीम आपकी सहायता कर सके।",
                "ta": "இந்த பிராண்டிற்கு தானியங்கி திருப்பி அனுப்பும் உறுதிப்படுத்தல் இல்லை. எங்கள் குழு உதவுவதற்கு ஆதரவுக் குழுவைத் தொடர்பு கொள்ளவும்.",
            },
        }
        group = messages.get(action, messages["prepaid"])
        return group.get(lang, group["en"])