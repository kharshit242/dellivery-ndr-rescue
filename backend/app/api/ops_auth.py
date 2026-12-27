from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.ops_common import (
    ESTIMATED_WHATSAPP_UTILITY_INR,
    OpsLoginReq,
    _ops_tenant_hash,
    compute_median_resolution_secs,
)
from app.config import get_settings
from app.db.models import Conversation, LlmUsageLog, Shipment
from app.db.session import get_db
from app.services.security import (
    OPS_SESSION_COOKIE_NAME,
    OpsUser,
    authenticate_ops_user,
    create_ops_token,
    extract_ops_token,
    persist_revoked_token,
    require_ops_auth,
)

router = APIRouter()


def _is_secure_request(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").lower()
    return get_settings().environment.lower() == "production" or proto == "https"


@router.post("/ops/auth/login")
async def ops_login(body: OpsLoginReq, request: Request, response: Response):
    settings = get_settings()
    user = authenticate_ops_user(body.email, body.password, settings)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    token, expires_in = create_ops_token(user, settings)
    response.set_cookie(
        key=OPS_SESSION_COOKIE_NAME,
        value=token,
        max_age=expires_in,
        httponly=True,
        samesite="lax",
        secure=_is_secure_request(request),
        path="/api",
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": {
            "email": user.email,
            "name": user.name,
            "role": user.role,
            "eval_hooks_enabled": bool(settings.enable_eval_hooks),
        },
    }


@router.get("/ops/auth/me")
async def ops_me(user: OpsUser = Depends(require_ops_auth)):
    return {
        "email": user.email,
        "name": user.name,
        "role": user.role,
        "eval_hooks_enabled": bool(get_settings().enable_eval_hooks),
    }


@router.post("/ops/auth/logout")
async def ops_logout(
    request: Request,
    response: Response,
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    token, _ = extract_ops_token(request)
    revoked = await persist_revoked_token(db, token, get_settings())
    response.delete_cookie(
        key=OPS_SESSION_COOKIE_NAME,
        path="/api",
        httponly=True,
        samesite="lax",
        secure=_is_secure_request(request),
    )
    return {"status": "logged_out", "revoked": revoked, "email": user.email}


@router.get("/ops/metrics")
async def get_ops_metrics(
    user: OpsUser = Depends(require_ops_auth),
    db: AsyncSession = Depends(get_db),
):
    tenant_hash = _ops_tenant_hash()
    ship_filter = [Shipment.tenant_key_hash == tenant_hash]
    conv_filter = [Conversation.tenant_key_hash == tenant_hash]

    total_shipments = (
        await db.execute(select(func.count(Shipment.id)).where(*ship_filter))
    ).scalar() or 0
    contacted = (
        await db.execute(select(func.count(func.distinct(Conversation.shipment_id))).where(*conv_filter))
    ).scalar() or 0
    uncontacted = max(0, total_shipments - contacted)

    in_progress = (
        await db.execute(
            select(func.count(func.distinct(Conversation.shipment_id))).where(
                *conv_filter,
                Conversation.status.in_(["active", "awaiting_confirmation"]),
                Conversation.opted_out.is_(False),
            )
        )
    ).scalar() or 0

    status_rows = (
        await db.execute(
            select(Shipment.resolution_status, func.count(Shipment.id))
            .where(*ship_filter)
            .group_by(Shipment.resolution_status)
        )
    ).all()
    by_status = {status: count for status, count in status_rows}

    rescued = by_status.get("rescued", 0)
    rto = by_status.get("rto", 0)
    escalated = by_status.get("escalated", 0)
    opted_out = by_status.get("opted_out", 0)
    resolved = rescued + rto + opted_out
    rescued_pct = round((rescued / resolved * 100.0), 1) if resolved > 0 else 0.0
    outcome_incl_escalated = resolved + escalated
    rescue_rate_incl_escalated_pct = (
        round((rescued / outcome_incl_escalated * 100.0), 1) if outcome_incl_escalated > 0 else 0.0
    )

    median_resolve_secs = await compute_median_resolution_secs(db, tenant_hash)
    median_resolve_mins = round(median_resolve_secs / 60.0, 2)

    tenant_conv_ids = select(Conversation.id).where(Conversation.tenant_key_hash == tenant_hash)
    llm_cost_stmt = select(func.coalesce(func.sum(LlmUsageLog.cost_inr), 0.0)).where(
        LlmUsageLog.conversation_id.in_(tenant_conv_ids)
    )
    llm_tokens_stmt = select(
        func.coalesce(func.sum(LlmUsageLog.input_tokens + LlmUsageLog.output_tokens), 0)
    ).where(LlmUsageLog.conversation_id.in_(tenant_conv_ids))

    total_llm_inr = (await db.execute(llm_cost_stmt)).scalar() or 0.0
    total_tokens = (await db.execute(llm_tokens_stmt)).scalar() or 0

    whatsapp_est_inr = contacted * ESTIMATED_WHATSAPP_UTILITY_INR
    total_cost_inr = float(total_llm_inr) + whatsapp_est_inr
    cost_per_rescued_inr = round(total_cost_inr / rescued, 4) if rescued > 0 else 0.0
    llm_cost_per_rescued_inr = round(float(total_llm_inr) / rescued, 4) if rescued > 0 else 0.0

    reason_rows = (
        await db.execute(
            select(Shipment.reason_code, func.count(Shipment.id))
            .where(*ship_filter)
            .group_by(Shipment.reason_code)
        )
    ).all()

    return {
        "total_shipments": total_shipments,
        "contacted": contacted,
        "uncontacted": uncontacted,
        "in_progress": in_progress,
        "pending_conversations": in_progress,
        "resolved": resolved,
        "rescued": rescued,
        "rescued_booked": rescued,
        "delivered": None,
        "delivered_tracking_available": False,
        "rto": rto,
        "escalated": escalated,
        "opted_out": opted_out,
        "rescued_pct": rescued_pct,
        "rescue_rate_incl_escalated_pct": rescue_rate_incl_escalated_pct,
        "median_time_to_resolve_secs": median_resolve_secs,
        "median_time_to_resolve_mins": median_resolve_mins,
        "estimated_rto_savings_inr": rescued * 175,
        "llm_total_cost_inr": round(float(total_llm_inr), 4),
        "whatsapp_est_cost_inr": round(whatsapp_est_inr, 4),
        "cost_per_rescued_inr": cost_per_rescued_inr,
        "llm_cost_per_rescued_inr": llm_cost_per_rescued_inr,
        "total_llm_tokens": int(total_tokens),
        "by_reason_code": {r: c for r, c in reason_rows},
        "by_status": by_status,
    }


@router.get("/ops/eval-report")
async def get_eval_report(user: OpsUser = Depends(require_ops_auth)):
    """Loads the latest offline 300-conversation evaluation report dynamically from disk (AUD-45)."""
    candidates = [
        Path(__file__).resolve().parents[3] / "eval" / "eval_report.json",
        Path(__file__).resolve().parents[1] / "eval_report.json",
        Path("/app/eval/eval_report.json"),
    ]
    for path in candidates:
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                break
    return {"available": False}
