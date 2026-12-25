from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TmsOutbox

logger = logging.getLogger("dellivery.tms_client")


@dataclass(frozen=True)
class TMSEndpoints:
    """Live Dellivery TMS sandbox contract paths and auth mode."""
    auth_header: str = "Authorization"
    list_ndrs: str = "/v1/ndr"
    get_shipment: str = "/v1/shipments/{awb}"
    check_pincode: str = "/v1/pincodes/{pincode}"
    reattempt: str = "/v1/shipments/{awb}/reattempt"
    address_update: str = "/v1/shipments/{awb}/address"
    prepaid_switch: str = "/v1/shipments/{awb}/payment-mode"
    rto_confirm: str = "/v1/shipments/{awb}/rto"
    opt_out: str = "/v1/shipments/{awb}/opt-out"
    register_webhook: str = "/v1/webhooks"
    sandbox_ndr: str = "/v1/sandbox/ndr"


class TMSClientError(Exception):
    def __init__(self, message: str, status_code: int | None = None, payload: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:32]


def canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def make_idempotency_key(
    tenant_key_hash: str,
    awb: str,
    action_type: str,
    payload: dict[str, Any],
    *,
    version: int | None = None,
) -> str:
    """
    Deterministic key so crashed/dropped-response retries ALWAYS reuse the identical header,
    while deliberate payload transitions (e.g. morning -> evening -> morning) get a fresh versioned key.
    """
    canonical = canonical_json(payload)
    suffix = f":v{version}" if version is not None and version > 1 else ""
    raw = f"{tenant_key_hash}:{awb}:{action_type}:{canonical}{suffix}"
    return f"dlv-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:36]}"


def _next_monotonic_utc(previous: datetime | None) -> datetime:
    now = datetime.now(timezone.utc)
    if previous is None:
        return now
    prev_utc = previous if previous.tzinfo is not None else previous.replace(tzinfo=timezone.utc)
    if now <= prev_utc:
        return prev_utc + timedelta(microseconds=1)
    return now


class _TokenBucket:
    def __init__(self, rate_per_minute: float, capacity: float = 5.0):
        self.rate_per_sec = rate_per_minute / 60.0
        self.capacity = capacity
        self.tokens = capacity
        self.updated_at = time.monotonic()
        self.blocked_until = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                if now < self.blocked_until:
                    wait = self.blocked_until - now
                else:
                    elapsed = now - self.updated_at
                    self.tokens = min(self.capacity, self.tokens + elapsed * self.rate_per_sec)
                    self.updated_at = now
                    if self.tokens >= 1.0:
                        self.tokens -= 1.0
                        return
                    wait = (1.0 - self.tokens) / self.rate_per_sec
            await asyncio.sleep(max(wait, 0.05))

    async def penalize(self, retry_after_seconds: float) -> None:
        async with self._lock:
            now = time.monotonic()
            self.tokens = 0.0
            self.updated_at = now
            self.blocked_until = max(self.blocked_until, now + retry_after_seconds)


class PerKeyRateLimiter:
    """Maintains isolated <=25 RPM buckets per tms_api_key (safe for multi-tenant eval hooks)."""

    def __init__(self, rate_per_minute: float = 24.0):
        self.rate_per_minute = rate_per_minute
        self._buckets: dict[str, _TokenBucket] = {}

    def _bucket(self, api_key: str) -> _TokenBucket:
        key_hash = hash_api_key(api_key)
        if key_hash not in self._buckets:
            self._buckets[key_hash] = _TokenBucket(rate_per_minute=self.rate_per_minute)
        return self._buckets[key_hash]

    async def acquire(self, api_key: str) -> None:
        await self._bucket(api_key).acquire()

    async def penalize(self, api_key: str, retry_after_seconds: float) -> None:
        await self._bucket(api_key).penalize(retry_after_seconds)


class TMSClient:
    """
    Resilient async client for the Dellivery Mock TMS Sandbox:
      - Per-API-key token bucket (default 24 RPM, strictly under 30 RPM limit)
      - Exponential backoff + jitter on 5xx, 429 (honoring Retry-After), non-JSON 2xx, and dropped responses/timeouts
      - Paginated NDR ingestion (50/page) deduplicated by ndr_id and tolerant of malformed items
      - Crash-safe persistent Idempotency-Key outbox for all write-backs (supporting mind-change transitions)
    """

    def __init__(
        self,
        base_url: str,
        rate_limit_per_min: float = 24.0,
        max_retries: int = 5,
        timeout_seconds: float = 12.0,
        endpoints: TMSEndpoints | None = None,
        http_client: httpx.AsyncClient | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.rate_limiter = PerKeyRateLimiter(rate_per_minute=rate_limit_per_min)
        self.max_retries = max_retries
        self.timeout_seconds = timeout_seconds
        self.endpoints = endpoints or TMSEndpoints()
        self._external_client = http_client is not None
        self._client = http_client or httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_seconds),
        )

    async def aclose(self) -> None:
        if not self._external_client:
            await self._client.aclose()

    def _headers(self, api_key: str, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.endpoints.auth_header.lower() == "authorization":
            headers["Authorization"] = f"Bearer {api_key}"
        else:
            headers[self.endpoints.auth_header] = api_key
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    async def _request_with_retry(
        self,
        method: str,
        path: str,
        api_key: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], int]:
        """Returns (http_status, parsed_json, attempts_made)."""
        last_exc: Exception | None = None
        headers = self._headers(api_key, idempotency_key=idempotency_key)

        for attempt in range(1, self.max_retries + 1):
            await self.rate_limiter.acquire(api_key)
            try:
                resp = await self._client.request(
                    method=method,
                    url=path,
                    headers=headers,
                    params=params,
                    json=json_body,
                )
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                last_exc = exc
                logger.warning(
                    "TMS transport/dropped-response error (%s %s, attempt %d/%d, idem=%s): %s",
                    method, path, attempt, self.max_retries, idempotency_key, type(exc).__name__,
                )
                if attempt == self.max_retries:
                    raise TMSClientError(f"TMS transport error after {attempt} attempts: {exc}") from exc
                await self._sleep_backoff(attempt)
                continue

            if resp.status_code == 429:
                retry_after = self._parse_retry_after(resp.headers.get("Retry-After"))
                await self.rate_limiter.penalize(api_key, retry_after)
                logger.warning("TMS 429 rate-limited (%s %s); sleeping %.2fs", method, path, retry_after)
                if attempt == self.max_retries:
                    raise TMSClientError("TMS rate limit exceeded after retries", status_code=429)
                continue

            if resp.status_code >= 500:
                logger.warning(
                    "TMS %d error (%s %s, attempt %d/%d, idem=%s)",
                    resp.status_code, method, path, attempt, self.max_retries, idempotency_key,
                )
                if attempt == self.max_retries:
                    raise TMSClientError(
                        f"TMS returned {resp.status_code} after {attempt} attempts",
                        status_code=resp.status_code,
                        payload=self._safe_json(resp),
                    )
                await self._sleep_backoff(attempt)
                continue

            if resp.status_code >= 400:
                raise TMSClientError(
                    f"TMS client error {resp.status_code} on {method} {path}",
                    status_code=resp.status_code,
                    payload=self._safe_json(resp),
                )

            # Strict JSON parsing on 2xx responses (rejects proxy/CDN HTML error pages)
            if resp.status_code == 204:
                return resp.status_code, {}, attempt

            try:
                parsed = resp.json()
            except ValueError as exc:
                last_exc = exc
                logger.warning(
                    "TMS returned non-JSON %d body (%s %s, attempt %d/%d, idem=%s)",
                    resp.status_code, method, path, attempt, self.max_retries, idempotency_key,
                )
                if attempt == self.max_retries:
                    raise TMSClientError(
                        f"TMS returned non-JSON {resp.status_code} response after {attempt} attempts",
                        status_code=502,
                        payload={"raw": resp.text[:300]},
                    ) from exc
                await self._sleep_backoff(attempt)
                continue

            data = parsed if isinstance(parsed, dict) else {"data": parsed}
            return resp.status_code, data, attempt

        raise TMSClientError(f"TMS request exhausted retries: {last_exc}")

    async def _sleep_backoff(self, attempt: int) -> None:
        base = min(0.5 * (2 ** (attempt - 1)), 8.0)
        jitter = random.uniform(0.0, 0.35 * base)
        await asyncio.sleep(base + jitter)

    @staticmethod
    def _parse_retry_after(header_val: str | None) -> float:
        if not header_val:
            return 2.5
        try:
            return max(float(header_val), 1.0)
        except ValueError:
            return 2.5

    @staticmethod
    def _safe_json(resp: httpx.Response) -> dict[str, Any]:
        """Diagnostic-only JSON parser for 4xx/5xx error bodies."""
        try:
            parsed = resp.json()
            return parsed if isinstance(parsed, dict) else {"data": parsed}
        except ValueError:
            return {"raw": resp.text[:500]}

    # --- Read Operations ---

    async def iter_ndrs(
        self,
        api_key: str,
        *,
        status: str = "open",
        per_page: int = 50,
        max_pages: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Paginated 50/page NDR reader deduplicated by ndr_id and tolerant of malformed items."""
        seen: set[str] = set()
        page = 1

        while True:
            if max_pages is not None and page > max_pages:
                break
            params: dict[str, Any] = {"status": status, "page": page, "per_page": per_page}
            _, body, _ = await self._request_with_retry("GET", self.endpoints.list_ndrs, api_key, params=params)
            items = body.get("items") or body.get("data") or body.get("ndrs") or []
            if not isinstance(items, list):
                logger.warning("TMS /v1/ndr page=%d returned non-list items (%s); stopping", page, type(items).__name__)
                break
            if not items:
                break

            for item in items:
                if not isinstance(item, dict):
                    logger.warning("Skipping malformed non-dict NDR item on page=%d: %r", page, item)
                    continue
                raw_id = item.get("ndr_id") or item.get("awb")
                if not raw_id:
                    logger.warning("Skipping NDR item missing both ndr_id and awb on page=%d", page)
                    continue
                ndr_id = str(raw_id)
                if ndr_id not in seen:
                    seen.add(ndr_id)
                    yield item

            next_page = body.get("next_page")
            if next_page is None:
                break
            page = int(next_page) if isinstance(next_page, int) and next_page > page else page + 1

    async def get_ndr_by_awb(self, api_key: str, awb: str) -> dict[str, Any] | None:
        _, body, _ = await self._request_with_retry(
            "GET", self.endpoints.list_ndrs, api_key, params={"awb": awb}
        )
        items = body.get("items") or body.get("data") or []
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    return item
        if isinstance(body, dict) and body.get("awb"):
            return body
        return None

    async def get_shipment(self, api_key: str, awb: str) -> dict[str, Any]:
        path = self.endpoints.get_shipment.format(awb=awb)
        _, body, _ = await self._request_with_retry("GET", path, api_key)
        return body

    async def check_pincode(self, api_key: str, pincode: str) -> dict[str, Any]:
        path = self.endpoints.check_pincode.format(pincode=pincode)
        _, body, _ = await self._request_with_retry("GET", path, api_key)
        return body

    async def register_webhook(self, api_key: str, url: str) -> dict[str, Any]:
        _, body, _ = await self._request_with_retry(
            "POST", self.endpoints.register_webhook, api_key, json_body={"url": url}
        )
        return body

    async def create_sandbox_ndr(
        self,
        api_key: str,
        *,
        reason_code: str,
        language: str = "hinglish",
        customer_name: str = "Test Customer",
    ) -> dict[str, Any]:
        _, body, _ = await self._request_with_retry(
            "POST",
            self.endpoints.sandbox_ndr,
            api_key,
            json_body={
                "reason_code": reason_code,
                "language": language,
                "customer_name": customer_name,
            },
        )
        return body

    # --- Crash-Safe Idempotent Write-Back Engine ---

    async def execute_idempotent_write(
        self,
        db: AsyncSession,
        *,
        api_key: str,
        awb: str,
        action_type: str,
        endpoint: str,
        payload: dict[str, Any],
        method: str = "POST",
    ) -> TmsOutbox:
        """
        Persists Idempotency-Key in `tms_outbox` BEFORE hitting the TMS.
        - If the latest outbox row for (tenant, awb, action_type) has the same payload and succeeded,
          short-circuits with zero extra HTTP calls (dedupes double confirmation).
        - If the latest row has the same payload and is pending/failed, reuses its exact persisted
          Idempotency-Key (crash/dropped-response recovery).
        - If the payload changed (including reverting morning -> evening -> morning), creates a
          versioned Idempotency-Key so the updated choice is delivered to TMS.
        """
        tenant_hash = hash_api_key(api_key)
        target_canonical = canonical_json(payload)

        prior_rows = (
            await db.execute(
                select(TmsOutbox)
                .where(
                    TmsOutbox.tenant_key_hash == tenant_hash,
                    TmsOutbox.awb == awb,
                    TmsOutbox.action_type == action_type,
                )
                .order_by(TmsOutbox.created_at.desc(), TmsOutbox.id.desc())
            )
        ).scalars().all()

        latest = prior_rows[0] if prior_rows else None
        latest_canonical = canonical_json(latest.request_payload) if latest and isinstance(latest.request_payload, dict) else None

        if latest is not None and latest_canonical == target_canonical:
            if latest.status == "succeeded":
                logger.info(
                    "Idempotent short-circuit for awb=%s action=%s key=%s",
                    awb, action_type, latest.idempotency_key,
                )
                return latest
            record = latest
        else:
            existing_keys = {r.idempotency_key for r in prior_rows}
            version = len(prior_rows) + 1
            idem_key = make_idempotency_key(
                tenant_hash, awb, action_type, payload, version=version if version > 1 else None
            )
            while idem_key in existing_keys:
                version += 1
                idem_key = make_idempotency_key(
                    tenant_hash, awb, action_type, payload, version=version
                )

            ts = _next_monotonic_utc(latest.created_at if latest else None)
            record = TmsOutbox(
                idempotency_key=idem_key,
                tenant_key_hash=tenant_hash,
                awb=awb,
                action_type=action_type,
                endpoint=endpoint,
                request_payload=payload,
                status="pending",
                attempts=0,
                created_at=ts,
                updated_at=ts,
            )
            db.add(record)
            await db.commit()
            await db.refresh(record)

        return await self.retry_outbox_record(db, record=record, api_key=api_key, method=method)

    async def retry_outbox_record(
        self,
        db: AsyncSession,
        *,
        record: TmsOutbox,
        api_key: str,
        method: str = "POST",
    ) -> TmsOutbox:
        """Executes or retries a persisted TmsOutbox row reusing its exact Idempotency-Key."""
        try:
            status_code, resp_body, attempts_used = await self._request_with_retry(
                method=method,
                path=record.endpoint,
                api_key=api_key,
                json_body=record.request_payload,
                idempotency_key=record.idempotency_key,
            )
            record.attempts += attempts_used
            record.last_http_status = status_code
            record.response_payload = resp_body
            record.status = "succeeded"
            record.last_error = None
            await db.commit()
            await db.refresh(record)
            return record
        except TMSClientError as exc:
            record.attempts += 1
            record.last_http_status = exc.status_code
            record.last_error = str(exc)
            record.status = "failed"
            await db.commit()
            await db.refresh(record)
            raise

    # --- High-Level Write Helpers ---

    async def schedule_reattempt(
        self,
        db: AsyncSession,
        api_key: str,
        awb: str,
        *,
        date_iso: str,
        slot: str,
        note: str = "",
    ) -> TmsOutbox:
        payload: dict[str, Any] = {"date": date_iso, "slot": slot}
        if note:
            payload["note"] = note
        return await self.execute_idempotent_write(
            db,
            api_key=api_key,
            awb=awb,
            action_type="reattempt",
            endpoint=self.endpoints.reattempt.format(awb=awb),
            payload=payload,
        )

    async def update_address(
        self,
        db: AsyncSession,
        api_key: str,
        awb: str,
        *,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
    ) -> TmsOutbox:
        return await self.execute_idempotent_write(
            db,
            api_key=api_key,
            awb=awb,
            action_type="address_update",
            endpoint=self.endpoints.address_update.format(awb=awb),
            payload={"line1": line1, "landmark": landmark, "city": city, "pincode": pincode},
        )

    async def switch_to_prepaid(self, db: AsyncSession, api_key: str, awb: str) -> TmsOutbox:
        return await self.execute_idempotent_write(
            db,
            api_key=api_key,
            awb=awb,
            action_type="prepaid",
            endpoint=self.endpoints.prepaid_switch.format(awb=awb),
            payload={"mode": "prepaid"},
        )

    async def confirm_rto(self, db: AsyncSession, api_key: str, awb: str, *, reason: str) -> TmsOutbox:
        return await self.execute_idempotent_write(
            db,
            api_key=api_key,
            awb=awb,
            action_type="rto",
            endpoint=self.endpoints.rto_confirm.format(awb=awb),
            payload={"reason": reason},
        )

    async def opt_out_shipment(self, db: AsyncSession, api_key: str, awb: str) -> TmsOutbox:
        return await self.execute_idempotent_write(
            db,
            api_key=api_key,
            awb=awb,
            action_type="opt_out",
            endpoint=self.endpoints.opt_out.format(awb=awb),
            payload={},
        )