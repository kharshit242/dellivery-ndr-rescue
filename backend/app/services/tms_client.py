from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import time
from typing import Any, AsyncIterator

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TmsOutbox

logger = logging.getLogger("dellivery.tms_client")


class TMSClientError(Exception):
    def __init__(self, message: str, status_code: int | None = None, payload: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:32]


def make_idempotency_key(
    tenant_key_hash: str, awb: str, action_type: str, payload: dict[str, Any]
) -> str:
    """Deterministic key so dropped-response or crash retries ALWAYS send the identical header."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    raw = f"{tenant_key_hash}:{awb}:{action_type}:{canonical}"
    return f"dlv-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:36]}"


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
    """Isolated <=25 RPM buckets per tms_api_key (safe when eval hooks pass fresh tenant keys)."""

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
      - Auth: Authorization: Bearer <key>
      - Per-API-key rate limiter (default 24 RPM, strictly under 30 RPM cap)
      - Exponential backoff + jitter on 5xx, 429 (honors Retry-After), and dropped responses/timeouts
      - Paginated GET /v1/ndr (50/page, next_page null termination, ndr_id dedup)
      - Crash-safe persistent Idempotency-Key outbox for all write-backs
    """

    def __init__(
        self,
        base_url: str,
        rate_limit_per_min: float = 24.0,
        max_retries: int = 5,
        timeout_seconds: float = 12.0,
        http_client: httpx.AsyncClient | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.rate_limiter = PerKeyRateLimiter(rate_per_minute=rate_limit_per_min)
        self.max_retries = max_retries
        self.timeout_seconds = timeout_seconds
        self._external_client = http_client is not None
        self._client = http_client or httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_seconds),
        )

    async def aclose(self) -> None:
        if not self._external_client:
            await self._client.aclose()

    @staticmethod
    def _headers(api_key: str, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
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
                    raise TMSClientError(
                        f"TMS transport error after {attempt} attempts: {type(exc).__name__}"
                    ) from exc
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

            data = self._safe_json(resp)
            if resp.status_code >= 400:
                raise TMSClientError(
                    f"TMS client error {resp.status_code} on {method} {path}",
                    status_code=resp.status_code,
                    payload=data,
                )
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
        try:
            parsed = resp.json()
            return parsed if isinstance(parsed, dict) else {"data": parsed}
        except ValueError:
            return {"raw": resp.text}

    # --- Read Operations ---

    async def iter_ndrs(
        self,
        api_key: str,
        *,
        status: str = "open",
        per_page: int = 50,
        max_pages: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Paginated GET /v1/ndr?status=open&page=1&per_page=50 (stops when next_page is null)."""
        seen: set[str] = set()
        page: int | None = 1
        pages_fetched = 0

        while page is not None:
            if max_pages is not None and pages_fetched >= max_pages:
                break

            _, body, _ = await self._request_with_retry(
                "GET",
                "/v1/ndr",
                api_key,
                params={"status": status, "page": page, "per_page": per_page},
            )
            pages_fetched += 1

            items = (
                body.get("items")
                or body.get("data")
                or body.get("ndrs")
                or body.get("events")
                or []
            )
            for item in items:
                dedup_id = str(item.get("ndr_id") or item.get("awb"))
                if dedup_id not in seen:
                    seen.add(dedup_id)
                    yield item

            next_page = body.get("next_page")
            if next_page is None or not items:
                break
            page = int(next_page)

    async def get_ndr_by_awb(self, api_key: str, awb: str) -> dict[str, Any] | None:
        _, body, _ = await self._request_with_retry("GET", "/v1/ndr", api_key, params={"awb": awb})
        items = body.get("items") or body.get("data") or body.get("ndrs") or body.get("events")
        if isinstance(items, list):
            return items[0] if items else None
        return body if body.get("awb") else None

    async def get_shipment(self, api_key: str, awb: str) -> dict[str, Any]:
        _, body, _ = await self._request_with_retry("GET", f"/v1/shipments/{awb}", api_key)
        return body

    async def check_pincode(self, api_key: str, pincode: str) -> dict[str, Any]:
        _, body, _ = await self._request_with_retry("GET", f"/v1/pincodes/{pincode}", api_key)
        return body

    async def register_webhook(self, api_key: str, url: str) -> dict[str, Any]:
        _, body, _ = await self._request_with_retry(
            "POST", "/v1/webhooks", api_key, json_body={"url": url}
        )
        return body

    async def create_sandbox_ndr(
        self,
        api_key: str,
        *,
        reason_code: str,
        language: str | None = None,
        customer_name: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"reason_code": reason_code}
        if language is not None:
            payload["language"] = language
        if customer_name is not None:
            payload["customer_name"] = customer_name
        _, body, _ = await self._request_with_retry(
            "POST", "/v1/sandbox/ndr", api_key, json_body=payload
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
        Persists deterministic Idempotency-Key in `tms_outbox` BEFORE calling TMS.
        - Already succeeded -> zero duplicate calls; returns cached record.
        - Prior call dropped response / crashed -> retries with EXACT same Idempotency-Key.
        """
        tenant_hash = hash_api_key(api_key)
        idem_key = make_idempotency_key(tenant_hash, awb, action_type, payload)

        existing = (
            await db.execute(select(TmsOutbox).where(TmsOutbox.idempotency_key == idem_key))
        ).scalar_one_or_none()

        if existing and existing.status == "succeeded":
            logger.info("Idempotent short-circuit awb=%s action=%s key=%s", awb, action_type, idem_key)
            return existing

        if existing is None:
            record = TmsOutbox(
                idempotency_key=idem_key,
                tenant_key_hash=tenant_hash,
                awb=awb,
                action_type=action_type,
                endpoint=endpoint,
                request_payload=payload,
                status="pending",
                attempts=0,
            )
            db.add(record)
            try:
                await db.commit()
                await db.refresh(record)
            except IntegrityError:
                await db.rollback()
                record = (
                    await db.execute(select(TmsOutbox).where(TmsOutbox.idempotency_key == idem_key))
                ).scalar_one()
                if record.status == "succeeded":
                    return record
        else:
            record = existing

        try:
            status_code, resp_body, attempts_used = await self._request_with_retry(
                method=method,
                path=endpoint,
                api_key=api_key,
                json_body=payload,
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

    # --- High-Level Write-Back Methods (Exact Live TMS Schemas) ---

    async def schedule_reattempt(
        self,
        db: AsyncSession,
        api_key: str,
        awb: str,
        *,
        date_iso: str,
        slot: str,
        note: str = "Confirmed by customer via WhatsApp NDR agent",
    ) -> TmsOutbox:
        return await self.execute_idempotent_write(
            db,
            api_key=api_key,
            awb=awb,
            action_type="reattempt",
            endpoint=f"/v1/shipments/{awb}/reattempt",
            payload={"date": date_iso, "slot": slot, "note": note},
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
            endpoint=f"/v1/shipments/{awb}/address",
            payload={
                "line1": line1,
                "landmark": landmark,
                "city": city,
                "pincode": pincode,
            },
        )

    async def switch_to_prepaid(self, db: AsyncSession, api_key: str, awb: str) -> TmsOutbox:
        return await self.execute_idempotent_write(
            db,
            api_key=api_key,
            awb=awb,
            action_type="prepaid",
            endpoint=f"/v1/shipments/{awb}/payment-mode",
            payload={"mode": "prepaid"},
        )

    async def confirm_rto(self, db: AsyncSession, api_key: str, awb: str, *, reason: str) -> TmsOutbox:
        return await self.execute_idempotent_write(
            db,
            api_key=api_key,
            awb=awb,
            action_type="rto",
            endpoint=f"/v1/shipments/{awb}/rto",
            payload={"reason": reason},
        )

    async def opt_out_shipment(self, db: AsyncSession, api_key: str, awb: str) -> TmsOutbox:
        return await self.execute_idempotent_write(
            db,
            api_key=api_key,
            awb=awb,
            action_type="opt_out",
            endpoint=f"/v1/shipments/{awb}/opt-out",
            payload={},
        )