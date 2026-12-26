from __future__ import annotations

import logging

from app.db.models import Conversation, Shipment

logger = logging.getLogger("dellivery.state_machine")

# Centralized state transition tables for Shipment and Conversation (AUD-15)
ALLOWED_SHIPMENT_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"active", "rescued", "rto", "escalated", "opted_out"},
    "active": {"active", "rescued", "rto", "escalated", "opted_out"},
    "escalated": {"active", "rescued", "rto", "escalated", "opted_out"},
    "rescued": {"active", "rescued", "rto"},               # STOP & abuse close preserve rescued outcome
    "rto": {"active", "rescued", "rto"},                   # STOP & abuse close preserve rto outcome
    "opted_out": {"opted_out", "rto", "active"},           # active only via audited opt-out reversal
}

ALLOWED_CONVERSATION_TRANSITIONS: dict[str, set[str]] = {
    "active": {"active", "awaiting_confirmation", "resolved", "escalated", "closed_abuse", "opted_out", "superseded"},
    "awaiting_confirmation": {"active", "awaiting_confirmation", "resolved", "escalated", "closed_abuse", "opted_out", "superseded"},
    "escalated": {"active", "resolved", "escalated", "closed_abuse", "opted_out", "superseded"},
    "resolved": {"active", "awaiting_confirmation", "resolved", "escalated", "opted_out", "superseded"},
    "closed_abuse": {"closed_abuse", "opted_out", "superseded"},  # STOP honored even after abuse close
    "opted_out": {"opted_out", "active", "superseded"},           # active only via audited opt-out reversal
    "superseded": {"superseded", "opted_out"},
}


def transition_shipment_status(
    shipment: Shipment,
    target: str,
    *,
    allow_opted_out_reopen: bool = False,
) -> bool:
    """Applies a validated Shipment.resolution_status transition."""
    current = shipment.resolution_status or "pending"
    if current == "opted_out" and target == "active" and not allow_opted_out_reopen:
        logger.warning("Blocked unapproved transition opted_out -> active for awb=%s", shipment.awb)
        return False
    allowed = ALLOWED_SHIPMENT_TRANSITIONS.get(current, set())
    if target not in allowed:
        logger.warning("Blocked shipment state transition %s -> %s for awb=%s", current, target, shipment.awb)
        return False
    shipment.resolution_status = target
    return True


def transition_conversation_status(
    conv: Conversation,
    target: str,
    *,
    allow_opted_out_reopen: bool = False,
) -> bool:
    """Applies a validated Conversation.status transition."""
    current = conv.status or "active"
    if current == "opted_out" and target == "active" and not allow_opted_out_reopen:
        logger.warning("Blocked unapproved transition opted_out -> active for conv=%s", conv.id)
        return False
    allowed = ALLOWED_CONVERSATION_TRANSITIONS.get(current, set())
    if target not in allowed:
        logger.warning("Blocked conversation state transition %s -> %s for conv=%s", current, target, conv.id)
        return False
    conv.status = target
    return True
