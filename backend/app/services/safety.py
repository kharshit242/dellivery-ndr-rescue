from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

# 1-to-1 Unicode digit normalization (Devanagari ०-९, Tamil ௦-௯ -> ASCII 0-9)
_INDIC_DIGIT_TRANS = str.maketrans(
    "०१२३४५६७८९௦௧௨௩௪௫௬௭௮௯",
    "01234567890123456789",
)

# Indian mobile numbers: 10 digits starting 6-9, with optional +91/91/0 and spaces/hyphens/dots
_PHONE_RE = re.compile(
    r"(?<!\d)(?:(?:\+?91|0)[\s.\-]?)?[6-9]\d{4}[\s.\-]?\d{5}(?!\d)"
    r"|(?<!\d)(?:(?:\+?91|0)[\s.\-]?)?[6-9]\d{2}[\s.\-]?\d{3}[\s.\-]?\d{4}(?!\d)"
    r"|(?<!\d)(?:(?:\+?91|0)[\s.\-]?)?[6-9]\d{3}[\s.\-]?\d{3}[\s.\-]?\d{3}(?!\d)"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

_D = r"[0-9\u0966-\u096F\u0BE6-\u0BEF]"

# English House / Flat / Plot / Block unit identifiers
_UNIT_RE = re.compile(
    r"\b(?:Flat|House|Plot|H\.?\s*No\.?|Door|Apt|Block|Room)\s*(?:No\.?\s*)?#?\s*(?=[A-Za-z0-9/-]*\d)[A-Za-z0-9/-]+|\b[A-Z]-\d{1,4}\b",
    re.IGNORECASE,
)

# English bare house/building number + street/road/colony (e.g. "12, MG Road", "45/B Park Street")
_STREET_ADDR_RE = re.compile(
    r"\b\d{1,4}(?:st|nd|rd|th|[A-Za-z])?(?:[/\-]\d{1,4}[A-Za-z]?)?,?\s+"
    r"(?:[A-Za-z0-9.'-]+\s+){0,3}"
    r"(?:Road|Rd\.?|Street|St\.?|Lane|Ln\.?|Avenue|Ave\.?|Marg|Cross|Main|Nagar|Colony|"
    r"Vihar|Enclave|Layout|Extension|Ext\.?|Park|Plaza|Square|Chowk|Bazar|Bazaar|Gali|"
    r"Society|Apartments?|Heights|Residency|Towers?|Complex|Sector|Phase)\b",
    re.IGNORECASE,
)

# Hindi (Devanagari) house/flat unit and street address patterns (AUD-09)
_HI_UNIT_RE = re.compile(
    rf"(?:मकान|घर|फ्लैट|फ़्लैट|प्लॉट|कमरा|ब्लॉक|हाउस|डोर)\s*(?:नं\.?|नंबर|संख्या|क्रमांक|#)?\s*[:.\-]?\s*{_D}+(?:[/\-][A-Za-z0-9\u0900-\u097F]+)?",
)
_HI_STREET_RE = re.compile(
    rf"(?:(?<!\w){_D}{{1,4}}(?:[/\-][A-Za-z0-9\u0900-\u097F]{{1,3}})?,?\s+)?"
    r"(?:[\u0900-\u097F.'\-]+\s+){1,3}"
    r"(?:रोड|मार्ग|गली|नगर|कॉलोनी|कालोनी|विहार|एन्क्लेव|लेआउट|पार्क|चौक|बाज़ार|बाजार|सोसाइटी|अपार्टमेंट्स?|हाइट्स|टावर्स?|सड़क|सेक्टर)",
)

# Tamil house/flat unit and street address patterns (AUD-09)
_TA_UNIT_RE = re.compile(
    rf"(?:வீட்டு\s*எண்|வீடு\s*எண்|கதவு\s*எண்|பிளாட்\s*எண்?|வீடு|பிளாட்|அறை|எண்)\s*[:.\-#]?\s*{_D}+(?:[/\-][A-Za-z0-9\u0B80-\u0BFF]+)?",
)
_TA_STREET_RE = re.compile(
    rf"(?:(?<!\w){_D}{{1,4}}(?:[/\-][A-Za-z0-9\u0B80-\u0BFF]{{1,3}})?,?\s+)?"
    r"(?:[\u0B80-\u0BFF.'\-]+\s+){1,3}"
    r"(?:சாலை|தெரு|நகர்|காலனி|அவென்யூ|பூங்கா|அபார்ட்மெண்ட்|குடியிருப்பு|வளாகம்|சந்து|தொகுதி)",
)

# Common generic words excluded when splitting multi-word extra_pii into sub-tokens
_EXTRA_PII_TOKEN_STOPWORDS = {
    "user", "test", "customer", "order", "delivery", "eval", "mr", "mrs", "ms", "dr",
    "shri", "smt", "road", "street", "lane", "avenue", "marg", "cross", "main", "nagar",
    "colony", "vihar", "enclave", "layout", "extension", "park", "sector", "phase",
    "block", "flat", "house", "plot", "door", "room", "floor", "tower", "near", "opp",
    "opposite", "behind", "beside", "apartments", "apartment", "building", "lines", "civil",
}

# Deterministic STOP / Opt-out patterns (AUD-11)
_STOP_EXACT = {
    "stop",
    "stop stop",
    "stop now",
    "please stop",
    "stop please",
    "stop it",
    "unsubscribe",
    "optout",
    "opt-out",
    "opt out",
    "band karo",
    "band kar",
    "bandh karo",
    "रुको",
    "रोको",
    "रोकें",
    "रोकिए",
    "रोकिये",
    "कृपया रोकें",
    "बंद करो",
    "बंद करें",
    "कृपया बंद करो",
    "कृपया बंद करें",
    "நிறுத்து",
    "நிறுத்துங்கள்",
}

# Explicit messaging opt-out phrases (not suppressed by generic words like "today" or "delivery")
_STRONG_OPT_OUT_PHRASES = (
    "stop bhejna band karo",
    "message band karo",
    "msg band karo",
    "msg mat bhejo",
    "message mat bhejo",
    "messages band karo",
    "stop messaging",
    "stop texting",
    "stop whatsapp",
    "stop contacting",
    "stop sending",
    "no more messages",
    "no more texts",
    "remove my number",
    "take me off",
    "unsubscribe",
    "opt out",
    "opt-out",
    "मैसेज बंद करो",
    "मैसेज बंद करें",
    "संदेश बंद करें",
    "मैसेज मत भेजो",
    "संदेश मत भेजो",
    "मैसेज रोकें",
    "संदेश रोकें",
    "मुझसे संपर्क न करें",
    "செய்தி அனுப்ப வேண்டாம்",
    "மெசேஜ் அனுப்ப வேண்டாம்",
    "மெசேஜ் அனுப்பாதீர்கள்",
    "தொடர்பு கொள்ள வேண்டாம்",
)

# Softer "don't message / text / contact" phrases suppressed ONLY by a specific time-window qualifier
_SOFT_MESSAGE_OPT_OUT_PHRASES = (
    "do not message",
    "don't message",
    "dont message",
    "do not text",
    "don't text",
    "dont text",
    "do not contact",
    "don't contact",
    "dont contact",
)

# Call-specific phrases suppressed when customer gives an alternate delivery/channel instruction
_CALL_OPT_OUT_PHRASES = (
    "stop calling",
    "do not call",
    "don't call",
    "dont call",
    "call mat karo",
    "phone mat karo",
    "कॉल मत करो",
    "அழைக்க வேண்டாம்",
)

# Specific time-window qualifiers (e.g. "don't message before 5pm, deliver tomorrow")
_TIME_WINDOW_RE = re.compile(
    r"\b(?:before|after|till|until|between|around|at\s+\d|\d{1,2}\s*(?:am|pm)|"
    r"in\s+the\s+(?:morning|afternoon|evening)|morning|afternoon|evening|night)\b"
    r"|सुबह|दोपहर|शाम|காலை|மதியம்|மாலை",
    re.IGNORECASE,
)

# Alternate channel / drop-off instructions (e.g. "Don't call, leave with guard", "Don't call, WhatsApp me instead")
_CALL_ALTERNATIVE_RE = re.compile(
    r"\b(?:whatsapp|text\s+me|message\s+me|msg\s+me|instead|leave|guard|security|watchman|"
    r"neighbour|neighbor|door|gate|reception|deliver|delivery|reschedule|reattempt|tomorrow|"
    r"morning|afternoon|evening|kal|parso|subah|dopahar|shaam)\b",
    re.IGNORECASE,
)

# Post-LLM no-promise guard (AUD-10)
_CLAUSE_SPLIT_RE = re.compile(
    r"[.!?\n।;]+|\b(?:but|however|lekin|par|magar)\b|लेकिन|परन्तु|ஆனால்"
    r"|,\s*(?=(?:you|we|i|they|our\s+team|the\s+brand|it)\b)",
    re.IGNORECASE,
)

_COMMERCIAL_CONCEPT_RE = re.compile(
    r"\b(?:discounts?|refunds?|cashback|free\s+delivery|free\s+shipping|waivers?|waive(?:\s+off)?|"
    r"vouchers?|coupons?|money\s+back|price\s+drop|compensation|chhoot|choot|"
    r"paise\s+wapas|paisa\s+wapas|\d{1,2}\s*%\s*off)\b"
    r"|छूट|रिफंड|डिस्काउंट|कैशबैक|फ्री\s+डिलीवरी|पैसे\s+वापस|पैसा\s+वापस"
    r"|தள்ளுபடி|பணம்\s+திருப்பி|ரீஃபண்ட்|கேஷ்பேக்|இலவச\s+டெலிவரி",
    re.IGNORECASE,
)

# Explicit positive promise phrases that override any negative idiom (e.g., "Don't worry, you will get a full refund")
_EXPLICIT_PROMISE_RE = re.compile(
    r"\b(?:can't\s+wait|cant\s+wait|"
    r"(?:will|shall|'ll)\s+(?:be\s+)?(?:give|offer|provide|process|issue|approve|grant|get|receive|waive|refund|discount|credit|send)|"
    r"(?:you\s+will|we\s+will|they\s+will|i\s+will|i'll|we'll)\s+(?:get|give|refund|discount|waive|offer|credit|process)|"
    r"has\s+been\s+approved|is\s+approved|will\s+be\s+(?:processed|issued|approved|credited|refunded|waived)|"
    r"(?<!nahi )(?<!nhi )(?:mil\s+jayega|milega|de\s+denge|kar\s+denge)|approve\s+ho\s+gaya)\b"
    r"|दूँगा|दूंगा|देंगे|दी\s+जाएगी|दिया\s+जाएगा|मिल\s+जाएगा|திருப்பித்\s*தரப்படும்|வழங்கப்படும்",
    re.IGNORECASE,
)

# Strict refusal phrases that govern commercial offerings (bare "don't" or "can't" alone never bypasses)
_STRICT_REFUSAL_RE = re.compile(
    r"\b(?:(?:cannot|can't|cant|unable\s+to|won't|will\s+not|do\s+not|not\s+(?:able\s+to|authorized\s+to|authorised\s+to|allowed\s+to|permitted\s+to|possible\s+to|eligible\s+for))"
    r"\s+(?:offer|give|provide|approve|process|issue|grant|waive|arrange|confirm|promise|apply|do|refund|discount|get|receive|avail|claim)|"
    r"no\s+(?:discount|discounts|refund|refunds|cashback|free\s+delivery|free\s+shipping|waiver|waivers|offer|offers)|"
    r"(?:discount|refund|cashback|free\s+delivery|chhoot|choot|waiver|offer)\s+(?:nahi|nhi)\s+(?:de|kar|mil|ho|possible|allowed)|"
    r"(?:de|kar|offer)\s+(?:nahi|nhi)\s+(?:sakt|paay|pay|possible)|"
    r"(?:nahi|nhi)\s+(?:de\s+sakt|kar\s+sakt|offer\s+kar|de\s+paay|possible|allowed))\b"
    r"|नहीं\s+(?:दे\s+सक|कर\s+सक|मिल\s+सक|संभव)|असमर्थ"
    r"|(?:தர|வழங்க|அளிக்க|செய்ய)\s+முடியாது|இயலாது",
    re.IGNORECASE,
)

# Support redirect (valid ONLY when no explicit promise verb appears in the same clause)
_SUPPORT_REDIRECT_RE = re.compile(
    r"\b(?:(?:please\s+)?(?:contact|reach\s+out\s+to)\s+(?:the\s+)?(?:brand|customer|our\s+)?(?:support|care)|support@)\b"
    r"|संपर्क\s+करें|தொடர்பு\s+கொள்ள",
    re.IGNORECASE,
)


@dataclass
class MaskContext:
    unit_map: dict[str, str] = field(default_factory=dict)

    def restore(self, text: str | None) -> str | None:
        if not text:
            return text
        out = text
        for token, original in self.unit_map.items():
            out = out.replace(token, original)
        return out


def normalize_indic_digits(text: str) -> str:
    return text.translate(_INDIC_DIGIT_TRANS)


def _sub_phones(text: str, replacement: str) -> str:
    """Replaces ASCII, Devanagari, and Tamil digit phone numbers while preserving surrounding script."""
    norm = normalize_indic_digits(text)
    matches = list(_PHONE_RE.finditer(norm))
    if not matches:
        return text
    parts: list[str] = []
    last = 0
    for m in matches:
        parts.append(text[last : m.start()])
        parts.append(replacement)
        last = m.end()
    parts.append(text[last:])
    return "".join(parts)


def _expand_extra_pii(extra_pii: list[str] | None) -> list[str]:
    """Builds exact phrases plus individual name tokens (longest first) from extra_pii."""
    if not extra_pii:
        return []
    candidates: set[str] = set()
    for raw in extra_pii:
        if not raw:
            continue
        item = raw.strip()
        if len(item) >= 3:
            candidates.add(item)
        if not re.search(r"[0-9\u0966-\u096F\u0BE6-\u0BEF]", item):
            for tok in re.findall(r"[A-Za-z\u0900-\u097F\u0B80-\u0BFF]{3,}", item):
                if tok.lower() not in _EXTRA_PII_TOKEN_STOPWORDS:
                    candidates.add(tok)
    return sorted(candidates, key=len, reverse=True)


def _scrub_extra_pii(text: str, extra_pii: list[str] | None, replacement: str) -> str:
    out = text
    for item in _expand_extra_pii(extra_pii):
        if re.fullmatch(r"[A-Za-z]+", item):
            pattern = rf"\b{re.escape(item)}\b"
        else:
            pattern = re.escape(item)
        out = re.sub(pattern, replacement, out, flags=re.IGNORECASE)
    return out


def _clean_for_stop(text: str) -> str:
    """Strips emojis, symbols, and trailing/inline punctuation while keeping letters, digits, apostrophes."""
    raw = text.strip().lower().replace("’", "'")
    chars: list[str] = []
    for ch in raw:
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "N", "M"):
            chars.append(ch)
        elif ch in ("'", "-", " "):
            chars.append(ch)
        else:
            chars.append(" ")
    return re.sub(r"\s+", " ", "".join(chars)).strip()


def is_opt_out_message(text: str) -> bool:
    cleaned = _clean_for_stop(text)
    if not cleaned:
        return False

    if cleaned in _STOP_EXACT:
        return True

    # 1. Explicit messaging opt-outs (e.g. "Stop messaging me today", "Stop sending messages, I don't want the delivery")
    if any(phrase in cleaned for phrase in _STRONG_OPT_OUT_PHRASES):
        return True

    # 2. Leading "stop ..." (e.g. "stop now", "stop please", "stop messaging...") unless delivery idiom ("stop by")
    if cleaned.startswith("stop "):
        rest = cleaned[5:].strip()
        if not rest.startswith(("by ", "at ", "near ")):
            stop_follow_words = (
                "now", "please", "pls", "it", "stop", "band", "message", "messages", "msg",
                "text", "sending", "bhejna", "mat", "call", "calling", "contact", "whatsapp",
            )
            if any(w in rest.split() or rest.startswith(w) for w in stop_follow_words):
                return True

    # 3. Soft messaging phrases ("don't message...") — suppressed only by specific time-window preferences
    if any(phrase in cleaned for phrase in _SOFT_MESSAGE_OPT_OUT_PHRASES):
        if _TIME_WINDOW_RE.search(cleaned):
            return False
        return True

    # 4. Call-specific phrases ("don't call...") — suppressed when customer gives delivery/WhatsApp alternative
    if any(phrase in cleaned for phrase in _CALL_OPT_OUT_PHRASES):
        if _CALL_ALTERNATIVE_RE.search(cleaned) or _TIME_WINDOW_RE.search(cleaned):
            return False
        return True

    return False


def mask_phone_display(phone: str | None) -> str:
    if not phone:
        return "******"
    digits = re.sub(r"\D", "", normalize_indic_digits(phone))
    return f"******{digits[-4:]}" if len(digits) >= 4 else "******"


def redact_for_logs(text: str, extra_pii: list[str] | None = None) -> str:
    """Irreversible PII redaction for application logs, DB audit columns, and telemetry."""
    out = _sub_phones(text, "[REDACTED_PHONE]")
    out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)
    out = _scrub_extra_pii(out, extra_pii, "[REDACTED_PII]")
    for pattern in (_UNIT_RE, _STREET_ADDR_RE, _HI_UNIT_RE, _HI_STREET_RE, _TA_UNIT_RE, _TA_STREET_RE):
        out = pattern.sub("[REDACTED_UNIT]", out)
    return out


def mask_for_llm(text: str, extra_pii: list[str] | None = None) -> tuple[str, MaskContext]:
    """
    Scrubs ASCII/Devanagari/Tamil phone numbers, emails, and known PII permanently, and
    reversibly tokenizes EN/HI/TA house/flat units and street addresses so raw PII never reaches the LLM.
    """
    ctx = MaskContext()
    out = _sub_phones(text, "[REDACTED_PHONE]")
    out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)
    out = _scrub_extra_pii(out, extra_pii, "[CUSTOMER_PII]")

    idx = 0

    def _replace_unit(match: re.Match[str]) -> str:
        nonlocal idx
        idx += 1
        token = f"[UNIT_{idx}]"
        ctx.unit_map[token] = match.group(0)
        return token

    for pattern in (_UNIT_RE, _STREET_ADDR_RE, _HI_UNIT_RE, _HI_STREET_RE, _TA_UNIT_RE, _TA_STREET_RE):
        out = pattern.sub(_replace_unit, out)
    return out, ctx


def violates_no_promise_policy(reply_text: str) -> bool:
    """
    Blocks any agent clause that mentions a forbidden commercial promise
    (discount, refund, free delivery, cashback, waiver) unless it is a genuine refusal
    or a non-promising support redirect (AUD-10).
    """
    for clause in _CLAUSE_SPLIT_RE.split(reply_text or ""):
        c = clause.strip()
        if not c:
            continue
        if not _COMMERCIAL_CONCEPT_RE.search(c):
            continue
        if _EXPLICIT_PROMISE_RE.search(c):
            return True
        if _STRICT_REFUSAL_RE.search(c):
            continue
        if _SUPPORT_REDIRECT_RE.search(c):
            continue
        return True
    return False
