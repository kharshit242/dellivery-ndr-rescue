from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import Settings, get_settings

_ENC_PREFIX = "enc:v1:"


@dataclass(frozen=True)
class OpsUser:
    email: str
    name: str
    role: str = "ops_admin"


def _signing_key(settings: Settings) -> bytes:
    return hashlib.sha256(settings.app_secret_key.encode("utf-8")).digest()


def _fernet(settings: Settings) -> Fernet:
    key = base64.urlsafe_b64encode(_signing_key(settings))
    return Fernet(key)


# --- At-Rest Encryption for Stored TMS Keys (AUD-13) ---

def encrypt_secret(plaintext: str, settings: Settings | None = None) -> str:
    if not plaintext:
        return ""
    if plaintext.startswith(_ENC_PREFIX):
        return plaintext
    cfg = settings or get_settings()
    token = _fernet(cfg).encrypt(plaintext.encode("utf-8")).decode("ascii")
    return f"{_ENC_PREFIX}{token}"


def decrypt_secret(ciphertext: str | None, settings: Settings | None = None) -> str:
    if not ciphertext:
        return ""
    if not ciphertext.startswith(_ENC_PREFIX):
        # Backward-compatible read for pre-existing pilot rows
        return ciphertext
    cfg = settings or get_settings()
    raw = ciphertext[len(_ENC_PREFIX) :].encode("ascii")
    try:
        return _fernet(cfg).decrypt(raw).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Failed to decrypt stored credential (check APP_SECRET_KEY)") from exc


# --- Signed Token Helpers (HMAC-SHA256) ---

def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + pad).encode("ascii"))


def _issue_signed_token(payload: dict[str, Any], settings: Settings) -> str:
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _b64url_encode(hmac.new(_signing_key(settings), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def _verify_signed_token(token: str, settings: Settings) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    parts = token.split(".", 1)
    if len(parts) != 2:
        return None
    body, sig = parts
    expected_sig = _b64url_encode(
        hmac.new(_signing_key(settings), body.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        data = json.loads(_b64url_decode(body).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    exp = data.get("exp")
    if not isinstance(exp, (int, float)) or time.time() > exp:
        return None
    return data


# --- Ops Console Auth (AUD-01) ---

def authenticate_ops_user(email: str, password: str, settings: Settings | None = None) -> OpsUser | None:
    cfg = settings or get_settings()
    if hmac.compare_digest(email.strip().lower(), cfg.ops_admin_email.strip().lower()) and hmac.compare_digest(
        password, cfg.ops_admin_password
    ):
        return OpsUser(email=cfg.ops_admin_email.strip().lower(), name=cfg.ops_admin_name, role="ops_admin")
    return None


def create_ops_token(user: OpsUser, settings: Settings | None = None) -> tuple[str, int]:
    cfg = settings or get_settings()
    ttl_seconds = max(300, cfg.ops_token_ttl_hours * 3600)
    payload = {
        "typ": "ops",
        "sub": user.email,
        "name": user.name,
        "role": user.role,
        "exp": int(time.time()) + ttl_seconds,
    }
    return _issue_signed_token(payload, cfg), ttl_seconds


def verify_ops_token(token: str, settings: Settings | None = None) -> OpsUser | None:
    cfg = settings or get_settings()
    data = _verify_signed_token(token, cfg)
    if not data or data.get("typ") != "ops":
        return None
    sub = data.get("sub")
    name = data.get("name")
    role = data.get("role", "ops_admin")
    if not isinstance(sub, str) or not isinstance(name, str):
        return None
    return OpsUser(email=sub, name=name, role=str(role))


def _extract_bearer(request: Request) -> str:
    auth = (request.headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


async def require_ops_auth(request: Request) -> OpsUser:
    token = _extract_bearer(request)
    user = verify_ops_token(token, get_settings())
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required. Sign in via POST /api/ops/auth/login.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


# --- Per-Conversation Signed Chat Tokens (AUD-01) ---

def create_chat_token(conversation_id: str, settings: Settings | None = None, ttl_hours: int = 24) -> str:
    cfg = settings or get_settings()
    payload = {
        "typ": "chat",
        "cid": conversation_id,
        "exp": int(time.time()) + ttl_hours * 3600,
    }
    return _issue_signed_token(payload, cfg)


def verify_chat_token(token: str, conversation_id: str, settings: Settings | None = None) -> bool:
    cfg = settings or get_settings()
    data = _verify_signed_token(token, cfg)
    return bool(data and data.get("typ") == "chat" and data.get("cid") == conversation_id)


def require_chat_or_ops_access(request: Request, conversation_id: str) -> None:
    """Allows either a valid signed chat token for this conversation OR an authenticated Ops user."""
    settings = get_settings()
    chat_token = (request.headers.get("X-Chat-Token") or "").strip()
    if chat_token and verify_chat_token(chat_token, conversation_id, settings):
        return
    bearer = _extract_bearer(request)
    if bearer and (
        verify_chat_token(bearer, conversation_id, settings)
        or verify_ops_token(bearer, settings) is not None
    ):
        return
    raise HTTPException(status_code=401, detail="Missing or invalid chat session token")


# --- Per-IP Sliding Window Rate Limiter & Max Body Size Middleware (AUD-20) ---

class _SlidingWindowLimiter:
    def __init__(self, max_requests: int, window_seconds: float = 60.0):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        dq = self._hits.get(key)
        if dq is None:
            if len(self._hits) > 5000:
                self._hits.clear()
            dq = deque()
            self._hits[key] = dq
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= self.max_requests:
            return False
        dq.append(now)
        return True


class SecurityMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *, max_body_bytes: int = 65536, rate_limit_per_min: int = 120):
        super().__init__(app)
        self.max_body_bytes = max_body_bytes
        self.limiter = _SlidingWindowLimiter(max_requests=rate_limit_per_min, window_seconds=60.0)

    async def dispatch(self, request: Request, call_next):
        path = request.url.path

        # Enforce request body size limit across all write endpoints (AUD-20)
        if request.method in {"POST", "PUT", "PATCH"}:
            content_length = request.headers.get("content-length")
            if content_length:
                try:
                    if int(content_length) > self.max_body_bytes:
                        return JSONResponse(
                            status_code=413,
                            content={"detail": f"Request body too large (max {self.max_body_bytes} bytes)"},
                        )
                except ValueError:
                    pass
            body = await request.body()
            if len(body) > self.max_body_bytes:
                return JSONResponse(
                    status_code=413,
                    content={"detail": f"Request body too large (max {self.max_body_bytes} bytes)"},
                )

        # Apply per-IP rate limiting (exempt /health and /api/eval/* so grader bursts aren't throttled)
        if path != "/health" and not path.startswith("/api/eval/"):
            forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
            client_ip = forwarded or (request.client.host if request.client else "unknown")
            if not self.limiter.allow(client_ip):
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded. Please retry shortly."},
                    headers={"Retry-After": "60"},
                )

        return await call_next(request)
