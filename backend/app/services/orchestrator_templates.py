from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.db.models import BrandConfig, Shipment

# Fast-path pure affirmative phrases when awaiting Turn-2 confirmation (saves LLM cost & avoids misparses)
AFFIRMATIVE_CONFIRMATIONS = {
    "yes", "yes correct", "yeah", "yep", "ok", "okay", "ok confirm", "confirm", "confirmed", "correct", "sure",
    "haan", "han", "haan sahi hai", "han sahi hai", "sahi hai", "theek hai", "thik hai", "ji haan", "ji",
    "हाँ", "हाँ सही है", "हां", "हां सही है", "सही है", "ठीक है", "जी हाँ",
    "ஆம்", "ஆம் சரி", "சரி", "ஆமாம்",
}

TONE_STYLE_GUIDES: dict[str, str] = {
    "warm_professional": "Polite, composed, and reassuring; clear respectful phrasing without slang.",
    "warm_friendly": "Kind, approachable, and upbeat; welcoming phrasing with gentle warmth.",
    "friendly_casual": "Light, conversational, and relaxed; simple everyday words and short natural sentences.",
    "concise_direct": "Brief, crisp, and straight to the point; zero filler words or extra pleasantries.",
    "formal_premium": "Courteous, refined, and elevated; polished service language suited for luxury brands.",
    "helpful_empathetic": "Understanding, patient, and supportive; briefly acknowledge inconvenience before guiding the next step.",
}

CONFIRMATION_CTAS: dict[str, str] = {
    "en": "Reply YES to confirm.",
    "hinglish": "Confirm karne ke liye Haan likhein.",
    "hi": "पुष्टि के लिए हाँ लिखें।",
    "ta": "உறுதிப்படுத்த ஆம் என அனுப்பவும்.",
}

LOCALIZED_NEAR: dict[str, str] = {
    "en": "near {landmark}",
    "hinglish": "{landmark} ke paas",
    "hi": "{landmark} के पास",
    "ta": "{landmark} அருகில்",
}

LOCALIZED_SLOTS: dict[str, dict[str, str]] = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}

LOCALIZED_WEEKDAYS: dict[str, tuple[str, ...]] = {
    "en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
    "hinglish": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
    "hi": ("सोम", "मंगल", "बुध", "गुरु", "शुक्र", "शनि", "रवि"),
    "ta": ("திங்கள்", "செவ்வாய்", "புதன்", "வியாழன்", "வெள்ளி", "சனி", "ஞாயிறு"),
}

LOCALIZED_MONTHS: dict[str, tuple[str, ...]] = {
    "en": ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
    "hinglish": ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
    "hi": (
        "जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून",
        "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर",
    ),
    "ta": (
        "ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்",
        "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்", "நவம்பர்", "டிசம்பர்",
    ),
}

GROUNDING_BUNDLE: dict[str, dict[str, str]] = {
    "address_fee": {
        "en": "There is no extra charge for updating your delivery address within a serviceable pincode.",
        "hinglish": "Serviceable pincode mein delivery address update karne ka koi extra charge nahi hai.",
        "hi": "सेवा योग्य पिनकोड के भीतर डिलीवरी पता अपडेट करने का कोई अतिरिक्त शुल्क नहीं है।",
        "ta": "சேவைக்கு உட்பட்ட பின்கோடுக்குள் டெலிவரி முகவரியைப் புதுப்பிக்க கூடுதல் கட்டணம் இல்லை.",
    },
    "courier_call": {
        "en": "Our delivery partner usually calls before arriving in your chosen slot. Please keep your phone reachable.",
        "hinglish": "Delivery partner aapke chune hue slot par aane se pehle aamtaur par call karte hain. Kripya phone reachable rakhein.",
        "hi": "हमारे डिलीवरी पार्टनर आमतौर पर आपके चुने गए समय से पहले कॉल करते हैं। कृपया अपना फ़ोन चालू रखें।",
        "ta": "நீங்கள் தேர்ந்தெடுத்த நேரத்தில் வரும் முன் டெலிவரி கூட்டாளர் பொதுவாக அழைப்பார். தயவுசெய்து தொலைபேசியைத் தொடர்பில் வைத்திருக்கவும்.",
    },
    "delivery_window": {
        "en": "Re-attempts run Monday to Saturday (no Sundays), from today up to 3 days ahead in morning (before 12 PM), afternoon (before 4 PM), or evening (before 8 PM) IST slots.",
        "hinglish": "Re-attempt Monday se Saturday (Sunday band) tak, aaj se 3 din ke andar morning (12 PM tak), afternoon (4 PM tak), ya evening (8 PM tak) IST slots mein hota hai.",
        "hi": "दोबारा डिलीवरी सोमवार से शनिवार (रविवार छोड़कर), आज से 3 दिनों के भीतर सुबह (12 PM से पहले), दोपहर (4 PM से पहले), या शाम (8 PM से पहले) IST में होती है।",
        "ta": "மறுடெலிவரி திங்கள் முதல் சனி வரை (ஞாயிறு தவிர), இன்று முதல் 3 நாட்களுக்குள் காலை (12 PM முன்), மதியம் (4 PM முன்), அல்லது மாலை (8 PM முன்) IST நேரங்களில் நடைபெறும்.",
    },
    "payment_options": {
        "en": "You can pay cash on delivery during re-attempt, or switch to prepaid via an online UPI/card payment link after confirming.",
        "hinglish": "Aap delivery par cash (COD) de sakte hain, ya confirm karne ke baad online UPI/card payment link se prepaid kar sakte hain.",
        "hi": "आप डिलीवरी पर नकद (COD) दे सकते हैं, या पुष्टि के बाद ऑनलाइन UPI/कार्ड भुगतान लिंक से प्रीपेड कर सकते हैं।",
        "ta": "டெலிவரியின் போது பணமாக (COD) செலுத்தலாம், அல்லது உறுதிப்படுத்திய பிறகு ஆன்லைன் UPI/கார்டு இணைப்பு மூலம் ப்ரீபெய்டாக மாற்றலாம்.",
    },
}


@dataclass
class TurnOutcome:
    """Typed deterministic result emitted between Stage 1 (Extract) and Stage 2 (Verbalize)."""

    outcome_code: str
    intent: str
    language: str
    reply_fallback: str
    verified_facts: dict[str, Any] = field(default_factory=dict)
    missing_fields: list[str] = field(default_factory=list)
    already_collected_fields: list[str] = field(default_factory=list)
    validation_reason: str | None = None
    attempt_count: int = 0
    faq_topic: str = "none"
    faq_snippet: str | None = None
    grounding_refs: list[str] = field(default_factory=list)
    skip_verbalizer: bool = False
    confirmation_kind: str | None = None  # "reattempt" | "address_update" | "prepaid" | "rto"
    confirmation_summary_lines: list[str] = field(default_factory=list)
    confirmation_cta: str | None = None
    escalate_to_ops: bool = False


def format_short_date(d: date, lang: str = "en") -> str:
    """Formats a date using localized weekday and month names for en/hinglish/hi/ta."""
    key = lang if lang in LOCALIZED_WEEKDAYS else "en"
    wd = LOCALIZED_WEEKDAYS[key][d.weekday()]
    mo = LOCALIZED_MONTHS[key][d.month - 1]
    return f"{wd}, {d.day} {mo}"


def format_date_with_weekday(date_iso: str, lang: str = "en") -> str:
    """Formats '2026-12-29' with localized weekday and month so customers catch wrong-day bookings immediately."""
    try:
        d = date.fromisoformat((date_iso or "").strip()[:10])
        return format_short_date(d, lang)
    except ValueError:
        return date_iso


def lookup_faq_snippet(faq_topic: str | None, lang: str) -> str | None:
    if not faq_topic or faq_topic == "none":
        return None
    entry = GROUNDING_BUNDLE.get(faq_topic)
    if not entry:
        return None
    return entry.get(lang, entry["en"])


def assemble_confirmation_reply(intro: str, summary_lines: list[str], cta: str) -> str:
    parts = [intro.strip()]
    parts.extend(line.strip() for line in summary_lines if line.strip())
    parts.append(cta.strip())
    return "\n".join(parts)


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

_TONE_GUIDE_BLOCK = "\n".join(f"  - {name}: {guide}" for name, guide in TONE_STYLE_GUIDES.items())

SYSTEM_PROMPT = """You are Dellivery's multilingual WhatsApp NDR rescue assistant.
STRICT RULES:
1. Mirror the customer's EXACT language & script:
   - 'en' -> English
   - 'hinglish' -> Roman-script Hindi/English mix
   - 'hi' -> Hindi in Devanagari script ONLY
   - 'ta' -> Tamil in Tamil script ONLY
2. NEVER promise, imply, or offer any discount, refund, cashback, or free delivery. If customer asks for a discount or refund -> intent="no_promise", politely decline and offer re-attempt or return.
3. If customer is purely angry or abusive with NO explicit refusal/return/cancel request -> intent="close_politely", stay calm, never argue, apologize briefly, offer support contact. If they angrily refuse the order or demand to cancel/return/send it back -> explicit refusal beats tone, so set intent="rto".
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

EXTRACT_SYSTEM_PROMPT = """You are Stage 1 (strict JSON extractor ONLY) for Dellivery's multilingual WhatsApp NDR rescue system. Do NOT generate reply text.
RULES:
1. Detect `language`: 'en' (English), 'hinglish' (Roman Hindi/English mix), 'hi' (Devanagari Hindi), 'ta' (Tamil script).
2. Choose `intent`:
   - "opt_out": customer wants messages stopped/unsubscribed.
   - "close_politely": purely angry, frustrated, or abusive customer with NO explicit refusal/return/cancel request. Explicit refusal or return/cancel request beats angry tone -> MUST use "rto".
   - "no_promise": customer asks for discount, refund, cashback, waiver, or free delivery.
   - "rto": customer refuses, never ordered, or wants order cancelled/returned — even when angry or abusive (e.g. "I never ordered this. Cancel it.", "I don't want your damn parcel, take it back!", "Fuck off, I refuse this order, send it back", "wapas le jao", "रद्द कीजिए", "ரத்து செய்யுங்கள்").
   - "prepaid": customer wants online UPI/prepaid payment link.
   - "reattempt": customer wants a delivery re-attempt (or changes date/slot).
   - "address_update": customer wants to update address (or provides address/pincode for a new update).
   - "provide_slot": customer is supplying requested missing slot(s) (line1/landmark/pincode or date/slot) for an active partial `pending_action` without switching actions.
   - "confirm_pending": customer confirms the pending action (including premature "yes" when `ready_to_write` is false).
   - "reject_pending": customer explicitly cancels/rejects the pending proposal without proposing a replacement.
   - "redirect": off-topic chat (cricket, weather, jokes).
   - "clarify": questions, FAQs, vague acknowledgements, or ambiguous replies without a new action.
3. Choose `faq_topic`:
   - "address_fee": asks if changing address costs extra / charges / fees.
   - "courier_call": asks if delivery partner will call before arriving.
   - "delivery_window": asks about delivery days, Sundays, IST cutoffs, or time slots.
   - "payment_options": asks about COD vs online UPI/prepaid options.
   - "none": no FAQ question present.
   On MIXED turns (e.g., "Near SBI ATM — any extra charge for changing address?"), extract BOTH the slot (`address_landmark="SBI ATM"`) AND `faq_topic="address_fee"`.
4. ADDRESS EXTRACTION:
   - Keep [UNIT_1], [UNIT_2] tokens unchanged inside `address_line1` (e.g., "[UNIT_1], [UNIT_2], Sector 21").
   - Put house/flat/plot/building/apartment + street/sector/colony in `address_line1`.
   - Put ONLY the landmark name in `address_landmark` (omit "near", "opp", "opposite", "landmark", "ke paas", "के पास", "அருகில்").
   - Put the city name in `address_city` whenever mentioned (e.g., "Pune", "Mumbai", "Bengaluru").
   - Put ANY pincode digits mentioned (even invalid 5-digit ones like "41102" or Indic digits) into `address_pincode`.
   - Never extract FAQ questions or complaints into `address_line1` or `address_landmark`.
5. REATTEMPT EXTRACTION (IST):
   - today/aaj/आज/இன்று=0, tomorrow/kal/कल/நாளை=1, day after/parso/परसों/நாளை மறுநாள்=2.
   - `explicit_date`: YYYY-MM-DD only when customer gave an explicit calendar date or weekday name (always cross-check weekday labels in `valid_reattempt_dates_ist`).
   - `slot`: "morning", "afternoon", or "evening".
   - If the customer gives BOTH an address update AND a preferred delivery date/slot in one message, keep `intent="address_update"` AND populate `day_offset`/`explicit_date`/`slot` so the slot is carried over.
6. Never invent fields not stated in `latest_customer_message`. Leave unmentioned fields null."""

VERBALIZE_SYSTEM_PROMPT = f"""You are Stage 2 (grounded WhatsApp reply writer) for Dellivery's multilingual NDR rescue assistant.
STRICT GROUNDING RULES:
1. Mirror `language` EXACTLY:
   - 'en' -> English only (no Devanagari or Tamil)
   - 'hinglish' -> Natural Roman-script Hindi grammar throughout (no Devanagari or Tamil). Every sentence — including the opening apology or lead-in — MUST be written in Roman Hindi/Hinglish (e.g., "Maafi chahte hain", "Kripya neeche apna address check karein"). NEVER open with a pure English sentence like "Sincere apologies for the inconvenience." or "Please review your details below."
   - 'hi' -> Hindi in Devanagari script ONLY
   - 'ta' -> Tamil in Tamil script ONLY
2. Match `brand_tone` using its style guide:
{_TONE_GUIDE_BLOCK}
3. NEVER invent order details, dates, pincodes, fees, tracking numbers, or policies outside `verified_facts`, `faq_snippet`, and `grounding_refs`.
4. NEVER ask again for fields listed in `already_collected_fields`. Ask ONLY for fields listed in `missing_fields`.
5. CONFIRMATION TURNS (when `confirmation_kind` is non-null):
   - Write ONLY a single warm/tone-matched lead-in sentence (maximum 15 words).
   - Do NOT repeat verified dates, slots, addresses, landmarks, pincodes, amounts, or any CTA like "Reply YES", "Haan likhein", "हाँ लिखें", or "ஆம் என". Python appends the exact verified summary block and confirmation CTA directly below your lead-in.
   - Do NOT claim or imply the action is already scheduled, booked, updated, confirmed, or completed! (Use pending/review phrasing such as "Please double-check your details below:" or "Once you confirm, we'll schedule this:").
6. CLARIFY / MIXED TURNS (when `faq_snippet` is present):
   - Directly answer the customer's actual wording in `latest_customer_message` using `faq_snippet`.
   - If `missing_fields` is non-empty, end by briefly asking ONLY for those still-missing field(s).
7. VALIDATION HINTS:
   - If `validation_reason` is provided, explain the exact issue clearly so the customer can fix it.
   - If `escalation_offered` is true, gently mention they can also reach support/human ops for assistance.
8. SAFETY & TOKENS:
   - NEVER promise, imply, or offer any discount, refund, cashback, waiver, or free delivery.
   - NEVER output bracketed placeholder or redaction tokens like [UNIT_1], [REDACTED], [REDACTED_PHONE], or [CUSTOMER_PII].
9. Keep non-confirmation replies concise (1-3 WhatsApp sentences)."""


def resolve_brand_language(lang: str, brand_cfg: BrandConfig) -> str:
    allowed = [
        code for code in (brand_cfg.supported_languages or []) if code in {"en", "hinglish", "hi", "ta"}
    ]
    # Never treat an empty DB language list as "all allowed" (AUD-18)
    if not allowed:
        return "en"
    if lang in allowed:
        return lang
    return "en" if "en" in allowed else allowed[0]


def _format_opener_remark(reason_code: str, raw_remark: str | None, lang: str) -> str:
    """Drops contradictory or wrong-script English remarks inside openers."""
    cleaned = (raw_remark or "").strip()
    low = cleaned.lower()
    is_phone_remark = any(k in low for k in ("phone", "switched off", "no answer", "not reachable", "unreachable"))
    is_addr_remark = "address" in low

    if reason_code == "ADDRESS_ISSUE":
        if not cleaned or is_phone_remark or (lang in {"hi", "ta"} and cleaned.isascii()):
            return {
                "en": "address incomplete",
                "hinglish": "address incomplete",
                "hi": "पता अधूरा है",
                "ta": "முகவரி முழுமையற்றது",
            }[lang]
        return cleaned

    if reason_code == "CUSTOMER_REFUSED":
        if not cleaned or is_phone_remark or is_addr_remark or (lang in {"hi", "ta"} and cleaned.isascii()):
            return ""
        return cleaned

    return cleaned or "delivery issue"


def build_opening_message(
    shipment: Shipment, brand_cfg: BrandConfig | None = None
) -> tuple[str, str]:
    lang = (
        shipment.preferred_language
        if shipment.preferred_language in {"en", "hinglish", "hi", "ta"}
        else "en"
    )
    if brand_cfg is not None:
        lang = resolve_brand_language(lang, brand_cfg)
    templates = OPENING_TEMPLATES.get(
        shipment.reason_code, OPENING_TEMPLATES["CUSTOMER_NOT_REACHABLE"]
    )
    tpl = templates.get(lang, templates["en"])
    item_name = shipment.items_json[0]["name"] if shipment.items_json else "order item"

    remark = _format_opener_remark(shipment.reason_code, shipment.courier_remark, lang)
    if not remark:
        tpl = tpl.replace(" ({remark})", "")

    text = tpl.format(
        brand=shipment.brand,
        item=item_name,
        cod=shipment.cod_amount,
        remark=remark,
    )
    return text, lang


def llm_outage_fallback_reply(brand: str, lang: str) -> str:
    return {
        "en": f"I'm having trouble connecting right now, so I've flagged your message for our {brand} delivery support team. An agent will follow up shortly.",
        "hinglish": f"Abhi technical issue aa raha hai, isliye maine aapka message hamari {brand} support team ko forward kar diya hai. Hamari team jald hi aapse sampark karegi.",
        "hi": f"अभी तकनीकी समस्या आ रही है, इसलिए मैंने आपका संदेश हमारी {brand} सहायता टीम को भेज दिया है। हमारी टीम जल्द ही आपसे संपर्क करेगी।",
        "ta": f"தற்போது தொழில்நுட்ப சிக்கல் உள்ளது, எனவே உங்கள் செய்தியை எங்கள் {brand} ஆதரவுக் குழுவுக்கு அனுப்பியுள்ளோம். விரைவில் எங்கள் குழு தொடர்பு கொள்ளும்.",
    }[lang]


def placeholder_fallback_reply(lang: str) -> str:
    return {
        "en": "Could you please confirm or share your preferred delivery details so I can update your shipment?",
        "hinglish": "Kripya apni delivery details confirm ya share karein taaki main aapka shipment update kar sakoon.",
        "hi": "कृपया अपनी डिलीवरी की जानकारी पुष्टि या साझा करें ताकि मैं आपका शिपमेंट अपडेट कर सकूँ।",
        "ta": "உங்கள் ஆர்டரைப் புதுப்பிக்க தயவுசெய்து டெலிவரி விவரங்களை உறுதிப்படுத்தவும் அல்லது பகிரவும்.",
    }[lang]


def slot_passed_reply(
    slot: str | None, open_today: list[str], valid_dates: list[date], today: date, lang: str
) -> str:
    future_dates = [d for d in valid_dates if d > today]
    dates_str = ", ".join(format_short_date(d, lang) for d in (future_dates or valid_dates))
    if open_today:
        slot_labels = LOCALIZED_SLOTS[lang]
        open_str = ", ".join(slot_labels.get(s, s) for s in open_today)
        return {
            "en": f"That {slot} slot for today has already passed. Still open today: {open_str} — or pick another date ({dates_str}, no Sundays).",
            "hinglish": f"Aaj ka {slot} slot nikal chuka hai. Aaj available slots: {open_str} — ya koi aur date ({dates_str}, Sunday nahi) batayein.",
            "hi": f"आज का {slot_labels.get(slot or '', slot or '')} समय निकल चुका है। आज उपलब्ध समय: {open_str} — या कोई अन्य तारीख ({dates_str}, रविवार छोड़कर) चुनें।",
            "ta": f"இன்றைய {slot_labels.get(slot or '', slot or '')} நேரம் கடந்துவிட்டது. இன்று உள்ள நேரங்கள்: {open_str} — அல்லது வேறு தேதியை ({dates_str}, ஞாயிறு தவிர) தேர்வு செய்யவும்.",
        }[lang]
    return {
        "en": f"All delivery slots for today have closed. Please choose another date ({dates_str} — no Sundays) and slot (morning, afternoon, or evening).",
        "hinglish": f"Aaj ke saare delivery slots band ho chuke hain. Kripya koi aur date ({dates_str} — Sunday nahi) aur slot (subah, dopahar, ya shaam) batayein.",
        "hi": f"आज के सभी डिलीवरी समय समाप्त हो चुके हैं। कृपया कोई अन्य तारीख ({dates_str} — रविवार छोड़कर) और समय (सुबह, दोपहर या शाम) चुनें।",
        "ta": f"இன்றைய அனைத்து டெலிவரி நேரங்களும் முடிந்துவிட்டன. தயவுசெய்து வேறு தேதியை ({dates_str} — ஞாயிறு தவிர) மற்றும் நேரத்தை (காலை, மதியம் அல்லது மாலை) தேர்வு செய்யவும்.",
    }[lang]


def pick_date_slot_reply(
    valid_dates: list[date],
    lang: str,
    *,
    missing_fields: list[str] | None = None,
    validation_reason: str | None = None,
    escalation_contact: str | None = None,
) -> str:
    dates_str = ", ".join(format_short_date(d, lang) for d in valid_dates)
    prefix = ""
    if validation_reason == "out_of_window":
        prefix = {
            "en": "That date is outside our delivery window. ",
            "hinglish": "Woh date hamari delivery window ke bahar hai. ",
            "hi": "वह तारीख हमारी डिलीवरी समय-सीमा से बाहर है। ",
            "ta": "அந்த தேதி எங்கள் டெலிவரி காலக்கெடுவுக்கு வெளியே உள்ளது. ",
        }[lang]
    elif validation_reason == "sunday_not_allowed":
        prefix = {
            "en": "We don't deliver on Sundays. ",
            "hinglish": "Sunday ko delivery nahi hoti hai. ",
            "hi": "रविवार को डिलीवरी नहीं होती है। ",
            "ta": "ஞாயிற்றுக்கிழமை டெலிவரி இல்லை. ",
        }[lang]
    elif validation_reason == "not_ready_to_confirm":
        prefix = {
            "en": "I don't have enough details to confirm yet. ",
            "hinglish": "Abhi confirm karne ke liye poori detail nahi mili hai. ",
            "hi": "अभी पुष्टि करने के लिए पूरी जानकारी नहीं मिली है। ",
            "ta": "இன்னும் உறுதிப்படுத்த முழு விவரங்கள் கிடைக்கவில்லை. ",
        }[lang]

    if missing_fields == ["slot"]:
        body = {
            "en": "Please pick a delivery time slot (morning, afternoon, or evening).",
            "hinglish": "Kripya delivery time slot (subah, dopahar, ya shaam) batayein.",
            "hi": "कृपया डिलीवरी का समय (सुबह, दोपहर या शाम) बताएं।",
            "ta": "தயவுசெய்து டெலிவரி நேரத்தை (காலை, மதியம் அல்லது மாலை) தேர்வு செய்யவும்.",
        }[lang]
    else:
        body = {
            "en": f"Please pick a delivery date ({dates_str} — no Sundays) and time slot (morning, afternoon, or evening).",
            "hinglish": f"Kripya delivery date ({dates_str} — Sunday nahi) aur slot (subah, dopahar, ya shaam) batayein.",
            "hi": f"कृपया डिलीवरी की तारीख ({dates_str} — रविवार छोड़कर) और समय (सुबह, दोपहर या शाम) बताएं।",
            "ta": f"தயவுசெய்து டெலிவரி தேதி ({dates_str} — ஞாயிறு தவிர) மற்றும் நேரத்தை (காலை, மதியம் அல்லது மாலை) தேர்வு செய்யவும்.",
        }[lang]

    esc_suffix = _escalation_suffix(escalation_contact, lang) if escalation_contact else ""
    return f"{prefix}{body}{esc_suffix}"


def _escalation_suffix(contact: str, lang: str) -> str:
    return {
        "en": f" If you prefer, our support team can assist you at {contact}.",
        "hinglish": f" Agar chahein to hamari support team {contact} par madad kar sakti hai.",
        "hi": f" यदि आप चाहें तो हमारी सपोर्ट टीम {contact} पर आपकी मदद कर सकती है।",
        "ta": f" விருப்பப்பட்டால் எங்கள் ஆதரவுக் குழு {contact} இல் உதவும்.",
    }[lang]


def confirm_reattempt_summary(date_iso: str, slot: str, sunday_shifted: bool, lang: str) -> list[str]:
    slot_label = LOCALIZED_SLOTS.get(lang, LOCALIZED_SLOTS["en"]).get(slot, slot)
    lines: list[str] = []
    if sunday_shifted:
        lines.append({
            "en": "Note: We don't deliver on Sundays, so I moved it to Monday.",
            "hinglish": "Note: Sunday delivery nahi hoti, isliye Monday set kiya hai.",
            "hi": "ध्यान दें: रविवार को डिलीवरी नहीं होती, इसलिए सोमवार चुना गया है।",
            "ta": "குறிப்பு: ஞாயிற்றுக்கிழமை டெலிவரி இல்லை, எனவே திங்கட்கிழமைக்கு மாற்றப்பட்டுள்ளது.",
        }[lang])
    lines.append(f"{format_date_with_weekday(date_iso, lang)} ({slot_label})")
    return lines


def confirm_reattempt_intro(lang: str) -> str:
    return {
        "en": "Please double-check your proposed delivery slot below:",
        "hinglish": "Kripya apna naya delivery slot neeche check karein:",
        "hi": "कृपया नीचे दिया गया डिलीवरी समय जांचें:",
        "ta": "கீழே உள்ள டெலிவரி நேரத்தைச் சரிபார்க்கவும்:",
    }[lang]


def confirm_reattempt_reply(date_iso: str, slot: str, sunday_shifted: bool, lang: str) -> str:
    return assemble_confirmation_reply(
        confirm_reattempt_intro(lang),
        confirm_reattempt_summary(date_iso, slot, sunday_shifted, lang),
        CONFIRMATION_CTAS[lang],
    )


def invalid_pincode_reply(pincode: str, lang: str, *, escalation_contact: str | None = None) -> str:
    base = {
        "en": f"Pincode {pincode} is invalid or not serviceable. Please share a valid 6-digit pincode for your address.",
        "hinglish": f"Pincode {pincode} galat ya unserviceable hai. Kripya sahi 6-digit pincode share karein.",
        "hi": f"पिनकोड {pincode} अमान्य या अनुपलब्ध है। कृपया सही 6 अंकों का पिनकोड बताएं।",
        "ta": f"பின்கோடு {pincode} தவறானது அல்லது சேவைக்கு உட்படாதது. தயவுசெய்து சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
    }[lang]
    return base + (_escalation_suffix(escalation_contact, lang) if escalation_contact else "")


_FIELD_LABELS: dict[str, dict[str, str]] = {
    "en": {
        "line1": "house/flat number",
        "landmark": "nearby landmark",
        "city": "city",
        "pincode": "valid 6-digit pincode",
        "date": "delivery date",
        "slot": "time slot (morning/afternoon/evening)",
    },
    "hinglish": {
        "line1": "house/flat number",
        "landmark": "landmark",
        "city": "city/shahar",
        "pincode": "sahi 6-digit pincode",
        "date": "delivery date",
        "slot": "time slot (subah/dopahar/shaam)",
    },
    "hi": {
        "line1": "घर/फ्लैट नंबर",
        "landmark": "नज़दीकी लैंडमार्क",
        "city": "शहर",
        "pincode": "6 अंकों का पिनकोड",
        "date": "डिलीवरी की तारीख",
        "slot": "समय (सुबह/दोपहर/शाम)",
    },
    "ta": {
        "line1": "வீடு/பிளாட் எண்",
        "landmark": "அருகிலுள்ள அடையாளம்",
        "city": "நகரம்",
        "pincode": "6 இலக்க பின்கோடு",
        "date": "டெலிவரி தேதி",
        "slot": "நேரம் (காலை/மதியம்/மாலை)",
    },
}


def missing_address_reply(
    lang: str,
    *,
    missing_fields: list[str] | None = None,
    validation_reason: str | None = None,
    faq_snippet: str | None = None,
    escalation_contact: str | None = None,
) -> str:
    fields = missing_fields or ["line1", "landmark", "pincode"]
    labels = _FIELD_LABELS.get(lang, _FIELD_LABELS["en"])
    joined = ", ".join(labels.get(f, f) for f in fields)
    prefix = f"{faq_snippet} " if faq_snippet else ""
    if validation_reason == "not_ready_to_confirm":
        prefix += {
            "en": "Before confirming, I still need: ",
            "hinglish": "Confirm karne se pehle mujhe abhi chahiye: ",
            "hi": "पुष्टि करने से पहले कृपया अभी यह भी बताएं: ",
            "ta": "உறுதிப்படுத்தும் முன் இன்னும் தேவைப்படுவது: ",
        }[lang]
        body = {
            "en": f"{joined}.",
            "hinglish": f"{joined}.",
            "hi": f"{joined}।",
            "ta": f"{joined}.",
        }[lang]
    elif set(fields) == {"line1", "landmark", "pincode"}:
        body = {
            "en": "Please share your complete address including house/flat number, a nearby landmark, and a valid 6-digit pincode.",
            "hinglish": "Kripya poora address — house/flat number, landmark aur 6-digit pincode — share karein.",
            "hi": "कृपया पूरा पता — घर/फ्लैट नंबर, नज़दीकी लैंडमार्क और 6 अंकों का पिनकोड — साझा करें।",
            "ta": "தயவுசெய்து வீடு/பிளாட் எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடை முழுமையாகப் பகிரவும்.",
        }[lang]
    else:
        body = {
            "en": f"Thanks! To complete your address update, please share your {joined}.",
            "hinglish": f"Shukriya! Address update poora karne ke liye kripya apna {joined} share karein.",
            "hi": f"धन्यवाद! पता अपडेट पूरा करने के लिए कृपया अपना {joined} बताएं।",
            "ta": f"நன்றி! முகவரி புதுப்பிப்பை முடிக்க தயவுசெய்து {joined} பகிரவும்.",
        }[lang]
    esc_suffix = _escalation_suffix(escalation_contact, lang) if escalation_contact else ""
    return f"{prefix}{body}{esc_suffix}"


def confirm_address_summary(line1: str, landmark: str, city: str, pincode: str, lang: str) -> list[str]:
    near_part = LOCALIZED_NEAR.get(lang, LOCALIZED_NEAR["en"]).format(landmark=landmark)
    return [f"{line1} • {near_part} • {city} - {pincode}"]


def confirm_address_intro(lang: str) -> str:
    return {
        "en": "Please confirm your updated delivery address below:",
        "hinglish": "Kripya neeche diya gaya naya address check karein:",
        "hi": "कृपया नीचे दिया गया नया पता जांचें:",
        "ta": "கீழே உள்ள புதிய முகவரியைச் சரிபார்க்கவும்:",
    }[lang]


def confirm_address_reply(line1: str, landmark: str, city: str, pincode: str, lang: str) -> str:
    return assemble_confirmation_reply(
        confirm_address_intro(lang),
        confirm_address_summary(line1, landmark, city, pincode, lang),
        CONFIRMATION_CTAS[lang],
    )


def confirm_prepaid_summary(cod_amount: int, lang: str) -> list[str]:
    return [{
        "en": f"Switch COD ₹{cod_amount} order to online prepaid payment link",
        "hinglish": f"COD ₹{cod_amount} order ko online prepaid payment link par switch karein",
        "hi": f"₹{cod_amount} COD ऑर्डर को ऑनलाइन प्रीपेड भुगतान लिंक में बदलें",
        "ta": f"₹{cod_amount} COD ஆர்டரை ஆன்லைன் ப்ரீபெய்ட் கட்டண இணைப்பாக மாற்றுக",
    }[lang]]


def confirm_prepaid_intro(lang: str) -> str:
    return {
        "en": "Please confirm switching your payment method below:",
        "hinglish": "Kripya payment option change neeche check karein:",
        "hi": "कृपया भुगतान विकल्प बदलने की जानकारी जांचें:",
        "ta": "கட்டண முறை மாற்றத்தைக் கீழே சரிபார்க்கவும்:",
    }[lang]


def confirm_prepaid_prompt(cod_amount: int, lang: str) -> str:
    return assemble_confirmation_reply(
        confirm_prepaid_intro(lang),
        confirm_prepaid_summary(cod_amount, lang),
        CONFIRMATION_CTAS[lang],
    )


def confirm_rto_summary(brand: str, lang: str) -> list[str]:
    return [{
        "en": f"Cancel delivery and return shipment to {brand}",
        "hinglish": f"Delivery cancel karke {brand} ko return (RTO) mark karein",
        "hi": f"डिलीवरी रद्द करके {brand} को वापस (रिटर्न) भेजें",
        "ta": f"டெலிவரியை ரத்து செய்து {brand}-க்கு திருப்பி அனுப்புக",
    }[lang]]


def confirm_rto_intro(lang: str) -> str:
    return {
        "en": "Please double-check your cancellation request below:",
        "hinglish": "Kripya return/cancel request neeche check karein:",
        "hi": "कृपया रद्द/रिटर्न अनुरोध की जानकारी नीचे जांचें:",
        "ta": "ரத்து/திருப்பி அனுப்பும் கோரிக்கையைக் கீழே சரிபார்க்கவும்:",
    }[lang]


def confirm_rto_prompt(brand: str, lang: str) -> str:
    return assemble_confirmation_reply(
        confirm_rto_intro(lang),
        confirm_rto_summary(brand, lang),
        CONFIRMATION_CTAS[lang],
    )


def clarify_fallback_reply(
    lang: str,
    *,
    faq_snippet: str | None = None,
    missing_fields: list[str] | None = None,
) -> str:
    if faq_snippet and missing_fields:
        labels = _FIELD_LABELS.get(lang, _FIELD_LABELS["en"])
        joined = ", ".join(labels.get(f, f) for f in missing_fields)
        reminder = {
            "en": f"Whenever you're ready, please share your {joined}.",
            "hinglish": f"Jab ready hon, kripya apna {joined} share karein.",
            "hi": f"जब आप तैयार हों, कृपया अपना {joined} बताएं।",
            "ta": f"தயாரானதும், தயவுசெய்து {joined} பகிரவும்.",
        }[lang]
        return f"{faq_snippet} {reminder}"
    if faq_snippet:
        follow = {
            "en": "Would you like to reschedule, update your address, switch to prepaid, or return the order?",
            "hinglish": "Kya aap delivery reschedule, address update, prepaid, ya return karna chahenge?",
            "hi": "क्या आप दोबारा डिलीवरी, पता अपडेट, प्रीपेड, या रिटर्न चुनना चाहेंगे?",
            "ta": "மீண்டும் டெலிவரி, முகவரி புதுப்பிப்பு, ப்ரீபெய்ட் அல்லது திருப்பி அனுப்ப விரும்புகிறீர்களா?",
        }[lang]
        return f"{faq_snippet} {follow}"
    if missing_fields:
        return missing_address_reply(lang, missing_fields=missing_fields)
    return {
        "en": "How would you like to proceed with your delivery — reschedule, update address, switch to prepaid, or return it?",
        "hinglish": "Aap delivery ke saath kya karna chahte hain — reschedule, address update, prepaid, ya return?",
        "hi": "आप इस डिलीवरी के लिए क्या करना चाहेंगे — नया समय, पता अपडेट, प्रीपेड, या रिटर्न?",
        "ta": "இந்த டெலிவரிக்கு நீங்கள் என்ன செய்ய விரும்புகிறீர்கள் — புதிய நேரம், முகவரி புதுப்பிப்பு, ப்ரீபெய்ட் அல்லது திருப்பி அனுப்புதல்?",
    }[lang]


def reject_pending_reply(lang: str) -> str:
    return {
        "en": "No problem, I've cancelled that proposal. Would you like to choose a different date/slot, update your address, pay prepaid, or return the order?",
        "hinglish": "Koi baat nahi, maine woh proposal cancel kar diya hai. Kya aap koi aur date/slot, address update, prepaid, ya return choose karna chahenge?",
        "hi": "कोई बात नहीं, मैंने वह प्रस्ताव रद्द कर दिया है। क्या आप कोई अन्य तारीख/समय, पता अपडेट, प्रीपेड, या रिटर्न चुनना चाहेंगे?",
        "ta": "பரவாயில்லை, அந்த முன்மொழிவை ரத்து செய்துவிட்டேன். வேறு தேதி/நேரம், முகவரி புதுப்பிப்பு, ப்ரீபெய்ட் அல்லது திருப்பி அனுப்புவதைத் தேர்வு செய்யலாமா?",
    }[lang]


_CTA_LEAK_RE = re.compile(
    r"\b(?:reply\s+yes|haan\s+likhein|han\s+likhein|confirm\s+karne\s+ke\s+liye)\b"
    r"|हाँ\s+लिखें|हां\s+लिखें|पुष्टि\s+के\s+लिए\s+हाँ"
    r"|ஆம்\s+என\s+அனுப்ப|உறுதிப்படுத்த\s+ஆம்",
    re.IGNORECASE,
)


def check_confirmation_intro(intro: str, outcome: TurnOutcome) -> tuple[bool, str | None]:
    """Ensures Stage 2 confirmation lead-in stays concise (~1 sentence) and never duplicates verified details."""
    cleaned = (intro or "").strip()
    if not cleaned:
        return False, "empty_reply"
    words = cleaned.split()
    if len(words) > 22:
        return False, "confirmation_intro_too_long"
    if _CTA_LEAK_RE.search(cleaned):
        return False, "confirmation_intro_duplicate_facts"

    from app.services.safety import normalize_indic_digits

    norm_lower = normalize_indic_digits(cleaned).lower()
    facts = outcome.verified_facts

    if outcome.confirmation_kind == "address_update":
        pin = str(facts.get("pincode") or "").strip()
        landmark = str(facts.get("landmark") or "").strip().lower()
        if pin and pin in norm_lower:
            return False, "confirmation_intro_duplicate_facts"
        if len(landmark) >= 3 and landmark in norm_lower:
            return False, "confirmation_intro_duplicate_facts"
    elif outcome.confirmation_kind == "reattempt":
        date_iso = str(facts.get("date") or "").strip()
        slot = str(facts.get("slot") or "").strip().lower()
        if date_iso:
            if date_iso in norm_lower:
                return False, "confirmation_intro_duplicate_facts"
            try:
                day_num = date.fromisoformat(date_iso).day
                month_pat = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*"
                if re.search(rf"\b0?{day_num}\s*{month_pat}|{month_pat}\s*0?{day_num}\b", norm_lower):
                    return False, "confirmation_intro_duplicate_facts"
            except ValueError:
                pass
        if slot:
            slot_words = {
                "morning": ("morning", "subah", "सुबह", "காலை"),
                "afternoon": ("afternoon", "dopahar", "दोपहर", "மதியம்"),
                "evening": ("evening", "shaam", "sham", "शाम", "மாலை"),
            }.get(slot, (slot,))
            if any(w in norm_lower for w in slot_words):
                return False, "confirmation_intro_duplicate_facts"
    elif outcome.confirmation_kind == "prepaid":
        cod = str(facts.get("cod_amount") or "").strip()
        if cod and re.search(rf"\b{re.escape(cod)}\b", norm_lower):
            return False, "confirmation_intro_duplicate_facts"
    return True, None


def tms_write_pending_reply(action: str, lang: str) -> str:
    return {
        "en": "We have your request and are confirming it with the courier. We'll send a confirmation message as soon as it goes through.",
        "hinglish": "Humne aapki request receive kar li hai aur courier se confirm kar rahe hain. Confirm hote hi hum aapko message bhej denge.",
        "hi": "हमें आपका अनुरोध मिल गया है और हम कूरियर से इसकी पुष्टि कर रहे हैं। पुष्टि होते ही हम आपको संदेश भेजेंगे।",
        "ta": "உங்கள் கோரிக்கை பெறப்பட்டது, கூரியருடன் உறுதிப்படுத்தி வருகிறோம். உறுதியானதும் உடனே செய்தி அனுப்புவோம்.",
    }[lang]


def tms_write_rejected_reply(action: str, support_contact: str, lang: str) -> str:
    return {
        "en": f"Sorry, the courier could not accept that {action.replace('_', ' ')} update. Please reach our support team at {support_contact} for assistance.",
        "hinglish": f"Maafi chahte hain, courier ne yeh {action.replace('_', ' ')} request accept nahi ki. Kripya hamari support team {support_contact} se sampark karein.",
        "hi": f"क्षमा कीजिए, कूरियर ने यह अनुरोध स्वीकार नहीं किया। कृपया सहायता के लिए हमारी सपोर्ट टीम {support_contact} से संपर्क करें।",
        "ta": f"மன்னிக்கவும், கூரியர் இந்தக் கோரிக்கையை ஏற்க முடியவில்லை. உதவிக்கு எங்கள் ஆதரவுக் குழுவை {support_contact} இல் தொடர்பு கொள்ளவும்.",
    }[lang]


def offer_reattempt_after_update_prompt(valid_dates: list[date], lang: str) -> str:
    dates_str = ", ".join(format_short_date(d, lang) for d in valid_dates)
    return {
        "en": f"Now which delivery date ({dates_str} — no Sundays) and slot (morning, afternoon, or evening) would you like me to book?",
        "hinglish": f"Ab delivery ke liye kaunsi date ({dates_str} — Sunday nahi) aur slot (subah, dopahar, ya shaam) book karein?",
        "hi": f"अब डिलीवरी के लिए कृपया कोई तारीख ({dates_str} — रविवार छोड़कर) और समय (सुबह, दोपहर या शाम) बताएं।",
        "ta": f"இப்போது டெலிவரிக்கு எந்த தேதி ({dates_str} — ஞாயிறு தவிர) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) வேண்டும் எனத் தெரிவிக்கவும்.",
    }[lang]


def already_booked_reply(
    action: str | None,
    brand: str,
    lang: str,
    *,
    date_iso: str | None = None,
    slot: str | None = None,
) -> str:
    if action == "rto":
        return {
            "en": f"Your order is already marked for return to {brand}.",
            "hinglish": f"Aapka order pehle hi {brand} ko return (RTO) mark ho chuka hai.",
            "hi": f"आपका ऑर्डर पहले ही {brand} को वापस (रिटर्न) करने के लिए दर्ज हो चुका है।",
            "ta": f"உங்கள் ஆர்டர் ஏற்கனவே {brand}-க்கு திருப்பி அனுப்பப் பதிவு செய்யப்பட்டுள்ளது.",
        }[lang]
    if date_iso and slot:
        date_lbl = format_date_with_weekday(date_iso, lang)
        slot_lbl = LOCALIZED_SLOTS.get(lang, LOCALIZED_SLOTS["en"]).get(slot, slot)
        return {
            "en": f"You're already booked for {date_lbl} ({slot_lbl}).",
            "hinglish": f"Aapki delivery pehle hi {date_lbl} ({slot_lbl}) ke liye book ho chuki hai.",
            "hi": f"आपकी डिलीवरी पहले ही {date_lbl} ({slot_lbl}) के लिए तय हो चुकी है।",
            "ta": f"உங்கள் டெலிவரி ஏற்கனவே {date_lbl} ({slot_lbl}) அன்று பதிவு செய்யப்பட்டுள்ளது.",
        }[lang]
    return {
        "en": "Your delivery re-attempt is already booked.",
        "hinglish": "Aapki delivery re-attempt pehle hi book ho chuki hai.",
        "hi": "आपकी दोबारा डिलीवरी पहले ही तय हो चुकी है।",
        "ta": "உங்கள் மறுடெலிவரி ஏற்கனவே பதிவு செய்யப்பட்டுள்ளது.",
    }[lang]


def followup_reattempt_prompt(date_iso: str, slot: str, lang: str) -> str:
    date_lbl = format_date_with_weekday(date_iso, lang)
    slot_lbl = LOCALIZED_SLOTS.get(lang, LOCALIZED_SLOTS["en"]).get(slot, slot)
    return {
        "en": f"Would you also like me to schedule delivery for {date_lbl} ({slot_lbl})? Reply YES to confirm.",
        "hinglish": f"Kya main delivery {date_lbl} ({slot_lbl}) ke liye bhi schedule kar doon? Confirm karne ke liye Haan likhein.",
        "hi": f"क्या मैं डिलीवरी {date_lbl} ({slot_lbl}) के लिए भी तय कर दूँ? पुष्टि के लिए हाँ लिखें।",
        "ta": f"டெலிவரியை {date_lbl} ({slot_lbl}) அன்றும் திட்டமிடலாமா? உறுதிப்படுத்த ஆம் என அனுப்பவும்.",
    }[lang]


def committed_action_reply(
    action: str, pending: dict[str, Any], brand: str, pay_link: str, lang: str
) -> str:
    if action == "reattempt":
        date_lbl = format_date_with_weekday(str(pending["date"]), lang)
        slot_lbl = LOCALIZED_SLOTS.get(lang, LOCALIZED_SLOTS["en"]).get(
            str(pending["slot"]), str(pending["slot"])
        )
        return {
            "en": f"Done! Your delivery is rescheduled for {date_lbl} ({slot_lbl}).",
            "hinglish": f"Done! Aapki delivery {date_lbl} ({slot_lbl}) ke liye schedule ho gayi hai.",
            "hi": f"धन्यवाद! आपकी डिलीवरी {date_lbl} ({slot_lbl}) के लिए तय कर दी गई है।",
            "ta": f"நன்றி! உங்கள் டெலிவரி {date_lbl} ({slot_lbl}) அன்று மறுஅட்டவணை செய்யப்பட்டுள்ளது.",
        }[lang]
    if action == "address_update":
        return {
            "en": f"Done! Your address has been updated (pincode {pending['pincode']}) for the next delivery attempt.",
            "hinglish": f"Done! Aapka naya address (pincode {pending['pincode']}) update ho gaya hai.",
            "hi": f"धन्यवाद! आपका नया पता (पिनकोड {pending['pincode']}) अपडेट कर दिया गया है।",
            "ta": f"நன்றி! உங்கள் புதிய முகவரி (பின்கோடு {pending['pincode']}) புதுப்பிக்கப்பட்டது.",
        }[lang]
    if action == "prepaid":
        link_suffix = f" Link: {pay_link}" if pay_link else ""
        return {
            "en": f"Done! Your order is switched to prepaid and the payment link has been triggered.{link_suffix}",
            "hinglish": f"Done! Aapka order prepaid kar diya gaya hai aur online payment link bhej diya gaya hai.{link_suffix}",
            "hi": f"धन्यवाद! आपका ऑर्डर प्रीपेड में बदल दिया गया है और ऑनलाइन भुगतान लिंक भेज दिया गया है।{link_suffix}",
            "ta": f"நன்றி! உங்கள் ஆர்டர் ப்ரீபெய்டாக மாற்றப்பட்டு ஆன்லைன் கட்டண இணைப்பு அனுப்பப்பட்டுள்ளது.{link_suffix}",
        }[lang]
    if action == "rto":
        return {
            "en": f"Understood. Your order has been marked for return to {brand}.",
            "hinglish": f"Theek hai, aapka order {brand} ko return (cancel) mark kar diya gaya hai.",
            "hi": f"ठीक है, आपका ऑर्डर {brand} को वापस (रिटर्न) करने के लिए दर्ज कर दिया गया है।",
            "ta": f"புரிந்தது. உங்கள் ஆர்டர் {brand}-க்கு திருப்பி அனுப்பப்படுவதாகப் பதிவு செய்யப்பட்டது.",
        }[lang]
    raise ValueError(f"Unsupported pending action: {action}")


def msg_action_disabled(action: str, lang: str) -> str:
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
