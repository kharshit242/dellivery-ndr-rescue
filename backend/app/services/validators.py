from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.services.safety import (
    PLACEHOLDER_TOKEN_RE,
    is_opt_out_message,
    normalize_indic_digits,
    violates_no_promise_policy,
)
from app.services.tms_client import TMSClient, TMSClientError

IST = ZoneInfo("Asia/Kolkata")

_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

# Unambiguously Hinglish words (never common English words) — AUD-39
_STRONG_HINGLISH_MARKERS = {
    "haan", "nahi", "nhi", "kal", "parso", "parson", "subah", "dopahar", "shaam", "sham",
    "ghar", "bhaiya", "bhai", "bhej", "bhejo", "bhejna", "karo", "karta", "karna", "sahi",
    "hai", "hain", "theek", "thik", "galat", "paas", "chahiye", "wapas", "jao", "mein",
    "kya", "pagal", "bekaar", "dimaag", "khao", "pehle", "phir", "lunga", "toh", "maine",
    "kiya", "kyun", "accha", "acha", "batao", "aaj", "kaun", "jeeta", "saktha", "sakta",
    "sakti", "hoon", "abhi", "kripya", "aap", "aapka", "aapko", "mera", "paise", "paisa",
    "dijiye", "karwa", "bulao",
}
_WEAK_HINGLISH_MARKERS = {"mat", "band", "hu", "pe", "kaar"}
_NEUTRAL_ACK_WORDS = {
    "ok", "okay", "k", "kk", "hmm", "hm", "ji", "thx", "ty",
    "yes", "no", "yeah", "yep", "nope", "sure", "confirm", "confirmed", "correct",
    "stop", "unsubscribe", "optout", "opt", "out",
}
_EXPLICIT_ENGLISH_WORDS = {
    "the", "is", "are", "was", "were", "have", "has", "had", "will", "would", "could", "should",
    "can", "cannot", "cant", "don", "dont", "want", "need", "please", "pls", "deliver", "delivery",
    "tomorrow", "today", "morning", "afternoon", "evening", "cancel", "return", "refund", "discount",
    "cashback", "address", "reschedule", "reattempt", "schedule", "update", "switch", "prepaid",
    "payment", "link", "hello", "hi", "hey", "thanks", "thank", "sorry", "help", "send", "change",
    "what", "why", "when", "where", "who", "how", "won", "wrong", "order", "my", "you", "your",
}
_HINGLISH_REPLY_MARKERS = _STRONG_HINGLISH_MARKERS | _WEAK_HINGLISH_MARKERS | {
    "maafi", "asuvidha", "shukriya", "dhanyawad", "aapke", "aapki", "hum", "humari", "humara",
    "hamari", "hamara", "humare", "yeh", "ye", "woh", "neeche", "karein", "kijiye", "kar",
    "gaya", "gayi", "tha", "thi", "hoga", "hogi", "chahte", "chahenge", "jaanch", "bata",
    "batayein", "de", "diya", "liye", "liya", "di", "ko", "ka", "ki", "ke", "se", "par",
    "bhi", "ya", "aur", "koi", "baat", "kuch", "dobara", "samay", "din", "shahar", "pata",
    "galti", "zaroor", "bilkul", "dukh", "khed", "pareshani", "dikkat", "mushkil", "dikha",
    "raha", "rahi", "rahe", "doosra", "dusra", "naya", "naye", "nayi", "poora", "pura", "puri",
    "apna", "apne", "apni", "meri", "mere", "ho", "rakh", "rakhein", "bheja", "bhejein",
    "bhejenge", "karega", "karenge", "sampark", "madad", "sahayata",
}

# Same-day delivery slot cutoffs in IST (hours) — AUD-14
SLOT_CUTOFF_HOURS_IST: dict[str, int] = {
    "morning": 12,
    "afternoon": 16,
    "evening": 20,
}

_PINCODE_6_RE = re.compile(r"\b([1-9]\d{5})\b")
_PINCODE_CONTEXT_RE = re.compile(r"(?:pin(?:code)?|पिनकोड|பின்கோடு)[\s:\-]*(\d{4,7})\b", re.IGNORECASE)
_ANY_5_TO_7_DIGIT_RE = re.compile(r"\b(\d{5,7})\b")

_ADDR_PIN_TAIL_RE = re.compile(
    r"(?:,\s*|\s+)(?:pin(?:code)?|पिनकोड|பின்கோடு)?[\s:\-]*(\d{4,7})\s*$",
    re.IGNORECASE,
)
_ADDR_MID_PIN_AND_TAIL_RE = re.compile(
    r"(?:,\s*|\s+)(?:pin(?:code)?|पिनकोड|பின்கோடு)?[\s:\-]*\b[1-9]\d{5}\b(?=\s*[.।!?;]\s*\S).*$",
    re.IGNORECASE | re.DOTALL,
)
_LANDMARK_PRE_RE = re.compile(
    r"(?:^|,\s*|\s+)(?:near|landmark|opp\.?|opposite|behind|beside|next\s+to|in\s+front\s+of)[\s:\-]+([^,.?!;—–]+)",
    re.IGNORECASE,
)
_LANDMARK_POST_RE = re.compile(
    r"(?:,\s*)([^,]+?)\s+(?:ke\s+paas|ke\s+pas|के\s+पास|அருகில்)\b",
    re.IGNORECASE,
)
_UNIT_START_RE = re.compile(
    r"\b(?:Flat|House|Plot|H\.?\s*No\.?|Door|Apt|Block|Room)\s*(?:No\.?\s*)?#?\s*(?=[A-Za-z0-9/-]*\d)[A-Za-z0-9/-]+"
    r"|\b[A-Z]-\d{1,4}\b"
    r"|(?:मकान|घर|फ्लैट|फ़्लैट|प्लॉट|कमरा|ब्लॉक|हाउस|डोर)\s*(?:नं\.?|नंबर|संख्या|क्रमांक|#)?\s*[:.\-]?\s*\d+(?:[/\-][A-Za-z0-9\u0900-\u097F]+)?"
    r"|(?:வீட்டு\s*எண்|வீடு\s*எண்|கதவு\s*எண்|பிளாட்\s*எண்?|வீடு|பிளாட்|அறை)\s*[:.\-#]?\s*\d+(?:[/\-][A-Za-z0-9\u0B80-\u0BFF]+)?",
    re.IGNORECASE,
)

# Address-shape detector for aligned freeform line1 fallback extraction
_BUILDING_KEYWORD_RE = re.compile(
    r"\b(?:Apartments?|Apts?\.?|Residency|Residencies|Society|Soc\.?|Towers?|Heights|Complex|"
    r"Enclave|Villas?|Mansions?|Arcades?|Bhavans?|Bhawans?|Niwas|Nivas|Sadan|Chambers|"
    r"Plaza|Gardens?|Meadows|Greens|Court|Estates?|Homes?|Heritage)\b"
    r"|अपार्टमेंट्स?|अपार्टमेंट|रेजीडेंसी|रेसिडेंसी|सोसाइटी|सोसायटी|टावर्स?|टावर|हाइट्स|कॉम्प्लेक्स|एन्क्लेव|विला|भवन|निवास|सदन"
    r"|அபார்ட்மெண்ட்|அபார்ட்மென்ட்|ரெசிடென்சி|சொசைட்டி|டவர்ஸ்?|டவர்|ஹைட்ஸ்|காம்ப்ளக்ஸ்|வளாகம்|குடியிருப்பு|வில்லா|பவன்|நிவாஸ்",
    re.IGNORECASE,
)
_DIGITS_STREET_RE = re.compile(
    r"\b\d{1,4}(?:st|nd|rd|th|[A-Za-z])?(?:[/\-]\d{1,4}[A-Za-z]?)?,?\s+"
    r"(?:[A-Za-z0-9.'-]+\s+){0,2}"
    r"(?:Road|Rd\.?|Street|St\.?|Lane|Ln\.?|Avenue|Ave\.?|Marg|Cross|Main|Nagar|Colony|Sector|Phase|Layout)\b"
    r"|\b(?:Sector|Phase|Block|Gali)\s*\d+\b"
    r"|\d+\s+[\u0900-\u097F.'\-]+\s*(?:रोड|मार्ग|गली|नगर|कॉलोनी|कालोनी|सेक्टर)"
    r"|\d+\s+[\u0B80-\u0BFF.'\-]+\s*(?:சாலை|தெரு|நகர்|காலனி|சந்து|தொகுதி)",
    re.IGNORECASE,
)
_QUESTION_HINT_RE = re.compile(
    r"\?|\b(?:any\s+extra|extra\s+charge|how\s+much|is\s+there|can\s+i|will\s+the|when\s+will|"
    r"what\s+is|why|kaise|kitna|kab|kya\s+charge|koi\s+charge)\b"
    r"|क्या\s|कितना|क्यों|कब|என்ன|எவ்வளவு|எப்போது",
    re.IGNORECASE,
)
_ACK_ONLY_SET = _NEUTRAL_ACK_WORDS | {
    "yes", "yeah", "yep", "no", "nope", "haan", "han", "nahi", "nhi", "correct", "confirm",
    "sure", "thanks", "thank", "you", "हाँ", "हां", "नहीं", "ஆம்", "இல்லை",
}

# Negated date/slot phrases stripped before fallback extraction (AUD-39)
_DAY_OR_SLOT_TOKENS = (
    r"(?:day\s+after\s+tomorrow|tomorrow|tmrw|today|morning|afternoon|evening|"
    r"kal|parso|parson|aaj|subah|dopahar|shaam|sham|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun|"
    r"somwar|somvaar|mangalwar|mangalvaar|budhwar|budhvaar|guruwar|guruvaar|shukrawar|shukravaar|"
    r"shaniwar|shanivaar|rabiwar|ravivar|raviwaar|itwaar)"
)
_NEGATED_DAY_OR_SLOT_RE = re.compile(
    rf"\b(?:not|no|never|dont|don't|cannot|can't)\s+(?:in\s+the\s+|on\s+|for\s+)?{_DAY_OR_SLOT_TOKENS}\b"
    rf"|\b{_DAY_OR_SLOT_TOKENS}\s+(?:nahi|nhi|mat)\b"
    rf"|\b{_DAY_OR_SLOT_TOKENS}\s+not\b(?!\s+(?:in\s+the\s+|on\s+|for\s+)?{_DAY_OR_SLOT_TOKENS}\b)"
    r"|(?:कल|परसों|आज|सुबह|दोपहर|शाम|सोमवार|मंगलवार|बुधवार|गुरुवार|शुक्रवार|शनिवार|रविवार|इतवार)\s*(?:नहीं|मत)",
    re.IGNORECASE,
)

# Multilingual weekday parsers (Monday=0 .. Sunday=6)
_WEEKDAY_PATTERNS: tuple[tuple[int, re.Pattern[str]], ...] = (
    (0, re.compile(r"\b(?:monday|mon|somwar|somvaar)\b|सोमवार|திங்கட்கிழமை|திங்கள்", re.IGNORECASE)),
    (1, re.compile(r"\b(?:tuesday|tues|tue|mangalwar|mangalvaar)\b|मंगलवार|செவ்வாய்க்கிழமை|செவ்வாய்", re.IGNORECASE)),
    (2, re.compile(r"\b(?:wednesday|wed|budhwar|budhvaar)\b|बुधवार|புதன்கிழமை|புதன்", re.IGNORECASE)),
    (3, re.compile(r"\b(?:thursday|thurs|thur|thu|guruwar|guruvaar|brihaspatiwar)\b|गुरुवार|बृहस्पतिवार|वीरवार|வியாழக்கிழமை|வியாழன்", re.IGNORECASE)),
    (4, re.compile(r"\b(?:friday|fri|shukrawar|shukravaar)\b|शुक्रवार|வெள்ளிக்கிழமை|வெள்ளி", re.IGNORECASE)),
    (5, re.compile(r"\b(?:saturday|sat|shaniwar|shanivaar)\b|शनिवार|சனிக்கிழமை|சனி", re.IGNORECASE)),
    (6, re.compile(r"\b(?:sunday|sun|rabiwar|ravivar|raviwaar|itwaar)\b|रविवार|इतवार|ஞாயிற்றுக்கிழமை|ஞாயிறு", re.IGNORECASE)),
)
_NEXT_WEEK_MOD_RE = re.compile(r"\bnext\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun)\b", re.IGNORECASE)

# Major Indian cities fallback extractor for cross-city address updates
_KNOWN_INDIAN_CITIES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Mumbai", re.compile(r"\b(?:mumbai|bombay)\b|मुंबई|மும்பை", re.IGNORECASE)),
    ("Pune", re.compile(r"\bpune\b|पुणे|புனே", re.IGNORECASE)),
    ("Bengaluru", re.compile(r"\b(?:bengaluru|bangalore)\b|बेंगलुरु|बंगलौर|பெங்களூரு|பெங்களூர்", re.IGNORECASE)),
    ("Delhi", re.compile(r"\b(?:new\s+delhi|delhi)\b|दिल्ली|டெல்லி", re.IGNORECASE)),
    ("Hyderabad", re.compile(r"\bhyderabad\b|हैदराबाद|ஹைதராபாத்", re.IGNORECASE)),
    ("Chennai", re.compile(r"\bchennai\b|चेन्नई|சென்னை", re.IGNORECASE)),
    ("Kolkata", re.compile(r"\b(?:kolkata|calcutta)\b|कोलकाता|கொல்கத்தா", re.IGNORECASE)),
    ("Ahmedabad", re.compile(r"\bahmedabad\b|अहमदाबाद|அகமதாபாத்", re.IGNORECASE)),
    ("Jaipur", re.compile(r"\bjaipur\b|जयपुर|ஜெய்ப்பூர்", re.IGNORECASE)),
    ("Lucknow", re.compile(r"\blucknow\b|लखनऊ|லக்னோ", re.IGNORECASE)),
    ("Patna", re.compile(r"\bpatna\b|पटना|பாட்னா", re.IGNORECASE)),
    ("Surat", re.compile(r"\bsurat\b|सूरत", re.IGNORECASE)),
    ("Indore", re.compile(r"\bindore\b|इंदौर", re.IGNORECASE)),
    ("Bhopal", re.compile(r"\bbhopal\b|भोपाल", re.IGNORECASE)),
    ("Nagpur", re.compile(r"\bnagpur\b|नागपुर", re.IGNORECASE)),
    ("Coimbatore", re.compile(r"\bcoimbatore\b|கோயம்புத்தூர்", re.IGNORECASE)),
    ("Kochi", re.compile(r"\b(?:kochi|cochin)\b|कोच्चि|கொச்சி", re.IGNORECASE)),
    ("Gurugram", re.compile(r"\b(?:gurugram|gurgaon)\b|गुरुग्राम|गुड़गांव", re.IGNORECASE)),
    ("Noida", re.compile(r"\bnoida\b|नोएडा", re.IGNORECASE)),
    ("Thane", re.compile(r"\bthane\b|ठाणे", re.IGNORECASE)),
    ("Chandigarh", re.compile(r"\bchandigarh\b|चंडीगढ़", re.IGNORECASE)),
)

_DAY2_RE = re.compile(r"\b(?:day\s+after(?:\s+tomorrow)?|parso|parson)\b|परसों|நாளை\s+மறுநாள்", re.IGNORECASE)
_DAY1_RE = re.compile(r"\b(?:tomorrow|tmrw|kal)\b|(?<!\w)कल(?!\w)|நாளை", re.IGNORECASE)
_DAY0_RE = re.compile(r"\b(?:today|aaj)\b|(?<!\w)आज(?!\w)|இன்று", re.IGNORECASE)

_SLOT_MORNING_RE = re.compile(r"\b(?:morning|subah)\b|सुबह|காலை", re.IGNORECASE)
_SLOT_AFTERNOON_RE = re.compile(r"\b(?:afternoon|dopahar)\b|दोपहर|மதியம்", re.IGNORECASE)
_SLOT_EVENING_RE = re.compile(r"\b(?:evening|shaam|sham)\b|शाम|மாலை", re.IGNORECASE)

# Multilingual per-script synonym sets for Stage 2 fact checks
_INVALID_PIN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "en": ("invalid", "not serviceable", "unserviceable", "incorrect", "wrong", "cannot deliver", "can't deliver", "unavailable"),
    "hinglish": ("galat", "invalid", "unserviceable", "nahi", "nhi", "serviceable nahi", "sahi nahi"),
    "hi": ("अमान्य", "अनुपलब्ध", "गलत", "उपलब्ध नहीं", "सेवा"),
    "ta": ("தவறானது", "சேவை", "கிடையாது", "இல்லை", "தவறு"),
}

_SLOT_PASSED_SYNONYMS: dict[str, tuple[str, ...]] = {
    "en": ("passed", "closed", "over", "missed", "unavailable", "not available", "ended", "elapsed"),
    "hinglish": ("nikal", "band", "khatam", "nahi", "nhi", "available"),
    "hi": ("निकल", "बंद", "समाप्त", "उपलब्ध", "नहीं"),
    "ta": ("கடந்து", "முடிந்து", "இல்லை", "கிடையாது"),
}

_SLOT_NAME_SYNONYMS: dict[str, tuple[str, ...]] = {
    "morning": ("morning", "subah", "सुबह", "காலை"),
    "afternoon": ("afternoon", "dopahar", "दोपहर", "மதியம்"),
    "evening": ("evening", "shaam", "sham", "शाम", "மாலை"),
}

_ADDRESS_FIELD_SYNONYMS: dict[str, tuple[str, ...]] = {
    "line1": (
        "flat", "house", "door", "plot", "building", "address", "number", "no.",
        "ghar", "makaan", "makan", "pata",
        "घर", "फ्लैट", "मकान", "पता",
        "வீடு", "வீட்டு", "பிளாட்", "கதவு", "முகவரி",
    ),
    "landmark": (
        "landmark", "nearby", "near", "paas", "pas", "nishani",
        "लैंडमार्क", "नज़दीकी", "नजदीकी", "पास",
        "அடையாளம்", "அருகிலுள்ள", "அருகில்",
    ),
    "pincode": (
        "pincode", "pin", "zip", "6-digit", "6 digit",
        "पिनकोड", "पिन",
        "பின்கோடு", "பின்",
    ),
    "city": (
        "city", "shahar", "shehar", "town",
        "शहर",
        "நகரம்",
    ),
}


def detect_language(text: str, fallback: str = "en") -> str:
    """Detects exact script/language to mirror the customer's reply script (AUD-39)."""
    safe_fallback = fallback if fallback in {"en", "hinglish", "hi", "ta"} else "en"
    if _TAMIL_RE.search(text):
        return "ta"
    if _DEVANAGARI_RE.search(text):
        return "hi"
    raw_words = re.findall(r"[a-zA-Z]+", text.lower())
    words = set(raw_words)
    if not words:
        return safe_fallback
    if words <= _NEUTRAL_ACK_WORDS:
        return safe_fallback
    if words & _STRONG_HINGLISH_MARKERS:
        return "hinglish"
    if len(words & _WEAK_HINGLISH_MARKERS) >= 2:
        return "hinglish"
    # Keep the conversation language for pure Latin STOP phrases (e.g. "please stop", "stop messaging")
    if is_opt_out_message(text):
        return safe_fallback
    # Keep the conversation language for very short Latin answers (e.g. "Bengaluru", "Pune", "SBI ATM")
    if safe_fallback != "en" and len(raw_words) <= 2 and not (words & _EXPLICIT_ENGLISH_WORDS):
        return safe_fallback
    return "en"


def has_english_only_lead_in(text: str) -> bool:
    """Returns True when a Hinglish reply opens with a pure English sentence (no Roman-Hindi markers)."""
    if not text or not text.strip():
        return False
    for part in re.split(r"[.!?।;\n]+", text.strip()):
        words = re.findall(r"[a-zA-Z]+", part.lower())
        if len(words) < 3:
            continue
        return not (set(words) & _HINGLISH_REPLY_MARKERS)
    return False


def _is_ascii_letter(ch: str) -> bool:
    return ("A" <= ch <= "Z") or ("a" <= ch <= "z")


def _is_allowed_script_char(ch: str, lang: str) -> bool:
    cat = unicodedata.category(ch)
    if cat[0] not in ("L", "M"):
        return True
    if _is_ascii_letter(ch):
        return True
    cp = ord(ch)
    if lang == "ta":
        return 0x0B80 <= cp <= 0x0BFF
    if lang == "hi":
        return 0x0900 <= cp <= 0x097F
    return 0x00C0 <= cp <= 0x00FF


def verify_script_match(text: str, lang: str) -> bool:
    """Ensures generated text uses only the expected script (plus ASCII Latin/brand tokens)."""
    if not text or not text.strip():
        return False
    if lang == "hi":
        return bool(_DEVANAGARI_RE.search(text)) and all(_is_allowed_script_char(ch, "hi") for ch in text)
    if lang == "ta":
        return bool(_TAMIL_RE.search(text)) and all(_is_allowed_script_char(ch, "ta") for ch in text)
    if lang in {"en", "hinglish"}:
        return all(_is_allowed_script_char(ch, lang) for ch in text)
    return True


def verify_verbalized_reply(
    reply_text: str,
    *,
    lang: str,
    outcome_code: str,
    verified_facts: dict[str, Any],
    missing_fields: list[str] | None = None,
) -> tuple[bool, str | None]:
    """
    Multilingual script-invariant fact & safety validator for non-confirmation Stage 2 replies.
    Normalizes Indic digits (Devanagari/Tamil -> ASCII) before numeric anchor checks.
    """
    cleaned = (reply_text or "").strip()
    if not cleaned:
        return False, "empty_reply"
    if PLACEHOLDER_TOKEN_RE.search(cleaned):
        return False, "placeholder_token_leak"
    if violates_no_promise_policy(cleaned):
        return False, "no_promise_violation"
    if not verify_script_match(cleaned, lang):
        return False, "script_mismatch"

    norm_lower = normalize_indic_digits(cleaned).lower()
    lang_key = lang if lang in _INVALID_PIN_SYNONYMS else "en"

    if outcome_code == "invalid_pincode":
        pin = normalize_indic_digits(str(verified_facts.get("pincode") or "")).strip()
        if pin and pin not in norm_lower:
            return False, "missing_pincode_fact"
        if not any(syn in norm_lower for syn in _INVALID_PIN_SYNONYMS[lang_key]):
            return False, "missing_invalid_pin_synonym"

    elif outcome_code == "slot_passed":
        if not any(syn in norm_lower for syn in _SLOT_PASSED_SYNONYMS[lang_key]):
            return False, "missing_slot_passed_synonym"
        open_today = verified_facts.get("open_today") or []
        if open_today:
            has_open = any(
                any(w in norm_lower for w in _SLOT_NAME_SYNONYMS.get(s, (s,)))
                for s in open_today
            )
            if not has_open:
                return False, "missing_open_slot_fact"
        else:
            req_days = verified_facts.get("valid_day_numbers") or []
            if req_days and not any(re.search(rf"\b0?{int(d)}\b", norm_lower) for d in req_days):
                return False, "missing_date_fact"

    elif outcome_code == "pick_date_slot":
        has_date_word = any(
            w in norm_lower for w in ("date", "day", "tarikh", "din", "तारीख", "दिन", "தேதி", "நாள்")
        )
        req_days = verified_facts.get("valid_day_numbers") or []
        has_day_num = any(re.search(rf"\b0?{int(d)}\b", norm_lower) for d in req_days)
        has_slot_word = any(
            w in norm_lower
            for w in (
                "slot", "time", "samay", "morning", "afternoon", "evening",
                "subah", "dopahar", "shaam", "समय", "सुबह", "दोपहर", "शाम",
                "நேரம்", "காலை", "மதியம்", "மாலை",
            )
        )
        if not has_slot_word:
            return False, "missing_date_slot_fact"
        if missing_fields != ["slot"] and not (has_date_word or has_day_num):
            return False, "missing_date_slot_fact"

    elif outcome_code == "missing_address_fields" and missing_fields:
        for f in missing_fields:
            syns = _ADDRESS_FIELD_SYNONYMS.get(f)
            if syns and not any(s in norm_lower for s in syns):
                return False, f"missing_field_mention:{f}"

    return True, None


def now_ist() -> datetime:
    return datetime.now(IST)


def today_ist() -> date:
    return now_ist().date()


def valid_reattempt_dates(ref_date: date | None = None) -> list[date]:
    """Returns valid non-Sunday dates from today to +3 days ahead in IST."""
    base = ref_date or today_ist()
    return [base + timedelta(days=d) for d in range(0, 4) if (base + timedelta(days=d)).weekday() != 6]


def available_slots_for_date(target: date, current_ist: datetime | None = None) -> list[str]:
    """Returns delivery slots still open for `target` in IST (AUD-14)."""
    now = current_ist or now_ist()
    if target > now.date():
        return ["morning", "afternoon", "evening"]
    if target < now.date():
        return []
    return [s for s, cutoff in SLOT_CUTOFF_HOURS_IST.items() if now.hour < cutoff]


@dataclass
class DateValidationResult:
    valid: bool
    date_iso: str | None = None
    sunday_shifted: bool = False
    original_was_sunday: bool = False
    reason: str | None = None


def validate_reattempt_date(
    *,
    day_offset: int | None = None,
    explicit_date: str | None = None,
    slot: str | None = None,
    ref_date: date | None = None,
    current_ist: datetime | None = None,
) -> DateValidationResult:
    """
    Enforces Dellivery constraints:
      - Today to +3 days ahead (IST), strictly NO Sundays
      - Same-day slot cutoffs in IST when `slot` is provided (morning < 12:00, afternoon < 16:00, evening < 20:00)
    """
    ist_now = current_ist or now_ist()
    base = ref_date or ist_now.date()
    target: date | None = None

    if day_offset is not None:
        target = base + timedelta(days=int(day_offset))
    elif explicit_date:
        try:
            target = date.fromisoformat(explicit_date.strip()[:10])
        except ValueError:
            return DateValidationResult(valid=False, reason="invalid_date_format")
    else:
        return DateValidationResult(valid=False, reason="missing_date")

    delta = (target - base).days
    if delta < 0 or delta > 3:
        return DateValidationResult(valid=False, reason="out_of_window")

    if target.weekday() == 6:  # Sunday
        monday = target + timedelta(days=1)
        if (monday - base).days <= 3:
            return DateValidationResult(
                valid=True,
                date_iso=monday.isoformat(),
                sunday_shifted=True,
                original_was_sunday=True,
                reason="sunday_not_allowed_shifted_to_monday",
            )
        return DateValidationResult(
            valid=False,
            original_was_sunday=True,
            reason="sunday_not_allowed",
        )

    norm_slot = normalize_slot(slot)
    if norm_slot and target == base and (ref_date is None or current_ist is not None):
        cutoff_hour = SLOT_CUTOFF_HOURS_IST.get(norm_slot)
        if cutoff_hour is not None and ist_now.hour >= cutoff_hour:
            return DateValidationResult(
                valid=False,
                date_iso=target.isoformat(),
                reason="slot_already_passed",
            )

    return DateValidationResult(valid=True, date_iso=target.isoformat())


def normalize_slot(slot: str | None) -> str | None:
    if not slot:
        return None
    s = slot.strip().lower()
    if s in {"morning", "subah", "सुबह", "காலை", "am"}:
        return "morning"
    if s in {"afternoon", "dopahar", "दोपहर", "மதியம்", "noon"}:
        return "afternoon"
    if s in {"evening", "shaam", "sham", "शाम", "மாலை", "pm"}:
        return "evening"
    return None


def extract_candidate_pincode(text: str) -> str | None:
    """Extracts a pincode candidate — including malformed 5-digit or Indic-digit ones."""
    norm = normalize_indic_digits(text)
    m = _PINCODE_CONTEXT_RE.search(norm)
    if m:
        return m.group(1)
    m6 = _PINCODE_6_RE.search(norm)
    if m6:
        return m6.group(1)
    m_any = _ANY_5_TO_7_DIGIT_RE.search(norm)
    if m_any:
        return m_any.group(1)
    return None


@dataclass
class PincodeCheckResult:
    pincode: str
    valid: bool
    serviceable: bool
    reason: str | None = None


async def verify_pincode_serviceability(
    tms_client: TMSClient,
    api_key: str,
    pincode: str,
) -> PincodeCheckResult:
    """Deterministic format check + live GET /v1/pincodes/{pincode} check."""
    cleaned = normalize_indic_digits(pincode).strip()
    if not re.fullmatch(r"[1-9]\d{5}", cleaned):
        return PincodeCheckResult(
            pincode=cleaned, valid=False, serviceable=False, reason="invalid_6_digit_format"
        )
    try:
        res = await tms_client.check_pincode(api_key, cleaned)
        is_valid = bool(res.get("valid", False))
        is_serviceable = bool(res.get("serviceable", False))
        return PincodeCheckResult(
            pincode=cleaned,
            valid=is_valid,
            serviceable=is_serviceable,
            reason=None if (is_valid and is_serviceable) else "unserviceable_pincode",
        )
    except TMSClientError as exc:
        if exc.status_code in (400, 404, 422):
            return PincodeCheckResult(
                pincode=cleaned, valid=False, serviceable=False, reason="unserviceable_pincode"
            )
        raise


_NON_ADDR_FILLER_WORDS = {
    "sorry", "excuse", "oops", "my", "bad", "it", "is", "its", "it's", "this", "that",
    "hai", "hain", "he", "ji", "sir", "madam", "maam", "please", "pls", "kindly", "thanks",
    "thank", "you", "ok", "okay", "yes", "yeah", "haan", "han", "theek", "thik",
    "maaf", "kijiye", "kripya", "pin", "pincode", "zip", "no", "not", "actually", "corrected",
    "correct", "wrong", "new", "address", "update", "updated", "mera", "meri", "yeh", "ye",
    "माफ़", "माफ", "कीजिए", "कृपया", "है", "हैं", "यह", "पिनकोड", "पिन", "नया", "सही", "जी",
    "மன்னிக்கவும்", "அது", "இது", "பின்கோடு", "பின்", "தயவுசெய்து", "புதிய", "சரி",
}


def _has_address_shape(candidate: str) -> bool:
    """True when text resembles an address line1 (unit, building keyword, comma-separated building/locality, or digits+street)."""
    if not candidate or len(candidate.strip()) < 5:
        return False
    if _UNIT_START_RE.search(candidate) or _BUILDING_KEYWORD_RE.search(candidate) or _DIGITS_STREET_RE.search(candidate):
        return True
    cleaned = re.sub(r"(?:pin(?:code)?|पिनकोड|பின்கோடு)?[\s:\-]*\b\d{4,7}\b", "", candidate, flags=re.IGNORECASE)
    raw_parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if len(raw_parts) < 2 or len(cleaned.strip()) < 8:
        return False
    meaningful_parts = 0
    for part in raw_parts:
        words = [w.lower() for w in re.findall(r"[A-Za-z\u0900-\u097F\u0B80-\u0BFF]+", part)]
        substantive = [w for w in words if w not in _NON_ADDR_FILLER_WORDS and len(w) >= 2]
        if substantive:
            meaningful_parts += 1
    return meaningful_parts >= 2


def _is_non_address_message(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if is_opt_out_message(stripped):
        return True
    if _QUESTION_HINT_RE.search(stripped):
        return True
    low_words = set(re.findall(r"[A-Za-z\u0900-\u097F\u0B80-\u0BFF]+", stripped.lower()))
    if low_words and low_words <= _ACK_ONLY_SET:
        return True
    # Date/slot-only reply (e.g., "tomorrow evening")
    d_off, sl = extract_reattempt_parts(stripped)
    if (d_off is not None or sl is not None) and not _BUILDING_KEYWORD_RE.search(stripped) and not _UNIT_START_RE.search(stripped):
        return True
    return False


def _strip_trailing_non_address_sentences(body: str) -> str:
    """Strips pincode+tail and trailing slot/question sentences from fallback address line1."""
    cleaned = _ADDR_MID_PIN_AND_TAIL_RE.sub("", body)
    cleaned = _ADDR_PIN_TAIL_RE.sub("", cleaned).strip(" ,.")
    sents = re.split(r"(?<=[.।!?;])\s+", cleaned)
    while len(sents) > 1:
        tail = sents[-1].strip(" ,.")
        if (
            not _UNIT_START_RE.search(tail)
            and not _BUILDING_KEYWORD_RE.search(tail)
            and (extract_reattempt_parts(tail) != (None, None) or _QUESTION_HINT_RE.search(tail))
        ):
            sents.pop()
        else:
            break
    return " ".join(sents).strip(" ,.")


def extract_address_parts(
    raw_text: str,
    *,
    allow_freeform: bool = False,
) -> tuple[str | None, str | None, str | None]:
    """
    Deterministic fallback extractor for (line1, landmark, pincode) across
    English, Hinglish, Hindi Devanagari, and Tamil messages.
    When allow_freeform=True (active address_update context), accepts freeform line1 only
    if the message is not a question/ack/date-only/stop and matches an address shape.
    """
    text = raw_text.strip()
    pincode = extract_candidate_pincode(text)

    without_pin = _ADDR_PIN_TAIL_RE.sub("", normalize_indic_digits(text)).strip().rstrip(",.")

    landmark: str | None = None
    body = without_pin
    m_post = _LANDMARK_POST_RE.search(without_pin)
    m_pre = _LANDMARK_PRE_RE.search(without_pin)

    if m_post:
        landmark = m_post.group(1).strip(" ,.-—–")
        body = (without_pin[: m_post.start()] + without_pin[m_post.end() :]).strip(" ,.-—–")
    elif m_pre:
        landmark_raw = re.split(r"\s+-\s+", m_pre.group(1))[0]
        landmark = landmark_raw.strip(" ,.-—–")
        body = (without_pin[: m_pre.start()] + without_pin[m_pre.end() :]).strip(" ,.-—–")

    body = _strip_trailing_non_address_sentences(body)

    line1: str | None = None
    m_unit = _UNIT_START_RE.search(body)
    if m_unit:
        line1 = body[m_unit.start() :].strip(" ,.:")
    elif landmark:
        parts = re.split(r"[.।:?!—–]\s*", body)
        candidate = parts[-1].strip(" ,.")
        if _has_address_shape(candidate) and not _QUESTION_HINT_RE.search(candidate):
            line1 = candidate
    elif allow_freeform and not _is_non_address_message(text):
        parts = re.split(r"[.।:?!—–]\s*", body)
        candidate = parts[-1].strip(" ,.")
        if _has_address_shape(candidate):
            line1 = candidate

    return line1 or None, landmark or None, pincode


def extract_weekday_date(raw_text: str, *, ref_date: date | None = None) -> str | None:
    """
    Deterministically parses weekday names across EN/Hinglish/HI/TA into a concrete ISO date.
    Returns YYYY-MM-DD (next occurrence 0..6 days ahead, or +7 when 'next <same weekday>' is used).
    """
    cleaned = _NEGATED_DAY_OR_SLOT_RE.sub(" ", raw_text or "")
    base = ref_date or today_ist()
    for target_wd, pattern in _WEEKDAY_PATTERNS:
        if pattern.search(cleaned):
            delta = (target_wd - base.weekday()) % 7
            if delta == 0 and _NEXT_WEEK_MOD_RE.search(cleaned):
                delta = 7
            return (base + timedelta(days=delta)).isoformat()
    return None


def extract_city_from_text(raw_text: str) -> str | None:
    """Deterministic fallback extractor for major Indian cities across EN/Hinglish/HI/TA."""
    text = raw_text or ""
    last_city: str | None = None
    last_pos = -1
    for canonical, pattern in _KNOWN_INDIAN_CITIES:
        for m in pattern.finditer(text):
            if m.start() >= last_pos:
                last_pos = m.start()
                last_city = canonical
    return last_city


def pincode_region_changed(old_pincode: str | None, new_pincode: str | None) -> bool:
    """Returns True when the 2-digit postal region differs (e.g. Mumbai 400xxx vs Pune 411xxx)."""
    old_digits = normalize_indic_digits(old_pincode or "").strip()
    new_digits = normalize_indic_digits(new_pincode or "").strip()
    if len(old_digits) < 2 or len(new_digits) < 2:
        return False
    return old_digits[:2] != new_digits[:2]


def extract_reattempt_parts(
    raw_text: str, *, ref_date: date | None = None
) -> tuple[int | None, str | None]:
    """
    Word-bounded, negation-aware fallback extractor for (day_offset, slot) across
    English, Hinglish, Hindi Devanagari, and Tamil — including weekday names (AUD-39).
    """
    cleaned = _NEGATED_DAY_OR_SLOT_RE.sub(" ", raw_text or "")

    day_offset: int | None = None
    if _DAY2_RE.search(cleaned):
        day_offset = 2
    elif _DAY1_RE.search(cleaned):
        day_offset = 1
    elif _DAY0_RE.search(cleaned):
        day_offset = 0
    else:
        wk_iso = extract_weekday_date(cleaned, ref_date=ref_date)
        if wk_iso is not None:
            base = ref_date or today_ist()
            day_offset = (date.fromisoformat(wk_iso) - base).days

    slot: str | None = None
    if _SLOT_MORNING_RE.search(cleaned):
        slot = "morning"
    elif _SLOT_AFTERNOON_RE.search(cleaned):
        slot = "afternoon"
    elif _SLOT_EVENING_RE.search(cleaned):
        slot = "evening"

    return day_offset, slot
