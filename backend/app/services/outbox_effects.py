from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.db.models import Conversation, Shipment


def apply_tms_write_outcome(
    *,
    shipment: Shipment,
    conv: Conversation | None,
    action_type: str,
    payload: dict[str, Any],
) -> None:
    """Applies a succeeded TMS write-back outcome uniformly to Shipment and Conversation."""
    now = datetime.now(timezone.utc)

    if action_type == "reattempt":
        shipment.resolution_status = "rescued"
        shipment.final_action = "reattempt"
    elif action_type == "address_update":
        if payload.get("line1"):
            shipment.address_line1 = str(payload["line1"])
        if payload.get("city"):
            shipment.address_city = str(payload["city"])
        if payload.get("pincode"):
            shipment.address_pincode = str(payload["pincode"])
        shipment.resolution_status = "rescued"
        shipment.final_action = "address_update"
    elif action_type == "prepaid":
        shipment.payment_mode = "PREPAID"
        shipment.resolution_status = "rescued"
        shipment.final_action = "prepaid"
    elif action_type == "rto":
        shipment.resolution_status = "rto"
        shipment.final_action = "rto"
    elif action_type == "opt_out":
        # Preserve prior delivery outcome (e.g. rescued) if customer opted out after resolution
        if shipment.resolution_status not in {"rescued", "rto"}:
            shipment.resolution_status = "opted_out"
        if not shipment.final_action:
            shipment.final_action = "opt_out"

    if conv is not None:
        conv.pending_action_json = None
        conv.resolved_at = now
        if action_type == "opt_out":
            conv.opted_out = True
            conv.status = "opted_out"
        elif not conv.opted_out:
            conv.status = "resolved"
