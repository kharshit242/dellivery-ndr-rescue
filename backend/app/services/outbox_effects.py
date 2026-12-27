from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.db.models import Conversation, Shipment
from app.services.state_machine import (
    transition_conversation_status,
    transition_shipment_status,
)


def apply_tms_write_outcome(
    *,
    shipment: Shipment,
    conv: Conversation | None,
    action_type: str,
    payload: dict[str, Any],
) -> None:
    """Applies a succeeded TMS write-back outcome uniformly to Shipment and Conversation (AUD-07, AUD-15)."""
    now = datetime.now(UTC)

    if action_type == "reattempt":
        transition_shipment_status(shipment, "rescued")
        shipment.final_action = "reattempt"
    elif action_type == "address_update":
        if payload.get("line1"):
            shipment.address_line1 = str(payload["line1"])
        if payload.get("city"):
            shipment.address_city = str(payload["city"])
        if payload.get("pincode"):
            shipment.address_pincode = str(payload["pincode"])
        # TMS still holds NDR with next_attempt=null until a re-attempt is booked
        if shipment.resolution_status not in {"rescued", "rto"}:
            transition_shipment_status(shipment, "active")
            shipment.final_action = "address_update"
    elif action_type == "prepaid":
        shipment.payment_mode = "PREPAID"
        # TMS still holds NDR with next_attempt=null until a re-attempt is booked
        if shipment.resolution_status not in {"rescued", "rto"}:
            transition_shipment_status(shipment, "active")
            shipment.final_action = "prepaid"
    elif action_type == "rto":
        transition_shipment_status(shipment, "rto")
        shipment.final_action = "rto"
    elif action_type == "opt_out":
        # Preserve prior delivery outcome (e.g. rescued/rto) if customer opted out after resolution
        if shipment.resolution_status not in {"rescued", "rto"}:
            transition_shipment_status(shipment, "opted_out")
        if not shipment.final_action:
            shipment.final_action = "opt_out"

    if conv is not None:
        conv.pending_action_json = None
        if action_type == "opt_out":
            conv.opted_out = True
            conv.resolved_at = now
            transition_conversation_status(conv, "opted_out")
        elif action_type in {"reattempt", "rto"}:
            conv.resolved_at = now
            if not conv.opted_out:
                transition_conversation_status(conv, "resolved")
        elif not conv.opted_out:
            if shipment.resolution_status == "rescued":
                conv.resolved_at = conv.resolved_at or now
                transition_conversation_status(conv, "resolved")
            else:
                transition_conversation_status(conv, "active")
