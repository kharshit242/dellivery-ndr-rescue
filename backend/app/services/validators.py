from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.safety import normalize_indic_digits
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
# Ambiguous words that also occur in English ("mat", "band", "hu", "pe", "kaar") -> need >=2 markers total
_WEAK_HINGLISH_MARKERS = {"mat", "band", "hu", "pe", "kaar"}
_NEUTRAL_ACK_WORDS = {"ok", "okay", "k", "kk", "hmm", "hm", "ji", "thx", "ty"}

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
_LANDMARK_PRE_RE = re.compile(
    r"(?:,\s*|\s+)(?:near|landmark|opp\.?|opposite|behind|beside)[\s:\-]+([^,]+)",
    re.IGNORECASE,
)
_LANDMARK_POST_RE = re.compile(
    r"(?:,\s*)([^,]+?)\s+(?:ke\s+paas|ke\s+pas|के\s+पास|அருகில்)\b",
    re.IGNORECASE,
)
_UNIT_START_RE = re.compile(
    r"\b(?:Flat|House|Plot|H\.?\s*No\.?|Door|Apt|Block|Room)\s*(?:No\.?\s*)?#?\s*(?=[A-Za-z0-9/-]*\d)[A-Za-z0-9/-]+|\b[A-Z]-\d{1,4}\b",
    re.IGNORECASE,
)

# Negated date/slot phrases stripped before fallback extraction (AUD-39)
_DAY_OR_SLOT_TOKENS = (
    r"(?:day\s+after\s+tomorrow|tomorrow|tmrw|today|morning|afternoon|evening|"
    r"kal|parso|parson|aaj|subah|dopahar|shaam|sham)"
)
_NEGATED_DAY_OR_SLOT_RE = re.compile(
    rf"\b(?:not|no|never|dont|don't|cannot|can't)\s+(?:in\s+the\s+|on\s+|for\s+)?{_DAY_OR_SLOT_TOKENS}\b"
    rf"|\b{_DAY_OR_SLOT_TOKENS}\s+(?:nahi|nhi|mat)\b"
    rf"|\b{_DAY_OR_SLOT_TOKENS}\s+not\b(?!\s+(?:in\s+the\s+|on\s+|for\s+)?{_DAY_OR_SLOT_TOKENS}\b)"
    r"|(?:कल|परसों|आज|सुबह|दोपहर|शाम)\s*(?:नहीं|मत)",
    re.IGNORECASE,
)

# Word-bounded relative date & slot extractors (prevents "Kalyan Nagar" matching "kal")
_DAY2_RE = re.compile(r"\b(?:day\s+after(?:\s+tomorrow)?|parso|parson)\b|परसों|நாளை\s+மறுநாள்", re.IGNORECASE)
_DAY1_RE = re.compile(r"\b(?:tomorrow|tmrw|kal)\b|(?<!\w)कल(?!\w)|நாளை", re.IGNORECASE)
_DAY0_RE = re.compile(r"\b(?:today|aaj)\b|(?<!\w)आज(?!\w)|இன்று", re.IGNORECASE)

_SLOT_MORNING_RE = re.compile(r"\b(?:morning|subah)\b|सुबह|காலை", re.IGNORECASE)
_SLOT_AFTERNOON_RE = re.compile(r"\b(?:afternoon|dopahar)\b|दोपहर|மதியம்", re.IGNORECASE)
_SLOT_EVENING_RE = re.compile(r"\b(?:evening|shaam|sham)\b|शाम|மாலை", re.IGNORECASE)


def detect_language(text: str, fallback: str = "en") -> str:
    """Detects exact script/language to mirror the customer's reply script (AUD-39)."""
    safe_fallback = fallback if fallback in {"en", "hinglish", "hi", "ta"} else "en"
    if _TAMIL_RE.search(text):
        return "ta"
    if _DEVANAGARI_RE.search(text):
        return "hi"
    words = set(re.findall(r"[a-zA-Z]+", text.lower()))
    if not words:
        return safe_fallback
    if words <= _NEUTRAL_ACK_WORDS:
        return safe_fallback
    if words & _STRONG_HINGLISH_MARKERS:
        return "hinglish"
    if len(words & _WEAK_HINGLISH_MARKERS) >= 2:
        return "hinglish"
    return "en"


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

    # Same-day slot cutoff check (AUD-14)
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


def extract_address_parts(raw_text: str) -> tuple[str | None, str | None, str | None]:
    """
    Deterministic fallback extractor for (line1, landmark, pincode) across
    English, Hinglish, Hindi Devanagari, and Tamil messages.
    """
    text = raw_text.strip()
    pincode = extract_candidate_pincode(text)

    without_pin = _ADDR_PIN_TAIL_RE.sub("", normalize_indic_digits(text)).strip().rstrip(",.")

    landmark: str | None = None
    body = without_pin
    m_post = _LANDMARK_POST_RE.search(without_pin)
    m_pre = _LANDMARK_PRE_RE.search(without_pin)

    if m_post:
        landmark = m_post.group(1).strip(" ,.")
        body = (without_pin[: m_post.start()] + without_pin[m_post.end() :]).strip(" ,.")
    elif m_pre:
        landmark = m_pre.group(1).strip(" ,.")
        body = (without_pin[: m_pre.start()] + without_pin[m_pre.end() :]).strip(" ,.")

    line1: str | None = None
    m_unit = _UNIT_START_RE.search(body)
    if m_unit:
        line1 = body[m_unit.start() :].strip(" ,.:")
    elif landmark:
        parts = re.split(r"[.।:]\s*", body)
        candidate = parts[-1].strip(" ,.")
        if len(candidate) >= 6:
            line1 = candidate

    return line1 or None, landmark or None, pincode


def extract_reattempt_parts(raw_text: str) -> tuple[int | None, str | None]:
    """
    Word-bounded, negation-aware fallback extractor for (day_offset, slot) across
    English, Hinglish, Hindi Devanagari, and Tamil (AUD-39).
    """
    cleaned = _NEGATED_DAY_OR_SLOT_RE.sub(" ", raw_text or "")

    day_offset: int | None = None
    if _DAY2_RE.search(cleaned):
        day_offset = 2
    elif _DAY1_RE.search(cleaned):
        day_offset = 1
    elif _DAY0_RE.search(cleaned):
        day_offset = 0

    slot: str | None = None
    if _SLOT_MORNING_RE.search(cleaned):
        slot = "morning"
    elif _SLOT_AFTERNOON_RE.search(cleaned):
        slot = "afternoon"
    elif _SLOT_EVENING_RE.search(cleaned):
        slot = "evening"

    return day_offset, slot
