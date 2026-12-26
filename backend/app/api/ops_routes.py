from __future__ import annotations

from fastapi import APIRouter

from app.api.ops_actions import router as actions_router
from app.api.ops_auth import router as auth_router
from app.api.ops_brands import router as brands_router
from app.api.ops_common import (
    ALLOWED_BRAND_ACTIONS,
    ALLOWED_LANGUAGES,
    ALLOWED_TONES,
    ESTIMATED_WHATSAPP_UTILITY_INR,
    BrandConfigUpdateReq,
    HumanReplyReq,
    ManualActionReq,
    OpsLoginReq,
    SyncNowReq,
    TakeoverReq,
    UndoOptOutReq,
    _client_ip,
    _ensure_utc,
    _escape_like,
    _find_ops_conversation,
    _find_ops_shipment,
    _iso_utc,
    _ops_tenant_hash,
    compute_median_resolution_secs,
)
from app.api.ops_shipments import router as shipments_router

router = APIRouter(prefix="/api", tags=["ops"])
router.include_router(auth_router)
router.include_router(shipments_router)
router.include_router(actions_router)
router.include_router(brands_router)

__all__ = [
    "ALLOWED_BRAND_ACTIONS",
    "ALLOWED_LANGUAGES",
    "ALLOWED_TONES",
    "ESTIMATED_WHATSAPP_UTILITY_INR",
    "BrandConfigUpdateReq",
    "HumanReplyReq",
    "ManualActionReq",
    "OpsLoginReq",
    "SyncNowReq",
    "TakeoverReq",
    "UndoOptOutReq",
    "_client_ip",
    "_ensure_utc",
    "_escape_like",
    "_find_ops_conversation",
    "_find_ops_shipment",
    "_iso_utc",
    "_ops_tenant_hash",
    "compute_median_resolution_secs",
    "router",
]
