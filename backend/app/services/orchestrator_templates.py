from __future__ import annotations

from datetime import date
from typing import Any

from app.db.models import BrandConfig, Shipment

# Fast-path affirmative phrases when awaiting Turn-2 confirmation (saves LLM cost & avoids misparses)
AFFIRMATIVE_CONFIRMATIONS = {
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

    remark = shipment.courier_remark or "delivery issue"
    if shipment.reason_code == "ADDRESS_ISSUE" and "phone" in remark.lower():
        remark = "address incomplete"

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
    dates_str = ", ".join(d.strftime("%a %d %b") for d in (future_dates or valid_dates))
    if open_today:
        slot_labels = {
            "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
            "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
            "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
            "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
        }[lang]
        open_str = ", ".join(slot_labels.get(s, s) for s in open_today)
        return {
            "en": f"That {slot} slot for today has already passed. Still open today: {open_str} — or pick another date ({dates_str}, no Sundays).",
            "hinglish": f"Aaj ka {slot} slot nikal chuka hai. Aaj available slots: {open_str} — ya koi aur date ({dates_str}, Sunday nahi) batayein.",
            "hi": f"आज का {slot} समय निकल चुका है। आज उपलब्ध समय: {open_str} — या कोई अन्य तारीख ({dates_str}, रविवार छोड़कर) चुनें।",
            "ta": f"இன்றைய {slot} நேரம் கடந்துவிட்டது. இன்று உள்ள நேரங்கள்: {open_str} — அல்லது வேறு தேதியை ({dates_str}, ஞாயிறு தவிர) தேர்வு செய்யவும்.",
        }[lang]
    return {
        "en": f"All delivery slots for today have closed. Please choose another date ({dates_str} — no Sundays) and slot (morning, afternoon, or evening).",
        "hinglish": f"Aaj ke saare delivery slots band ho chuke hain. Kripya koi aur date ({dates_str} — Sunday nahi) aur slot (subah, dopahar, ya shaam) batayein.",
        "hi": f"आज के सभी डिलीवरी समय समाप्त हो चुके हैं। कृपया कोई अन्य तारीख ({dates_str} — रविवार छोड़कर) और समय (सुबह, दोपहर या शाम) चुनें।",
        "ta": f"இன்றைய அனைத்து டெலிவரி நேரங்களும் முடிந்துவிட்டன. தயவுசெய்து வேறு தேதியை ({dates_str} — ஞாயிறு தவிர) மற்றும் நேரத்தை (காலை, மதியம் அல்லது மாலை) தேர்வு செய்யவும்.",
    }[lang]


def pick_date_slot_reply(valid_dates: list[date], lang: str) -> str:
    dates_str = ", ".join(d.strftime("%a %d %b") for d in valid_dates)
    return {
        "en": f"Please pick a delivery date ({dates_str} — no Sundays) and time slot (morning, afternoon, or evening).",
        "hinglish": f"Kripya delivery date ({dates_str} — Sunday nahi) aur slot (subah, dopahar, ya shaam) batayein.",
        "hi": f"कृपया डिलीवरी की तारीख ({dates_str} — रविवार छोड़कर) और समय (सुबह, दोपहर या शाम) बताएं।",
        "ta": f"தயவுசெய்து டெலிவரி தேதி ({dates_str} — ஞாயிறு தவிர) மற்றும் நேரத்தை (காலை, மதியம் அல்லது மாலை) தேர்வு செய்யவும்.",
    }[lang]


def confirm_reattempt_reply(date_iso: str, slot: str, sunday_shifted: bool, lang: str) -> str:
    sunday_note = ""
    if sunday_shifted:
        sunday_note = {
            "en": "Note: We don't deliver on Sundays, so I moved it to Monday. ",
            "hinglish": "Note: Sunday delivery nahi hoti, isliye Monday set kiya hai. ",
            "hi": "ध्यान दें: रविवार को डिलीवरी नहीं होती, इसलिए सोमवार चुना गया है। ",
            "ta": "குறிப்பு: ஞாயிற்றுக்கிழமை டெலிவரி இல்லை, எனவே திங்கட்கிழமைக்கு மாற்றப்பட்டுள்ளது. ",
        }[lang]
    return {
        "en": f"{sunday_note}Just to confirm: re-attempt delivery on {date_iso} ({slot})? Please reply Yes to confirm.",
        "hinglish": f"{sunday_note}Confirm karein: delivery {date_iso} ({slot}) ko schedule kar doon? Confirm karne ke liye Haan likhein.",
        "hi": f"{sunday_note}कृपया पुष्टि करें: क्या डिलीवरी {date_iso} ({slot}) के लिए तय कर दूँ? पुष्टि के लिए हाँ लिखें।",
        "ta": f"{sunday_note}உறுதிப்படுத்தவும்: {date_iso} ({slot}) அன்று டெலிவரி செய்யலாமா? உறுதிப்படுத்த ஆம் என அனுப்பவும்.",
    }[lang]


def invalid_pincode_reply(pincode: str, lang: str) -> str:
    return {
        "en": f"Pincode {pincode} is invalid or not serviceable. Please share a valid 6-digit pincode for your address.",
        "hinglish": f"Pincode {pincode} galat ya unserviceable hai. Kripya sahi 6-digit pincode share karein.",
        "hi": f"पिनकोड {pincode} अमान्य या अनुपलब्ध है। कृपया सही 6 अंकों का पिनकोड बताएं।",
        "ta": f"பின்கோடு {pincode} தவறானது அல்லது சேவைக்கு உட்படாதது. தயவுசெய்து சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
    }[lang]


def missing_address_reply(lang: str) -> str:
    return {
        "en": "Please share your complete address including house/flat number, a nearby landmark, and a valid 6-digit pincode.",
        "hinglish": "Kripya poora address — house/flat number, landmark aur 6-digit pincode — share karein.",
        "hi": "कृपया पूरा पता — घर/फ्लैट नंबर, नज़दीकी लैंडमार्क और 6 अंकों का पिनकोड — साझा करें।",
        "ta": "தயவுசெய்து வீடு/பிளாட் எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடை முழுமையாகப் பகிரவும்.",
    }[lang]


def confirm_address_reply(line1: str, landmark: str, city: str, pincode: str, lang: str) -> str:
    return {
        "en": f"Please confirm your updated address: {line1}, near {landmark}, {city} - {pincode}. Reply Yes to confirm.",
        "hinglish": f"Kripya naya address confirm karein: {line1}, {landmark} ke paas, {city} - {pincode}. Confirm karne ke liye Haan likhein.",
        "hi": f"कृपया नया पता पुष्टि करें: {line1}, {landmark} के पास, {city} - {pincode}। पुष्टि के लिए हाँ लिखें।",
        "ta": f"புதிய முகவரியை உறுதிப்படுத்தவும்: {line1}, {landmark} அருகில், {city} - {pincode}. உறுதிப்படுத்த ஆம் என அனுப்பவும்.",
    }[lang]


def confirm_prepaid_prompt(cod_amount: int, lang: str) -> str:
    return {
        "en": f"Shall I switch your ₹{cod_amount} COD order to prepaid and send you the online payment link? Reply Yes to confirm.",
        "hinglish": f"Kya main aapka ₹{cod_amount} COD order prepaid karke online payment link bhej doon? Confirm karne ke liye Haan likhein.",
        "hi": f"क्या मैं आपके ₹{cod_amount} COD ऑर्डर को प्रीपेड में बदलकर ऑनलाइन भुगतान लिंक भेज दूँ? पुष्टि के लिए हाँ लिखें।",
        "ta": f"உங்கள் ₹{cod_amount} COD ஆர்டரை ஆன்லைன் ப்ரீபெய்டாக மாற்றி கட்டண இணைப்பை அனுப்பலாமா? உறுதிப்படுத்த ஆம் என அனுப்பவும்.",
    }[lang]


def confirm_rto_prompt(brand: str, lang: str) -> str:
    return {
        "en": f"Just to confirm: should I cancel this delivery and return the shipment to {brand}? Reply Yes to confirm.",
        "hinglish": f"Confirm karein: kya main is order ko cancel karke {brand} ko return mark kar doon? Confirm karne ke liye Haan likhein.",
        "hi": f"कृपया पुष्टि करें: क्या मैं इस ऑर्डर को रद्द करके {brand} को वापस भेज दूँ? पुष्टि के लिए हाँ लिखें।",
        "ta": f"உறுதிப்படுத்தவும்: இந்த ஆர்டரை ரத்து செய்து {brand}-க்கு திருப்பி அனுப்பலாமா? உறுதிப்படுத்த ஆம் என அனுப்பவும்.",
    }[lang]


def committed_action_reply(
    action: str, pending: dict[str, Any], brand: str, pay_link: str, lang: str
) -> str:
    if action == "reattempt":
        return {
            "en": f"Done! Your delivery is rescheduled for {pending['date']} ({pending['slot']}).",
            "hinglish": f"Done! Aapki delivery {pending['date']} ({pending['slot']}) ke liye schedule ho gayi hai.",
            "hi": f"धन्यवाद! आपकी डिलीवरी {pending['date']} ({pending['slot']}) के लिए तय कर दी गई है।",
            "ta": f"நன்றி! உங்கள் டெலிவரி {pending['date']} ({pending['slot']}) அன்று மறுஅட்டவணை செய்யப்பட்டுள்ளது.",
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
