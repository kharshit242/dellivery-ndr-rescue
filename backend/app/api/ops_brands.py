from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.ops_common import BrandConfigUpdateReq, SyncNowReq
from app.config import get_settings
from app.db.models import BrandConfig
from app.db.session import get_db
from app.services.ndr_schema import parse_ndr_payload
from app.services.poller import in_quiet_hours_ist, sync_open_ndrs
from app.services.security import OpsUser, require_ops_admin, require_ops_auth

router = APIRouter()


@router.get("/ops/brands")
async def list_brand_configs(
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    rows = (await db.execute(select(BrandConfig).order_by(BrandConfig.brand_name.asc()))).scalars().all()
    return {
        "items": [
            {
                "brand_name": b.brand_name,
                "tone": b.tone,
                "allowed_actions": b.allowed_actions,
                "supported_languages": b.supported_languages,
                "support_contact": b.support_contact,
                "auto_outreach_enabled": bool(b.auto_outreach_enabled),
            }
            for b in rows
        ]
    }


@router.patch("/ops/brands/{brand_name}")
async def update_brand_config(
    brand_name: str,
    body: BrandConfigUpdateReq,
    user: OpsUser = Depends(require_ops_admin),
    db: AsyncSession = Depends(get_db),
):
    cfg = (
        await db.execute(select(BrandConfig).where(BrandConfig.brand_name == brand_name))
    ).scalar_one_or_none()
    if not cfg:
        raise HTTPException(status_code=404, detail=f"Brand {brand_name} not found")
    if body.tone is not None:
        cfg.tone = body.tone
    if body.allowed_actions is not None:
        cfg.allowed_actions = list(body.allowed_actions)
    if body.supported_languages is not None:
        cfg.supported_languages = list(body.supported_languages)
    if body.support_contact is not None:
        cfg.support_contact = body.support_contact
    if body.auto_outreach_enabled is not None:
        cfg.auto_outreach_enabled = body.auto_outreach_enabled
    await db.commit()
    return {
        "brand_name": cfg.brand_name,
        "tone": cfg.tone,
        "allowed_actions": cfg.allowed_actions,
        "supported_languages": cfg.supported_languages,
        "support_contact": cfg.support_contact,
        "auto_outreach_enabled": bool(cfg.auto_outreach_enabled),
    }


@router.post("/ops/sync-now")
async def ops_sync_now(
    body: SyncNowReq,
    request: Request,
    user: OpsUser = Depends(require_ops_auth),
):
    settings = get_settings()
    if not settings.tms_api_key:
        raise HTTPException(status_code=400, detail="TMS_API_KEY not configured")
    res = await sync_open_ndrs(
        request.app.state.tms_client,
        request.app.state.orchestrator,
        api_key=settings.tms_api_key,
        max_pages=body.max_pages,
        auto_start_conversations=body.auto_start_conversations,
    )
    return {"status": "ok", **res}


@router.post("/webhooks/tms")
async def tms_webhook_receiver(
    payload: dict[str, Any],
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Header-only X-Webhook-Secret validation (AUD-36) with strict payload validation (AUD-04)."""
    settings = get_settings()
    expected_secret = (settings.tms_webhook_secret or "").strip()
    provided_secret = (request.headers.get("X-Webhook-Secret") or "").strip()
    if not expected_secret or not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Webhook-Secret header")

    ndr = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(ndr, dict) or not ndr.get("awb"):
        return {"status": "ignored"}

    try:
        parse_ndr_payload(ndr)
    except (TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(status_code=422, detail=f"Malformed NDR payload: {exc}") from exc

    orchestrator = request.app.state.orchestrator
    webhook_api_key = settings.tms_api_key or "webhook-default"
    try:
        shipment = await orchestrator.upsert_shipment_from_ndr(
            db, webhook_api_key, ndr
        )
        await db.commit()
    except (TypeError, ValueError, OverflowError) as exc:
        await db.rollback()
        raise HTTPException(status_code=422, detail=f"Malformed NDR payload: {exc}") from exc

    auto_started = False
    if shipment.resolution_status != "opted_out" and settings.tms_api_key and not in_quiet_hours_ist(settings):
        brand_cfg = (
            await db.execute(select(BrandConfig).where(BrandConfig.brand_name == shipment.brand))
        ).scalar_one_or_none()
        brand_enabled = bool(brand_cfg.auto_outreach_enabled) if brand_cfg else False
        if settings.auto_start_outreach or brand_enabled:
            try:
                _, replies = await orchestrator.start_conversation(
                    db, awb=shipment.awb, tms_api_key=settings.tms_api_key
                )
                auto_started = bool(replies)
            except Exception:
                await db.rollback()

    return {"status": "ingested", "awb": shipment.awb, "auto_started": auto_started}
