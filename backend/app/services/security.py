from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import Settings, get_settings
from app.db.models import RevokedToken
from app.db.session import get_db

OPS_SESSION_COOKIE_NAME = "dellivery_ops_session"
_SCRYPT_PREFIX = "scrypt$"
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_ENC_PREFIX = "enc:v1:"
_DEFAULT_INSECURE_SECRETS = {
    "",
    "dev-insecure-change-me-in-production",
    "replace_with_random_32_byte_secret",
}
_DEFAULT_INSECURE_PASSWORDS = {
    "",
    "DelliveryOps@2026",
    "Oc6dsF89z7MxI_56yr4bfc47",
}
_DEFAULT_INSECURE_WEBHOOK_SECRETS = {
    "",
    "replace_with_random_webhook_secret",
}
_CHAT_MSG_CID_RE = re.compile(r"^/api/(?:chat|eval/conversations)/([^/]+)/messages$")


@dataclass(frozen=True)
class OpsUser:
    email: str
    name: str
    role: str = "ops_admin"


def validate_production_security(settings: Settings) -> None:
    """Fail fast on startup in production if default/weak secrets remain configured (AUD-01, AUD-13)."""
    if settings.environment.lower() != "production":
        return
    secret = (settings.app_secret_key or "").strip()
    if secret in _DEFAULT_INSECURE_SECRETS or len(secret) < 32:
        raise RuntimeError(
            "Refusing to start in production: APP_SECRET_KEY must be a strong random secret (>= 32 chars)."
        )
    admin_hash = (settings.ops_admin_password_hash or "").strip()
    admin_pw = (settings.ops_admin_password or "").strip()
    if admin_hash:
        if not is_valid_scrypt_hash(admin_hash):
            raise RuntimeError(
                "Refusing to start in production: OPS_ADMIN_PASSWORD_HASH must be a valid scrypt$ hash."
            )
    elif admin_pw in _DEFAULT_INSECURE_PASSWORDS or len(admin_pw) < 12:
        raise RuntimeError(
            "Refusing to start in production: OPS_ADMIN_PASSWORD must be changed from the default (>= 12 chars)."
        )
    raw_users = (settings.ops_users_json or "").strip()
    if raw_users:
        try:
            parsed_users = json.loads(raw_users)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Refusing to start in production: OPS_USERS_JSON is not valid JSON.") from exc
        if not isinstance(parsed_users, list):
            raise RuntimeError("Refusing to start in production: OPS_USERS_JSON must be a JSON list.")
        for entry in parsed_users:
            if not isinstance(entry, dict):
                continue
            pw_hash = str(entry.get("password_hash") or "").strip()
            pw = str(entry.get("password") or "").strip()
            if pw_hash:
                if not is_valid_scrypt_hash(pw_hash):
                    raise RuntimeError(
                        "Refusing to start in production: OPS_USERS_JSON password_hash entries must be valid scrypt$ hashes."
                    )
            elif pw in _DEFAULT_INSECURE_PASSWORDS or len(pw) < 12:
                raise RuntimeError(
                    "Refusing to start in production: all OPS_USERS_JSON accounts require strong passwords (>= 12 chars)."
                )
    wh_secret = (settings.tms_webhook_secret or "").strip()
    if wh_secret in _DEFAULT_INSECURE_WEBHOOK_SECRETS or len(wh_secret) < 16:
        raise RuntimeError(
            "Refusing to start in production: TMS_WEBHOOK_SECRET must be a strong random secret (>= 16 chars)."
        )


def _derive_fernet_key(secret: str) -> bytes:
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _signing_key(settings: Settings) -> bytes:
    return hashlib.sha256(settings.app_secret_key.encode("utf-8")).digest()


def _fernet(settings: Settings) -> MultiFernet:
    keys = [Fernet(_derive_fernet_key(settings.app_secret_key))]
    for raw_prev in (settings.app_secret_key_previous or "").split(","):
        prev = raw_prev.strip()
        if prev and prev != settings.app_secret_key:
            keys.append(Fernet(_derive_fernet_key(prev)))
    return MultiFernet(keys)


# --- At-Rest Encryption for Stored TMS Keys with MultiFernet Rotation (AUD-13) ---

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


# --- Signed Token Helpers (HMAC-SHA256) + Server-Side Revocation Store ---

_REVOKED_JTIS: dict[str, float] = {}


def _prune_revoked_jtis(now: float | None = None) -> None:
    ts = now if now is not None else time.time()
    expired = [jti for jti, exp in _REVOKED_JTIS.items() if exp <= ts]
    for jti in expired:
        _REVOKED_JTIS.pop(jti, None)


def clear_revoked_tokens() -> None:
    """Test helper to reset in-memory revocation state."""
    _REVOKED_JTIS.clear()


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


# --- Ops Console Auth, Per-Agent RBAC & Revocation (AUD-01) ---
# --- Password Hashing (stdlib scrypt — zero extra runtime dependencies) ---

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_SCRYPT_DKLEN
    )
    return f"{_SCRYPT_PREFIX}{_b64url_encode(salt)}${_b64url_encode(dk)}"


def is_valid_scrypt_hash(value: str) -> bool:
    if not value or not value.startswith(_SCRYPT_PREFIX):
        return False
    parts = value.split("$")
    if len(parts) != 3:
        return False
    try:
        salt = _b64url_decode(parts[1])
        dk = _b64url_decode(parts[2])
    except Exception:
        return False
    return len(salt) >= 16 and len(dk) == _SCRYPT_DKLEN


def verify_password(candidate: str, stored_or_hash: str) -> bool:
    if not candidate or not stored_or_hash:
        return False
    if stored_or_hash.startswith(_SCRYPT_PREFIX):
        parts = stored_or_hash.split("$")
        if len(parts) != 3:
            return False
        try:
            salt = _b64url_decode(parts[1])
            expected = _b64url_decode(parts[2])
            derived = hashlib.scrypt(
                candidate.encode("utf-8"),
                salt=salt,
                n=_SCRYPT_N,
                r=_SCRYPT_R,
                p=_SCRYPT_P,
                dklen=len(expected),
            )
        except Exception:
            return False
        return hmac.compare_digest(derived, expected)
    return hmac.compare_digest(candidate, stored_or_hash)


def _configured_ops_accounts(settings: Settings) -> list[tuple[str, str, str, str]]:
    """Returns configured (email_lower, password_or_scrypt_hash, display_name, role) tuples."""
    accounts: list[tuple[str, str, str, str]] = []
    seen_emails: set[str] = set()

    raw_users = (settings.ops_users_json or "").strip()
    if raw_users:
        try:
            parsed = json.loads(raw_users)
        except json.JSONDecodeError:
            parsed = []
        if isinstance(parsed, list):
            for entry in parsed:
                if not isinstance(entry, dict):
                    continue
                email = str(entry.get("email") or "").strip().lower()
                credential = str(entry.get("password_hash") or entry.get("password") or "")
                name = str(entry.get("name") or email).strip()
                role = str(entry.get("role") or "ops_agent").strip().lower()
                if role not in {"ops_admin", "ops_agent"}:
                    role = "ops_agent"
                if email and credential and email not in seen_emails:
                    seen_emails.add(email)
                    accounts.append((email, credential, name, role))

    admin_email = settings.ops_admin_email.strip().lower()
    admin_credential = (settings.ops_admin_password_hash or "").strip() or settings.ops_admin_password
    if admin_email and admin_credential and admin_email not in seen_emails:
        accounts.append((admin_email, admin_credential, settings.ops_admin_name, "ops_admin"))
    return accounts


def authenticate_ops_user(email: str, password: str, settings: Settings | None = None) -> OpsUser | None:
    cfg = settings or get_settings()
    target_email = email.strip().lower()
    for acc_email, acc_credential, acc_name, acc_role in _configured_ops_accounts(cfg):
        if hmac.compare_digest(target_email, acc_email) and verify_password(password, acc_credential):
            return OpsUser(email=acc_email, name=acc_name, role=acc_role)
    return None


def create_ops_token(user: OpsUser, settings: Settings | None = None) -> tuple[str, int]:
    cfg = settings or get_settings()
    ttl_seconds = max(300, cfg.ops_token_ttl_hours * 3600)
    payload = {
        "typ": "ops",
        "jti": str(uuid.uuid4()),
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
    jti = data.get("jti")
    if isinstance(jti, str):
        _prune_revoked_jtis()
        if jti in _REVOKED_JTIS:
            return None
    sub = data.get("sub")
    name = data.get("name")
    role = data.get("role", "ops_admin")
    if not isinstance(sub, str) or not isinstance(name, str):
        return None
    return OpsUser(email=sub, name=name, role=str(role))


def revoke_ops_token(token: str, settings: Settings | None = None) -> bool:
    """Revokes a valid ops token server-side until its natural expiration (AUD-01)."""
    cfg = settings or get_settings()
    data = _verify_signed_token(token, cfg)
    if not data or data.get("typ") != "ops":
        return False
    jti = data.get("jti")
    exp = data.get("exp")
    if not isinstance(jti, str) or not isinstance(exp, (int, float)):
        return False
    _prune_revoked_jtis()
    if len(_REVOKED_JTIS) >= 10000:
        # Evict oldest-expiring revocations instead of wiping active revocations (AUD-01)
        oldest = sorted(_REVOKED_JTIS.items(), key=lambda kv: kv[1])[:1000]
        for old_jti, _ in oldest:
            _REVOKED_JTIS.pop(old_jti, None)
    _REVOKED_JTIS[jti] = float(exp)
    return True


def _extract_bearer(request: Request) -> str:
    auth = (request.headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def extract_ops_token(request: Request) -> tuple[str, bool]:
    """Returns (token, from_cookie), preferring Authorization Bearer over HttpOnly cookie (AUD-01)."""
    bearer = _extract_bearer(request)
    if bearer:
        return bearer, False
    cookie = (request.cookies.get(OPS_SESSION_COOKIE_NAME) or "").strip()
    return (cookie, True) if cookie else ("", False)


async def persist_revoked_token(
    db: AsyncSession, token: str, settings: Settings | None = None
) -> bool:
    """Persists token revocation in DB (survives restarts & multiple replicas) + L1 cache (AUD-01, AUD-42)."""
    cfg = settings or get_settings()
    data = _verify_signed_token(token, cfg)
    if not data or data.get("typ") != "ops":
        return False
    jti = data.get("jti")
    exp = data.get("exp")
    if not isinstance(jti, str) or not isinstance(exp, (int, float)):
        return False

    revoke_ops_token(token, cfg)
    now_dt = datetime.now(UTC)
    exp_dt = datetime.fromtimestamp(float(exp), tz=UTC)
    try:
        await db.execute(delete(RevokedToken).where(RevokedToken.expires_at <= now_dt))
        db.add(RevokedToken(jti=jti, expires_at=exp_dt, revoked_at=now_dt))
        await db.commit()
    except IntegrityError:
        await db.rollback()
    return True


async def verify_ops_token_with_db(
    db: AsyncSession, token: str, settings: Settings | None = None
) -> OpsUser | None:
    """Verifies signature, expiry, L1 revocation cache, and persistent DB revocation table."""
    cfg = settings or get_settings()
    user = verify_ops_token(token, cfg)
    if user is None:
        return None
    data = _verify_signed_token(token, cfg)
    jti = data.get("jti") if data else None
    if isinstance(jti, str):
        hit = (
            await db.execute(select(RevokedToken.jti).where(RevokedToken.jti == jti).limit(1))
        ).scalar_one_or_none()
        if hit is not None:
            exp = data.get("exp") if data else None
            if isinstance(exp, (int, float)):
                _REVOKED_JTIS[jti] = float(exp)
            return None
    return user


async def require_ops_auth(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> OpsUser:
    token, from_cookie = extract_ops_token(request)
    if from_cookie and request.method.upper() in _STATE_CHANGING_METHODS:
        xrw = (request.headers.get("X-Requested-With") or "").strip()
        if not xrw:
            raise HTTPException(
                status_code=403,
                detail="Missing X-Requested-With CSRF protection header for cookie-authenticated request.",
            )
    user = await verify_ops_token_with_db(db, token, get_settings()) if token else None
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required. Sign in via POST /api/ops/auth/login.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def require_ops_role(*allowed_roles: str):
    async def _dependency(user: OpsUser = Depends(require_ops_auth)) -> OpsUser:
        if user.role not in allowed_roles:
            raise HTTPException(
                status_code=403,
                detail=f"Insufficient permissions (requires role: {', '.join(allowed_roles)}).",
            )
        return user

    return _dependency


require_ops_admin = require_ops_role("ops_admin")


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


async def require_chat_or_ops_access(
    request: Request,
    conversation_id: str,
    db: AsyncSession | None = None,
) -> None:
    """Allows either a valid signed chat token for this conversation OR an authenticated Ops user."""
    settings = get_settings()
    chat_token = (request.headers.get("X-Chat-Token") or "").strip()
    if chat_token and verify_chat_token(chat_token, conversation_id, settings):
        return
    bearer = _extract_bearer(request)
    if bearer and verify_chat_token(bearer, conversation_id, settings):
        return
    ops_token, _ = extract_ops_token(request)
    if ops_token:
        user = (
            await verify_ops_token_with_db(db, ops_token, settings)
            if db is not None
            else verify_ops_token(ops_token, settings)
        )
        if user is not None:
            return
    raise HTTPException(status_code=401, detail="Missing or invalid chat session token")


# --- Trusted-Proxy Client IP Extraction (AUD-20) ---

def _extract_ip_from_headers(
    headers: Headers,
    client_host: str | None,
    trusted_proxy_hops: int,
) -> str:
    if trusted_proxy_hops > 0:
        raw_xff = headers.get("x-forwarded-for") or ""
        hops = [part.strip() for part in raw_xff.split(",") if part.strip()]
        if hops:
            # Take the rightmost client entry appended by our trusted edge proxy, ignoring spoofed prefixes
            idx = max(0, len(hops) - trusted_proxy_hops)
            return hops[idx]
    return client_host or "unknown"


def extract_client_ip(request: Request, settings: Settings | None = None) -> str:
    cfg = settings or get_settings()
    client_host = request.client.host if request.client else None
    return _extract_ip_from_headers(request.headers, client_host, cfg.trusted_proxy_hops)


# --- Sliding Window Rate Limiters & Pure-ASGI Security Middleware (AUD-20, AUD-36) ---

class RateLimiterProtocol(Protocol):
    """Pluggable backend interface so Redis can replace the in-memory limiter when scaling >1 replica (AUD-20, AUD-42)."""

    def allow(self, key: str) -> bool: ...


class _SlidingWindowLimiter:
    def __init__(self, max_requests: int, window_seconds: float = 60.0):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()

    def _evict_stale(self, cutoff: float) -> None:
        stale = [k for k, d in self._hits.items() if not d or d[-1] <= cutoff]
        for k in stale:
            self._hits.pop(k, None)
        while len(self._hits) >= 5000:
            self._hits.popitem(last=False)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        dq = self._hits.get(key)
        if dq is None:
            if len(self._hits) >= 5000:
                self._evict_stale(cutoff)
            dq = deque()
            self._hits[key] = dq
        else:
            self._hits.move_to_end(key)
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= self.max_requests:
            return False
        dq.append(now)
        return True


class SecurityMiddleware:
    """
    Pure-ASGI security middleware enforcing:
    1. Streaming request-body size caps without buffering unbounded payloads (413)
    2. Trusted-proxy per-IP, per-eval-tenant, per-conversation, and sandbox-NDR rate limits (429)
    3. Defense-in-depth HTTP security headers (HSTS, XFO, XCTO, Referrer-Policy, Permissions-Policy)
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body_bytes: int = 65536,
        rate_limit_per_min: int = 120,
        eval_rate_limit_per_min: int = 600,
        per_conversation_rate_limit_per_min: int = 30,
        sandbox_ndr_rate_limit_per_hour: int = 20,
        login_rate_limit_per_5min: int = 15,
    ):
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.ip_limiter = _SlidingWindowLimiter(max_requests=rate_limit_per_min, window_seconds=60.0)
        self.eval_limiter = _SlidingWindowLimiter(max_requests=eval_rate_limit_per_min, window_seconds=60.0)
        self.conv_limiter = _SlidingWindowLimiter(
            max_requests=per_conversation_rate_limit_per_min, window_seconds=60.0
        )
        self.sandbox_limiter = _SlidingWindowLimiter(
            max_requests=sandbox_ndr_rate_limit_per_hour, window_seconds=3600.0
        )
        self.login_limiter = _SlidingWindowLimiter(
            max_requests=login_rate_limit_per_5min, window_seconds=300.0
        )

    @staticmethod
    def _security_headers(scope: Scope, headers: Headers) -> dict[str, str]:
        out = {
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "strict-origin-when-cross-origin",
            "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
        }
        settings = get_settings()
        proto = (headers.get("x-forwarded-proto") or scope.get("scheme") or "").lower()
        if settings.environment.lower() == "production" or proto == "https":
            out["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return out

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "/")
        headers = Headers(scope=scope)
        sec_headers = self._security_headers(scope, headers)
        downstream_receive = receive
        buffered_body: bytes | None = None

        # 1. Streaming request-body size enforcement across all write endpoints (AUD-20)
        if method in {"POST", "PUT", "PATCH"}:
            content_length = headers.get("content-length")
            if content_length:
                try:
                    if int(content_length) > self.max_body_bytes:
                        resp = JSONResponse(
                            status_code=413,
                            content={"detail": f"Request body too large (max {self.max_body_bytes} bytes)"},
                            headers=sec_headers,
                        )
                        await resp(scope, receive, send)
                        return
                except ValueError:
                    pass

            chunks: list[bytes] = []
            total_size = 0
            while True:
                msg = await receive()
                if msg["type"] == "http.disconnect":
                    return
                part = msg.get("body", b"")
                total_size += len(part)
                if total_size > self.max_body_bytes:
                    resp = JSONResponse(
                        status_code=413,
                        content={"detail": f"Request body too large (max {self.max_body_bytes} bytes)"},
                        headers=sec_headers,
                    )
                    await resp(scope, receive, send)
                    return
                if part:
                    chunks.append(part)
                if not msg.get("more_body", False):
                    break

            buffered_body = b"".join(chunks)
            body_sent = False

            async def _replay_receive() -> Message:
                nonlocal body_sent
                if not body_sent:
                    body_sent = True
                    return {"type": "http.request", "body": buffered_body or b"", "more_body": False}
                return await receive()

            downstream_receive = _replay_receive

        # 2. Rate limiting (exempt only /health and CORS preflight OPTIONS)
        if path != "/health" and method != "OPTIONS":
            settings = get_settings()
            client = scope.get("client")
            client_host = client[0] if client else None
            client_ip = _extract_ip_from_headers(headers, client_host, settings.trusted_proxy_hops)

            if path.startswith("/api/eval/") and settings.enable_eval_hooks:
                tenant_tag = "default"
                if buffered_body:
                    try:
                        parsed = json.loads(buffered_body.decode("utf-8"))
                        if isinstance(parsed, dict) and parsed.get("tms_api_key"):
                            tenant_tag = hashlib.sha256(
                                str(parsed["tms_api_key"]).encode("utf-8")
                            ).hexdigest()[:16]
                    except Exception:
                        pass
                if not self.eval_limiter.allow(f"eval:{client_ip}:{tenant_tag}"):
                    resp = JSONResponse(
                        status_code=429,
                        content={"detail": "Eval rate limit exceeded. Please retry shortly."},
                        headers={**sec_headers, "Retry-After": "60"},
                    )
                    await resp(scope, receive, send)
                    return
            else:
                if not self.ip_limiter.allow(client_ip):
                    resp = JSONResponse(
                        status_code=429,
                        content={"detail": "Rate limit exceeded. Please retry shortly."},
                        headers={**sec_headers, "Retry-After": "60"},
                    )
                    await resp(scope, receive, send)
                    return

            # Brute-force protection on Ops login (AUD-01)
            if method == "POST" and path == "/api/ops/auth/login":
                if not self.login_limiter.allow(f"login:{client_ip}"):
                    resp = JSONResponse(
                        status_code=429,
                        content={"detail": "Too many login attempts. Please wait 5 minutes and try again."},
                        headers={**sec_headers, "Retry-After": "300"},
                    )
                    await resp(scope, receive, send)
                    return

            # Strict hourly cap on sandbox NDR minting (AUD-01, AUD-20)
            if method == "POST" and path == "/api/chat/sandbox-ndr":
                if not self.sandbox_limiter.allow(f"sandbox:{client_ip}"):
                    resp = JSONResponse(
                        status_code=429,
                        content={"detail": "Sandbox NDR mint limit exceeded. Please try again later."},
                        headers={**sec_headers, "Retry-After": "3600"},
                    )
                    await resp(scope, receive, send)
                    return

            # Per-conversation message rate limit (AUD-20)
            conv_match = _CHAT_MSG_CID_RE.match(path)
            if method == "POST" and conv_match:
                cid = conv_match.group(1)
                if not self.conv_limiter.allow(f"conv:{cid}"):
                    resp = JSONResponse(
                        status_code=429,
                        content={"detail": "Too many messages for this conversation. Please slow down."},
                        headers={**sec_headers, "Retry-After": "60"},
                    )
                    await resp(scope, receive, send)
                    return

        async def _send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                mutable = MutableHeaders(scope=message)
                for key, val in sec_headers.items():
                    if key.lower() not in mutable:
                        mutable[key] = val
            await send(message)

        await self.app(scope, downstream_receive, _send_with_headers)
