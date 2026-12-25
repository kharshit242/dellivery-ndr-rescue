from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.tms_client import TMSClient, TMSClientError

IST = ZoneInfo("Asia/Kolkata")

_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_HINGLISH_MARKERS = {
    "haan", "nahi", "nhi", "kal", "parso", "subah", "dopahar", "shaam", "sham",
    "ghar", "bhaiya", "bhej", "bhejo", "karo", "karta", "sahi", "hai", "theek",
    "thik", "galat", "paas", "chahiye", "wapas", "jao", "mein", "pe", "kya",
    "pagal", "bekaar", "dimaag", "mat", "khao", "pehle", "phir", "lunga", "toh",
    "bhejna", "band", "maine", "kiya", "kyun", "kaar", "accha", "batao", "aaj",
    "kaun", "jeeta", "saktha", "sakta", "hoon", "hu", "abhi",
}
_NEUTRAL_ACK_WORDS = {"ok", "okay", "k", "kk", "hmm", "hm", "ji", "thx", "ty"}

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
    r"\b(?:Flat|House|Plot|H\.?\s*No\.?|Door|Apt|Block|Room)\s*#?\s*[A-Za-z0-9/-]+|\b[A-Z]-\d{1,4}\b",
    re.IGNORECASE,
)

# Word-bounded relative date & slot extractors (prevents "Kalyan Nagar" matching "kal")
_DAY2_RE = re.compile(r"\b(?:day\s+after\s+tomorrow|parso|parson)\b|परसों|நாளை\s+மறுநாள்", re.IGNORECASE)
_DAY1_RE = re.compile(r"\b(?:tomorrow|tmrw|kal)\b|(?<!\w)कल(?!\w)|நாளை", re.IGNORECASE)
_DAY0_RE = re.compile(r"\b(?:today|aaj)\b|(?<!\w)आज(?!\w)|இன்று", re.IGNORECASE)

_SLOT_MORNING_RE = re.compile(r"\b(?:morning|subah)\b|सुबह|காலை", re.IGNORECASE)
_SLOT_AFTERNOON_RE = re.compile(r"\b(?:afternoon|dopahar)\b|दोपहर|மதியம்", re.IGNORECASE)
_SLOT_EVENING_RE = re.compile(r"\b(?:evening|shaam|sham)\b|शाम|மாலை", re.IGNORECASE)


def detect_language(text: str, fallback: str = "en") -> str:
    """Detects exact script/language to mirror the customer's reply script."""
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
    if words & _HINGLISH_MARKERS:
        return "hinglish"
    return "en"


def today_ist() -> date:
    return datetime.now(IST).date()


def valid_reattempt_dates(ref_date: date | None = None) -> list[date]:
    """Returns valid non-Sunday dates from today to +3 days ahead in IST."""
    base = ref_date or today_ist()
    return [base + timedelta(days=d) for d in range(0, 4) if (base + timedelta(days=d)).weekday() != 6]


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
    ref_date: date | None = None,
) -> DateValidationResult:
    """
    Enforces Dellivery constraint: today to +3 days ahead (IST), strictly NO Sundays.
    Prefers `day_offset` when provided, and safely parses ISO `explicit_date`.
    """
    base = ref_date or today_ist()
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
    """Extracts a pincode candidate — including malformed 5-digit ones so we explicitly reject them."""
    m = _PINCODE_CONTEXT_RE.search(text)
    if m:
        return m.group(1)
    m6 = _PINCODE_6_RE.search(text)
    if m6:
        return m6.group(1)
    m_any = _ANY_5_TO_7_DIGIT_RE.search(text)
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
    cleaned = pincode.strip()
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

    # 1. Strip trailing pincode clause
    without_pin = _ADDR_PIN_TAIL_RE.sub("", text).strip().rstrip(",.")

    # 2. Extract landmark (prefix markers like 'near'/'landmark' or postpositions like 'ke paas'/'के पास'/'அருகில்')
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

    # 3. Extract line1 starting at house/flat/plot/unit token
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
    Word-bounded deterministic fallback extractor for (day_offset, slot) across
    English, Hinglish, Hindi Devanagari, and Tamil.
    """
    # Check day_offset=2 BEFORE day_offset=1 ('day after tomorrow' contains 'tomorrow'
    # and 'நாளை மறுநாள்' contains 'நாளை')
    day_offset: int | None = None
    if _DAY2_RE.search(raw_text):
        day_offset = 2
    elif _DAY1_RE.search(raw_text):
        day_offset = 1
    elif _DAY0_RE.search(raw_text):
        day_offset = 0

    slot: str | None = None
    if _SLOT_MORNING_RE.search(raw_text):
        slot = "morning"
    elif _SLOT_AFTERNOON_RE.search(raw_text):
        slot = "afternoon"
    elif _SLOT_EVENING_RE.search(raw_text):
        slot = "evening"

    return day_offset, slot