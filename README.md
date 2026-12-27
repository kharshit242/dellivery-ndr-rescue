# Dellivery NDR Rescue

## Setup Instructions

### Prerequisites
- Python 3.12+
- Node.js 22+
- A sandbox `TMS_API_KEY` from `POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants`
- Gemini access via Vertex AI ADC (`gcloud auth application-default login`) or `GEMINI_API_KEY` (optional fallback: `NVIDIA_NIM_API_KEY`)

### Backend
```bash
cp .env.example .env
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

### Frontend
```bash
cd frontend
npm ci --legacy-peer-deps
npm run dev
```

Open `http://localhost:3000`.

---

## Environment Variable Reference (`.env.example`)

Copy [`.env.example`](.env.example) to `.env` and fill in values as needed:

| Variable | Default / Example | Purpose |
| :--- | :--- | :--- |
| `ENVIRONMENT` | `development` | `development` or `production` (production disables `/docs` and enforces strong secrets) |
| `DATABASE_URL` | `sqlite+aiosqlite:///./dev.db` | SQLite URL for local dev or PostgreSQL (`postgresql+asyncpg://...`) for production |
| `APP_SECRET_KEY` | `replace_with_random_32_byte_secret` | Signing & Fernet encryption secret (≥32 chars required in production) |
| `APP_SECRET_KEY_PREVIOUS` | *(empty)* | Comma-separated prior secrets for `MultiFernet` key rotation |
| `OPS_ADMIN_EMAIL` | `test@dellivery.com` | Default Ops admin login email |
| `OPS_ADMIN_PASSWORD` | *(required; no default)* | Ops admin password (min 12 chars in production; rotate after judging) |
| `OPS_ADMIN_PASSWORD_HASH` | *(empty)* | Optional `scrypt$` password hash (takes precedence over `OPS_ADMIN_PASSWORD`) |
| `OPS_ADMIN_NAME` | `NDR Desk Ops` | Display name for the admin account |
| `OPS_USERS_JSON` | *(empty)* | Optional JSON list of accounts (`email`, `password` or `password_hash`, `name`, `role`) |
| `OPS_TOKEN_TTL_HOURS` | `12` | Ops session lifetime in hours |
| `TMS_KEY_RETENTION_HOURS` | `48` | Post-resolution grace period before clearing stored TMS API keys |
| `LLM_PRIMARY_PROVIDER` | `gemini` | Primary LLM provider (`gemini` or `nvidia_nim`) |
| `GEMINI_USE_VERTEXAI` | `true` | Use Vertex AI ADC when `true`, or API key when `false` |
| `GOOGLE_CLOUD_PROJECT` | `your_gcp_project_id` | GCP project ID for Vertex AI |
| `GOOGLE_CLOUD_LOCATION` | `global` | Vertex AI location |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model ID |
| `GEMINI_API_KEY` | *(empty)* | Optional Gemini API key for local non-Vertex usage |
| `NVIDIA_NIM_API_KEY` | *(empty)* | API key for automatic NVIDIA NIM fallback LLM |
| `NVIDIA_NIM_BASE_URL` | `https://integrate.api.nvidia.com/v1` | NVIDIA NIM OpenAI-compatible base URL |
| `NVIDIA_NIM_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | Fallback model ID |
| `USD_TO_INR_RATE` | `92.5` | Exchange rate used for INR LLM cost accounting |
| `TMS_BASE_URL` | `https://d2fx6o52qv8n2b.cloudfront.net` | Dellivery Mock TMS base URL |
| `TMS_API_KEY` | `your_sandbox_tenant_api_key` | Sandbox tenant API key |
| `TMS_WEBHOOK_SECRET` | `replace_with_random_webhook_secret` | Shared secret verified via `X-Webhook-Secret` header |
| `TMS_RATE_LIMIT_PER_MIN` | `24` | Per-key outbound TMS request budget |
| `TMS_POLL_INTERVAL_SECONDS` | `60` | Background NDR poller interval |
| `CORS_ALLOWED_ORIGINS` | `https://dellivery-ndr-rescue-xi.vercel.app,http://localhost:3000,http://127.0.0.1:3000` | Allowed CORS origins |
| `TRUSTED_PROXY_HOPS` | `1` | Rightmost `X-Forwarded-For` hops trusted for client IP rate limiting |
| `RATE_LIMIT_REQUESTS_PER_MIN` | `120` | General per-IP rate limit |
| `EVAL_RATE_LIMIT_PER_MIN` | `600` | Rate limit for `/api/eval/*` when enabled |
| `PER_CONVERSATION_RATE_LIMIT_PER_MIN` | `30` | Per-conversation customer message rate limit |
| `SANDBOX_NDR_RATE_LIMIT_PER_HOUR` | `20` | Hourly per-IP cap for minting synthetic NDRs |
| `MAX_REQUEST_BODY_BYTES` | `65536` | Maximum JSON request body size in bytes |
| `ENABLE_EVAL_HOOKS` | `false` | Enables `/api/eval/*` routes |
| `ENABLE_SANDBOX_SIMULATOR` | `false` | Allows unauthenticated sandbox NDR creation in `/simulator` |
| `ENABLE_BACKGROUND_POLLER` | `true` | Runs the background NDR sync, reminder, and outbox retry loop |
| `AUTO_START_OUTREACH` | `false` | Globally auto-starts AI outreach on newly ingested NDRs |
| `OUTREACH_QUIET_START_HOUR_IST` | `21` | Quiet-hours start hour (IST) blocking auto-outreach |
| `OUTREACH_QUIET_END_HOUR_IST` | `9` | Quiet-hours end hour (IST) ending auto-outreach block |
| `REMINDER_DELAY_MINUTES` | `15` | Delay before sending the single no-reply reminder |

---

## Test Logins

- **Ops Console:** Configure credentials via `OPS_ADMIN_EMAIL` / `OPS_ADMIN_PASSWORD` (or `OPS_ADMIN_PASSWORD_HASH`) in the deployment environment — there is no hardcoded password default in code. For reviewers/judges who do not need policy editing, provision a least-privilege `ops_agent` account via `OPS_USERS_JSON` and rotate credentials after judging.

- **Customer Simulator (`/simulator`):** No login required

---

## Feature Status

| Feature | Status | Notes |
| :--- | :--- | :--- |
| Multilingual NDR AI agent (`en`, `hinglish`, `hi`, `ta`) | Implemented | Two-step propose-then-confirm flow with Gemini primary + NVIDIA NIM fallback |
| Re-attempt date & slot validation | Implemented | Enforces today to +3 days IST, blocks Sundays and passed same-day slots |
| Address update & pincode serviceability check | Implemented | Verifies 6-digit pincode against TMS before confirming |
| Prepaid switch & RTO confirmation | Implemented | Requires explicit customer confirmation before writing to TMS |
| Resilient TMS client & idempotent outbox | Implemented | 24 RPM per-key bucket, retries/backoff, cross-action versioned keys, stale-write superseding, `rejected` 4xx handling |
| Background NDR poller & webhook ingestion | Implemented | Savepoint-isolated pagination with persisted cursor, Postgres advisory lock, header-only `X-Webhook-Secret` |
| Automatic no-reply reminder & escalation | Implemented | Max 1 reminder per conversation, then escalates to Ops |
| Opt-out (`STOP`) & abuse handling | Implemented | Local-first lock, EN/Hinglish/HI/TA/emoji detection, `closed_abuse` guard, admin-only audited opt-out reversal |
| PII masking & no-promise policy guard | Implemented | Redacts ASCII/Devanagari/Tamil phones, emails, names, EN/HI/TA addresses; blocks refund/discount promises |
| Ops Console (`/`, `/analytics`, `/brands`, `/simulator`) | Implemented | Auth + RBAC (`ops_admin` / `ops_agent`), `HttpOnly` cookie + CSRF guard, DB-backed token revocation, human takeover/hand-back, 60s `POST` phone reveal, audit timeline, outbox view, offset pagination, mobile layout |
| Brand policies | Implemented | Canonical tones, strict action/language validation, per-brand auto-outreach toggle with IST quiet hours (global catalog) |
| Unit economics & analytics | Implemented | Token/INR cost tracking, Postgres `percentile_cont(0.5)` median, escalation-inclusive rescue rate, dynamic `eval_report.json` display; courier `delivered` status not tracked by mock TMS |
| Automated testing & CI | Implemented | Backend pytest, frontend Vitest/RTL, Playwright smoke test, `ruff`, `mypy`, `bandit`, `pip-audit`, `npm audit`, Postgres 16 Alembic migration check, Docker build |
| Outbound voice call | Simulated | Plays browser Web Speech TTS script preview only (no PSTN call placed; labeled as simulated) |
| Multi-instance rate limiting & external SSO | Not implemented | Uses single-process in-memory rate limiters behind `RateLimiterProtocol` and local `scrypt$` auth |

---

## AI Usage Log

- **Gemini:** Architecture, backend and frontend implementation, modular refactoring, security hardening, and test generation.
- **Claude Code:** Read-only 46-item application and browser audit plus follow-up re-audit.
- **Antigravity:** Follow-up audit verification, remaining gap fixes (`scrypt$` hashing, `HttpOnly` cookie + CSRF guard, DB-backed `revoked_tokens`, Postgres advisory poller lock, modular splits, dedicated App Router routes, CI smoke fix), Cloud SQL migration (`0003_revoked_tokens`), Cloud Run deployment and credential rotation, and live smoke verification.
