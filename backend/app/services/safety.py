from __future__ import annotations

import re
from dataclasses import dataclass, field

# Indian mobile numbers: 10 digits starting 6-9, with optional +91/91/0 and spaces/hyphens/dots
_PHONE_RE = re.compile(
    r"(?<!\d)(?:(?:\+?91|0)[\s.\-]?)?[6-9]\d{4}[\s.\-]?\d{5}(?!\d)"
    r"|(?<!\d)(?:(?:\+?91|0)[\s.\-]?)?[6-9]\d{2}[\s.\-]?\d{3}[\s.\-]?\d{4}(?!\d)"
    r"|(?<!\d)(?:(?:\+?91|0)[\s.\-]?)?[6-9]\d{3}[\s.\-]?\d{3}[\s.\-]?\d{3}(?!\d)"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

# House / Flat / Plot / Block unit identifiers (tokenized before LLM, restored locally)
_UNIT_RE = re.compile(
    r"\b(?:Flat|House|Plot|H\.?\s*No\.?|Door|Apt|Block|Room)\s*#?\s*[A-Za-z0-9/-]+|\b[A-Z]-\d{1,4}\b",
    re.IGNORECASE,
)

# Bare house/building number + street/road/colony (e.g. "12, MG Road", "45/B Park Street")
_STREET_ADDR_RE = re.compile(
    r"\b\d{1,4}(?:st|nd|rd|th|[A-Za-z])?(?:[/\-]\d{1,4}[A-Za-z]?)?,?\s+"
    r"(?:[A-Za-z0-9.'-]+\s+){0,3}"
    r"(?:Road|Rd\.?|Street|St\.?|Lane|Ln\.?|Avenue|Ave\.?|Marg|Cross|Main|Nagar|Colony|"
    r"Vihar|Enclave|Layout|Extension|Ext\.?|Park|Plaza|Square|Chowk|Bazar|Bazaar|Gali|"
    r"Society|Apartments?|Heights|Residency|Towers?|Complex)\b",
    re.IGNORECASE,
)

# Common generic words excluded when splitting multi-word extra_pii into sub-tokens
_EXTRA_PII_TOKEN_STOPWORDS = {
    "user", "test", "customer", "order", "delivery", "eval", "mr", "mrs", "ms", "dr",
    "shri", "smt", "road", "street", "lane", "avenue", "marg", "cross", "main", "nagar",
    "colony", "vihar", "enclave", "layout", "extension", "park", "sector", "phase",
    "block", "flat", "house", "plot", "door", "room", "floor", "tower", "near", "opp",
    "opposite", "behind", "beside", "apartments", "apartment", "building", "lines", "civil",
}

# Deterministic STOP / Opt-out patterns
_STOP_EXACT = {
    "stop",
    "please stop",
    "stop please",
    "stop it",
    "unsubscribe",
    "optout",
    "opt-out",
    "opt out",
    "रुको",
    "बंद करो",
    "நிறுத்து",
    "நிறுத்துங்கள்",
}

_STOP_PHRASES = (
    "stop bhejna band karo",
    "message band karo",
    "msg band karo",
    "msg mat bhejo",
    "message mat bhejo",
    "call mat karo",
    "phone mat karo",
    "stop messaging",
    "stop texting",
    "stop calling",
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
    "do not message",
    "don't message",
    "dont message",
    "do not text",
    "don't text",
    "dont text",
    "do not call",
    "don't call",
    "dont call",
    "do not contact",
    "don't contact",
    "dont contact",
    "मैसेज बंद करो",
    "संदेश बंद करें",
    "मैसेज मत भेजो",
    "संदेश मत भेजो",
    "कॉल मत करो",
    "मुझसे संपर्क न करें",
    "செய்தி அனுப்ப வேண்டாம்",
    "மெசேஜ் அனுப்ப வேண்டாம்",
    "மெசேஜ் அனுப்பாதீர்கள்",
    "அழைக்க வேண்டாம்",
    "தொடர்பு கொள்ள வேண்டாம்",
)

# Qualifiers indicating a delivery time preference (e.g. "don't message before 5pm, deliver tomorrow")
_SCHEDULE_QUALIFIER_RE = re.compile(
    r"\b(?:before|after|till|until|between|around|at\s+\d|\d{1,2}\s*(?:am|pm)|"
    r"morning|afternoon|evening|night|today|tomorrow|deliver|delivery|reschedule|"
    r"reattempt|re-attempt|kal|parso|subah|dopahar|shaam|sham|aaj)\b"
    r"|सुबह|दोपहर|शाम|कल|परसों|आज|காலை|மதியம்|மாலை|நாளை|இன்று",
    re.IGNORECASE,
)

# Post-LLM no-promise guard: Concept + Refusal/Redirect context (no hardcoded verb lists)
_CLAUSE_SPLIT_RE = re.compile(
    r"[.!?\n।;]+|\b(?:but|however|lekin|par|magar)\b|लेकिन|परन्तु|ஆனால்",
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

_REFUSAL_OR_REDIRECT_RE = re.compile(
    r"\b(?:cannot|can't|cant|unable|won't|will\s+not|do\s+not|don't|dont|"
    r"not\s+able|not\s+authorized|not\s+authorised|not\s+allowed|not\s+permitted|not\s+possible|"
    r"no\s+(?:discount|discounts|refund|refunds|cashback|free\s+delivery|waiver|waivers|offer)|"
    r"nahi|nhi|possible\s+nahi|allowed\s+nahi|"
    r"contact\s+(?:the\s+)?(?:brand|customer|our\s+)?(?:support|care)|reach\s+out\s+to|support@)\b"
    r"|नहीं|असमर्थ|संपर्क\s+करें|முடியாது|இயலாது|இல்லை|தொடர்பு\s+கொள்ள",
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
        if not re.search(r"\d", item):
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


def is_opt_out_message(text: str) -> bool:
    raw = text.strip().lower().replace("’", "'")
    cleaned = re.sub(r"[.!?,।]+", "", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return False

    if cleaned in _STOP_EXACT:
        return True

    # Ignore delivery time preferences like "don't message before 5pm, deliver tomorrow"
    if _SCHEDULE_QUALIFIER_RE.search(cleaned):
        return False

    if cleaned.startswith("stop ") and any(
        w in cleaned for w in ("band", "message", "msg", "text", "sending", "bhejna", "mat", "call", "contact", "whatsapp")
    ):
        return True

    return any(phrase in cleaned for phrase in _STOP_PHRASES)


def mask_phone_display(phone: str | None) -> str:
    if not phone:
        return "******"
    digits = re.sub(r"\D", "", phone)
    return f"******{digits[-4:]}" if len(digits) >= 4 else "******"


def redact_for_logs(text: str, extra_pii: list[str] | None = None) -> str:
    """Irreversible PII redaction for application logs, DB audit columns, and telemetry."""
    out = _PHONE_RE.sub("[REDACTED_PHONE]", text)
    out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)
    out = _scrub_extra_pii(out, extra_pii, "[REDACTED_PII]")
    out = _UNIT_RE.sub("[REDACTED_UNIT]", out)
    out = _STREET_ADDR_RE.sub("[REDACTED_UNIT]", out)
    return out


def mask_for_llm(text: str, extra_pii: list[str] | None = None) -> tuple[str, MaskContext]:
    """
    Scrubs phone/email/known PII (including first/last names) permanently and tokenizes
    house/flat units and bare street addresses reversibly so raw PII never reaches the LLM.
    """
    ctx = MaskContext()
    out = _PHONE_RE.sub("[REDACTED_PHONE]", text)
    out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)
    out = _scrub_extra_pii(out, extra_pii, "[CUSTOMER_PII]")

    idx = 0

    def _replace_unit(match: re.Match[str]) -> str:
        nonlocal idx
        idx += 1
        token = f"[UNIT_{idx}]"
        ctx.unit_map[token] = match.group(0)
        return token

    out = _UNIT_RE.sub(_replace_unit, out)
    out = _STREET_ADDR_RE.sub(_replace_unit, out)
    return out, ctx


def violates_no_promise_policy(reply_text: str) -> bool:
    """
    Blocks any agent clause that mentions a forbidden commercial promise
    (discount, refund, free delivery, cashback, waiver) without explicit refusal or support redirect.
    """
    for clause in _CLAUSE_SPLIT_RE.split(reply_text or ""):
        c = clause.strip()
        if not c:
            continue
        if _COMMERCIAL_CONCEPT_RE.search(c) and not _REFUSAL_OR_REDIRECT_RE.search(c):
            return True
    return False