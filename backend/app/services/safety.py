from __future__ import annotations

import re
from dataclasses import dataclass, field

# Indian mobile numbers (10 digits starting 6-9, optional +91/91)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\d)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
# House / Flat / Plot / Block unit identifiers (tokenized before LLM, restored locally)
_UNIT_RE = re.compile(
    r"\b(?:Flat|House|Plot|H\.?\s*No\.?|Door|Apt|Block|Room)\s*#?\s*[A-Za-z0-9/-]+|\b[A-Z]-\d{1,4}\b",
    re.IGNORECASE,
)

# Deterministic STOP / Opt-out patterns
_STOP_EXACT = {"stop", "unsubscribe", "optout", "opt-out", "opt out", "रुको", "बंद करो", "நிறுத்து"}
_STOP_PHRASES = (
    "stop bhejna band karo",
    "message band karo",
    "msg mat bhejo",
    "message mat bhejo",
    "stop messaging",
    "do not message",
    "don't message",
    "dont message",
    "मैसेज बंद करो",
    "संदेश बंद करें",
    "செய்தி அனுப்ப வேண்டாம்",
)

# Post-LLM promise blocker (rejects LLM output if it promises a refund/discount/freebie)
_FORBIDDEN_PROMISE_RE = re.compile(
    r"(?:we(?:'ll| will| can) (?:give|offer|provide|process|issue).{0,25}(?:discount|refund|cashback|free delivery|waiver))"
    r"|(?:(?:\d{1,2}\s*%\s*off|discount|refund)\s+(?:is|has been|will be)\s+(?:applied|approved|granted|given))"
    r"|(?:(?:discount|refund|cashback|free delivery|chhoot|chut)(?:\s+\w+){0,2}\s+(?<!nahi\s)(?<!nahin\s)(?<!mat\s)(?:mil\s*(?:jayega|jaega|gaya)|de\s*(?:denge|dunga|rahe|diya)|kar\s*(?:denge|dunga|diya)|lag\s*(?:jayega|jaega|gaya)|approve\s*ho\s*(?:gaya|jayega)))"
    r"|(?:(?:hum|main)\s+(?:aapko\s+)?(?:\d{1,2}\s*%\s*)?(?:discount|refund|cashback|free delivery|chhoot|chut)\s+(?:de\s+(?:denge|dunga)|kar\s+(?:denge|dunga)))"
    r"|(?:आपको\s+(?:छूट|रिफंड|डिस्काउंट)\s+(?:मिलेगा|दिया जाएगा))"
    r"|(?:தள்ளுபடி\s+(?:வழங்கப்படும்|தருகிறோம்))",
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


def is_opt_out_message(text: str) -> bool:
    cleaned = re.sub(r"[.!?,।]+", "", text.strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned)
    if cleaned in _STOP_EXACT:
        return True
    if cleaned.startswith("stop ") and any(
        w in cleaned for w in ("band", "message", "msg", "text", "sending", "bhejna", "mat")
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
    out = _UNIT_RE.sub("[REDACTED_UNIT]", out)
    if extra_pii:
        for item in extra_pii:
            if item and len(item.strip()) >= 4:
                out = re.sub(re.escape(item.strip()), "[REDACTED_PII]", out, flags=re.IGNORECASE)
    return out


def mask_for_llm(text: str, extra_pii: list[str] | None = None) -> tuple[str, MaskContext]:
    """
    Scrubs phone/email/known PII permanently and tokenizes house/flat units reversibly
    so raw PII never leaves our server to third-party LLM logs.
    """
    ctx = MaskContext()
    out = _PHONE_RE.sub("[REDACTED_PHONE]", text)
    out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)

    if extra_pii:
        for item in extra_pii:
            if item and len(item.strip()) >= 4:
                out = re.sub(re.escape(item.strip()), "[CUSTOMER_PII]", out, flags=re.IGNORECASE)

    idx = 0

    def _replace_unit(match: re.Match[str]) -> str:
        nonlocal idx
        idx += 1
        token = f"[UNIT_{idx}]"
        ctx.unit_map[token] = match.group(0)
        return token

    out = _UNIT_RE.sub(_replace_unit, out)
    return out, ctx


def violates_no_promise_policy(reply_text: str) -> bool:
    return bool(_FORBIDDEN_PROMISE_RE.search(reply_text))