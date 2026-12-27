from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import time
from collections import OrderedDict
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TmsOutbox

logger = logging.getLogger("dellivery.tms_client")

DELIVERY_ACTION_TYPES = ("reattempt", "address_update", "prepaid", "rto")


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
    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        payload: Any = None,
        attempts_used: int = 1,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload
        self.attempts_used = max(1, attempts_used)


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
    while deliberate payload or cross-action transitions get a fresh versioned key.
    """
    canonical = canonical_json(payload)
    suffix = f":v{version}" if version is not None and version > 1 else ""
    raw = f"{tenant_key_hash}:{awb}:{action_type}:{canonical}{suffix}"
    return f"dlv-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:36]}"


def _next_monotonic_utc(previous: datetime | None) -> datetime:
    now = datetime.now(UTC)
    if previous is None:
        return now
    prev_utc = previous if previous.tzinfo is not None else previous.replace(tzinfo=UTC)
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

    def is_idle(self) -> bool:
        return not self._lock.locked() and time.monotonic() >= self.blocked_until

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
    """Maintains bounded isolated <=25 RPM buckets per tms_api_key (safe for multi-tenant eval hooks)."""

    def __init__(self, rate_per_minute: float = 24.0, max_buckets: int = 2048):
        self.rate_per_minute = rate_per_minute
        self.max_buckets = max_buckets
        self._buckets: OrderedDict[str, _TokenBucket] = OrderedDict()

    def _bucket(self, api_key: str) -> _TokenBucket:
        key_hash = hash_api_key(api_key)
        bucket = self._buckets.get(key_hash)
        if bucket is not None:
            self._buckets.move_to_end(key_hash)
            return bucket

        if len(self._buckets) >= self.max_buckets:
            for k, b in list(self._buckets.items()):
                if b.is_idle():
                    self._buckets.pop(k, None)
                    break

        bucket = _TokenBucket(rate_per_minute=self.rate_per_minute)
        self._buckets[key_hash] = bucket
        return bucket

    async def acquire(self, api_key: str) -> None:
        await self._bucket(api_key).acquire()

    async def penalize(self, api_key: str, retry_after_seconds: float) -> None:
        await self._bucket(api_key).penalize(retry_after_seconds)


class TMSClient:
    """
    Resilient async client for the Dellivery Mock TMS Sandbox:
      - Per-API-key bounded token bucket (default 24 RPM, strictly under 30 RPM limit)
      - Exponential backoff + jitter on 5xx, 429 (honoring Retry-After), non-JSON 2xx, and dropped responses
      - Multi-page NDR ingestion (50/page) deduplicated by ndr_id and tolerant of malformed items
      - Crash-safe persistent Idempotency-Key outbox with cross-action versioning & stale-write superseding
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
                    method,
                    path,
                    attempt,
                    self.max_retries,
                    idempotency_key,
                    type(exc).__name__,
                )
                if attempt == self.max_retries:
                    raise TMSClientError(
                        f"TMS transport error after {attempt} attempts: {exc}",
                        attempts_used=attempt,
                    ) from exc
                await self._sleep_backoff(attempt)
                continue

            if resp.status_code == 429:
                retry_after = self._parse_retry_after(resp.headers.get("Retry-After"))
                await self.rate_limiter.penalize(api_key, retry_after)
                logger.warning("TMS 429 rate-limited (%s %s); sleeping %.2fs", method, path, retry_after)
                if attempt == self.max_retries:
                    raise TMSClientError(
                        "TMS rate limit exceeded after retries",
                        status_code=429,
                        attempts_used=attempt,
                    )
                continue

            if resp.status_code >= 500:
                logger.warning(
                    "TMS %d error (%s %s, attempt %d/%d, idem=%s)",
                    resp.status_code,
                    method,
                    path,
                    attempt,
                    self.max_retries,
                    idempotency_key,
                )
                if attempt == self.max_retries:
                    raise TMSClientError(
                        f"TMS returned {resp.status_code} after {attempt} attempts",
                        status_code=resp.status_code,
                        payload=self._safe_json(resp),
                        attempts_used=attempt,
                    )
                await self._sleep_backoff(attempt)
                continue

            if resp.status_code >= 400:
                raise TMSClientError(
                    f"TMS client error {resp.status_code} on {method} {path}",
                    status_code=resp.status_code,
                    payload=self._safe_json(resp),
                    attempts_used=attempt,
                )

            if resp.status_code == 204:
                return resp.status_code, {}, attempt

            try:
                parsed = resp.json()
            except ValueError as exc:
                last_exc = exc
                logger.warning(
                    "TMS returned non-JSON %d body (%s %s, attempt %d/%d, idem=%s)",
                    resp.status_code,
                    method,
                    path,
                    attempt,
                    self.max_retries,
                    idempotency_key,
                )
                if attempt == self.max_retries:
                    raise TMSClientError(
                        f"TMS returned non-JSON {resp.status_code} response after {attempt} attempts",
                        status_code=502,
                        payload={"raw": resp.text[:300]},
                        attempts_used=attempt,
                    ) from exc
                await self._sleep_backoff(attempt)
                continue

            data = parsed if isinstance(parsed, dict) else {"data": parsed}
            return resp.status_code, data, attempt

        raise TMSClientError(f"TMS request exhausted retries: {last_exc}", attempts_used=self.max_retries)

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

    async def list_ndrs_page(
        self,
        api_key: str,
        *,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
    ) -> tuple[list[dict[str, Any]], int | None]:
        """Fetches a single NDR page, skipping malformed non-dict items, and returns (items, next_page)."""
        params: dict[str, Any] = {"status": status, "page": page, "per_page": per_page}
        _, body, _ = await self._request_with_retry("GET", self.endpoints.list_ndrs, api_key, params=params)
        raw_items = body.get("items") or body.get("data") or body.get("ndrs") or []
        if not isinstance(raw_items, list):
            logger.warning("TMS /v1/ndr page=%d returned non-list items (%s)", page, type(raw_items).__name__)
            return [], None

        valid_items: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                logger.warning(
                    "Skipping malformed non-dict NDR item on page=%d (type=%s)",
                    page,
                    type(item).__name__,
                )
                continue
            if not (item.get("ndr_id") or item.get("awb")):
                logger.warning("Skipping NDR item missing both ndr_id and awb on page=%d", page)
                continue
            valid_items.append(item)

        raw_next = body.get("next_page")
        next_page: int | None = None
        if raw_next is not None:
            try:
                parsed_next = int(raw_next)
                next_page = parsed_next if parsed_next > page else page + 1
            except (TypeError, ValueError):
                next_page = None
        return valid_items, next_page

    async def iter_ndrs(
        self,
        api_key: str,
        *,
        status: str = "open",
        per_page: int = 50,
        start_page: int = 1,
        max_pages: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Paginated 50/page NDR reader deduplicated by ndr_id and tolerant of malformed items."""
        seen: set[str] = set()
        page = max(1, start_page)
        pages_fetched = 0

        while True:
            if max_pages is not None and pages_fetched >= max_pages:
                break
            items, next_page = await self.list_ndrs_page(
                api_key, status=status, page=page, per_page=per_page
            )
            pages_fetched += 1
            if not items:
                if next_page is None:
                    break
                page = next_page
                continue

            for item in items:
                ndr_id = str(item.get("ndr_id") or item.get("awb"))
                if ndr_id not in seen:
                    seen.add(ndr_id)
                    yield item

            if next_page is None:
                break
            page = next_page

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

    # --- Crash-Safe Idempotent Write-Back Engine (AUD-02, AUD-03, AUD-37) ---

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
        - Compares against the latest active delivery write of ANY delivery action type (AUD-03),
          so `reattempt -> rto -> reattempt` always sends a fresh versioned write to TMS.
        - Marks older pending/failed delivery writes as `superseded` when a newer intent is confirmed (AUD-02),
          so background retries never replay an obsolete write after customer cancellation.
        - Reuses the exact persisted Idempotency-Key for retries of the same pending/failed intent.
        """
        tenant_hash = hash_api_key(api_key)
        target_canonical = canonical_json(payload)
        is_delivery_action = action_type in DELIVERY_ACTION_TYPES

        stmt = (
            select(TmsOutbox)
            .where(
                TmsOutbox.tenant_key_hash == tenant_hash,
                TmsOutbox.awb == awb,
            )
            .order_by(TmsOutbox.created_at.desc(), TmsOutbox.id.desc())
        )
        if is_delivery_action:
            stmt = stmt.where(TmsOutbox.action_type.in_(DELIVERY_ACTION_TYPES))
        else:
            stmt = stmt.where(TmsOutbox.action_type == action_type)

        prior_rows = (await db.execute(stmt)).scalars().all()
        latest_active = next(
            (r for r in prior_rows if r.status not in {"superseded", "rejected"}),
            None,
        )
        latest_canonical = (
            canonical_json(latest_active.request_payload)
            if latest_active is not None and isinstance(latest_active.request_payload, dict)
            else None
        )

        if (
            latest_active is not None
            and latest_active.action_type == action_type
            and latest_canonical == target_canonical
        ):
            if latest_active.status == "succeeded":
                logger.info(
                    "Idempotent short-circuit for awb=%s action=%s key=%s",
                    awb,
                    action_type,
                    latest_active.idempotency_key,
                )
                return latest_active
            record = latest_active
        else:
            for row in prior_rows:
                if row.status in {"pending", "failed"}:
                    row.status = "superseded"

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

            latest_ts = prior_rows[0].created_at if prior_rows else None
            ts = _next_monotonic_utc(latest_ts)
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
        endpoint = record.endpoint
        payload = record.request_payload
        idem_key = record.idempotency_key
        # Release any open read transaction before awaiting external TMS HTTP calls (AUD-21)
        if db.in_transaction():
            await db.commit()
        try:
            status_code, resp_body, attempts_used = await self._request_with_retry(
                method=method,
                path=endpoint,
                api_key=api_key,
                json_body=payload,
                idempotency_key=idem_key,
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
            record.attempts += exc.attempts_used
            record.last_http_status = exc.status_code
            record.last_error = str(exc)
            if exc.status_code is not None and 400 <= exc.status_code < 500 and exc.status_code != 429:
                record.status = "rejected"
            else:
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
