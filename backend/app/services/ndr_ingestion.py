from __future__ import annotations

from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BrandConfig, Conversation, Shipment, TimelineEvent
from app.services.ndr_schema import parse_ndr_payload
from app.services.safety import redact_for_logs
from app.services.state_machine import transition_shipment_status
from app.services.tms_client import hash_api_key


async def log_timeline(
    db: AsyncSession,
    shipment: Shipment,
    event_type: str,
    summary: str,
    *,
    actor: str = "ai_agent",
    details: dict[str, Any] | None = None,
) -> None:
    db.add(
        TimelineEvent(
            shipment_id=shipment.id,
            awb=shipment.awb,
            event_type=event_type,
            actor=actor,
            summary=redact_for_logs(
                summary, [shipment.customer_phone, shipment.customer_name, shipment.address_line1]
            ),
            details_json=details or {},
        )
    )
    await db.flush()


async def get_brand_config(db: AsyncSession, brand_name: str) -> BrandConfig:
    cfg = (
        await db.execute(select(BrandConfig).where(BrandConfig.brand_name == brand_name))
    ).scalar_one_or_none()
    if cfg:
        return cfg
    return BrandConfig(
        brand_name=brand_name,
        tone="warm_professional",
        allowed_actions=["reattempt", "address_update", "prepaid", "rto"],
        supported_languages=["en", "hinglish", "hi", "ta"],
        support_contact="support@dellivery.in",
    )


async def upsert_shipment_from_ndr(
    db: AsyncSession, tms_api_key: str, ndr: dict[str, Any]
) -> Shipment:
    parsed = parse_ndr_payload(ndr)
    tenant_hash = hash_api_key(tms_api_key)
    awb = parsed["awb"]

    existing = (
        await db.execute(
            select(Shipment).where(
                Shipment.tenant_key_hash == tenant_hash, Shipment.awb == awb
            )
        )
    ).scalar_one_or_none()

    if existing:
        is_new_attempt = (
            parsed["ndr_id"] != existing.ndr_id
            or parsed["attempt_no"] > existing.attempt_no
        )
        if not is_new_attempt:
            return existing

        # A subsequent failed delivery arrived for the same AWB: update and reopen unless opted out (AUD-06)
        existing.ndr_id = parsed["ndr_id"]
        existing.attempt_no = max(existing.attempt_no, parsed["attempt_no"])
        existing.reason_code = parsed["reason_code"]
        existing.courier_remark = parsed["courier_remark"]
        if parsed["attempted_at"] is not None:
            existing.attempted_at = parsed["attempted_at"]
        existing.payment_mode = parsed["payment_mode"]
        existing.cod_amount = parsed["cod_amount"]
        if parsed["address_line1"]:
            existing.address_line1 = parsed["address_line1"]
        if parsed["address_city"]:
            existing.address_city = parsed["address_city"]
        if parsed["address_pincode"]:
            existing.address_pincode = parsed["address_pincode"]
        if parsed["items_json"]:
            existing.items_json = parsed["items_json"]

        any_opted_out = (
            existing.resolution_status == "opted_out"
            or (
                await db.execute(
                    select(Conversation.id)
                    .where(
                        Conversation.shipment_id == existing.id,
                        Conversation.opted_out.is_(True),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            is not None
        )

        # Close stale active conversations so a fresh thread opens for this new NDR attempt (AUD-06)
        await db.execute(
            update(Conversation)
            .where(
                Conversation.shipment_id == existing.id,
                Conversation.status.in_(["active", "awaiting_confirmation"]),
            )
            .values(status="superseded", pending_action_json=None)
        )

        if any_opted_out:
            transition_shipment_status(existing, "opted_out")
            await log_timeline(
                db,
                existing,
                "ndr_received_opted_out",
                f"New NDR {existing.ndr_id} ({existing.reason_code}, attempt #{existing.attempt_no}) recorded; outreach blocked due to STOP opt-out",
                actor="system",
                details={"ndr_id": existing.ndr_id, "reason_code": existing.reason_code, "attempt_no": existing.attempt_no},
            )
        else:
            transition_shipment_status(existing, "active")
            existing.final_action = None
            await log_timeline(
                db,
                existing,
                "ndr_reopened",
                f"Reopened shipment for new NDR {existing.ndr_id} ({existing.reason_code}, attempt #{existing.attempt_no})",
                actor="system",
                details={"ndr_id": existing.ndr_id, "reason_code": existing.reason_code, "attempt_no": existing.attempt_no},
            )
        await db.flush()
        return existing

    shipment = Shipment(
        tenant_key_hash=tenant_hash,
        ndr_id=parsed["ndr_id"],
        awb=awb,
        brand=parsed["brand"],
        reason_code=parsed["reason_code"],
        courier_remark=parsed["courier_remark"],
        attempt_no=parsed["attempt_no"],
        attempted_at=parsed["attempted_at"],
        payment_mode=parsed["payment_mode"],
        cod_amount=parsed["cod_amount"],
        customer_name=parsed["customer_name"],
        customer_phone=parsed["customer_phone"],
        preferred_language=parsed["preferred_language"],
        address_line1=parsed["address_line1"],
        address_city=parsed["address_city"],
        address_pincode=parsed["address_pincode"],
        items_json=parsed["items_json"],
        resolution_status="active",
    )
    db.add(shipment)
    await db.flush()
    await log_timeline(
        db,
        shipment,
        "ndr_ingested",
        f"Ingested NDR {shipment.ndr_id} ({shipment.reason_code}, attempt #{shipment.attempt_no})",
        actor="system",
        details={"reason_code": shipment.reason_code, "attempt_no": shipment.attempt_no},
    )
    return shipment
