# Dellivery NDR Rescue

Multilingual WhatsApp-style AI agent and Ops Console that recovers failed Indian D2C Cash-on-Delivery (COD) shipments in **English, Hinglish, Hindi (Devanagari), and Tamil** before they turn into ₹150–₹200 RTO freight losses.

- **Live App (Unified UI + API Proxy):** https://dellivery-ndr-rescue-xi.vercel.app
- **Architecture & Data Model:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Discovery Note (M1):** [docs/discovery.md](docs/discovery.md)
- **Offline 300-Conversation Eval Report:** [eval/eval_report.json](eval/eval_report.json)

---

## Test Logins & Access (Incognito-Ready)

All Ops Console endpoints (`/api/ops/*`), customer transcripts, PII phone reveals, brand policies, and manual TMS overrides require Ops authentication, with role-based access control (`ops_admin` / `ops_agent` via `OPS_USERS_JSON`), server-side `POST /api/ops/auth/logout` token revocation, fail-closed tenant isolation, and `MultiFernet` encryption at rest for stored TMS credentials:

- **Hackathon Evaluation Ops Email:** `test@dellivery.com`
- **Hackathon Evaluation Ops Password:** `Oc6dsF89z7MxI_56yr4bfc47` *(synthetic sandbox demo only, stored hashed via `OPS_ADMIN_PASSWORD_HASH` (`scrypt$`) on Cloud Run; rotate before connecting any real customer data. Local dev default `DelliveryOps@2026` is rejected when `ENVIRONMENT=production`.)*
- **Customer Simulator (`/?tab=chat`):** Open without Ops login when `ENABLE_SANDBOX_SIMULATOR=true` (defaults to `false` in code) to mint an isolated synthetic sandbox NDR and chat via a signed per-conversation `X-Chat-Token`.
- **Automated Evaluation Hooks (`/api/eval/*`):** Enabled explicitly via `ENABLE_EVAL_HOOKS=true` (defaults to `false` in code) so the automated grading harness can test arbitrary fresh sandbox tenant keys synchronously.

---

## Offline Benchmark & Unit Economics

Evaluated via `eval/run_eval.py` against 306 multilingual conversations (300 pilot samples + 6 typed-PII samples in `data/pii_multilingual_eval_samples.jsonl`) using `gemini-3.5-flash-lite` with an independent zero-leak multilingual PII spy:

| Metric | Result | Target |
| :--- | :--- | :--- |
| **Overall Accuracy** | **100.0% (306 / 306)** | ≥ 90% |
| **By Language** | EN 100.0% (95/95) · HI 100.0% (71/71) · HINGLISH 100.0% (89/89) · TA 100.0% (51/51) | 4 languages |
| **PII Leaks to LLM** | **0** | 0 |
| **No-Promise Policy Violations** | **0** | 0 |
| **Combined Cost / Booked Rescue** | **₹0.2992** (`₹0.1049` LLM + `₹0.1943` est. WhatsApp utility) | < ₹10 |

---

## Feature Status

| Milestone | Scope | Status |
| :--- | :--- | :--- |
| **M1** | Discovery note (`docs/discovery.md`) | Complete |
| **M2** | Resilient TMS client: per-key 24 RPM rate limiter, backoff/jitter, non-JSON guard, cross-action versioned `Idempotency-Key` outbox, stale-write superseding, `rejected` 4xx handling, savepoint poller with DB-persisted cursor (`poller_state`) | Complete |
| **M3** | Multilingual AI agent (`en`, `hinglish`, `hi`, `ta`): 2-step propose-then-confirm, Sunday + same-day IST slot cutoffs, live pincode serviceability, bounded LLM timeouts (10s/15s), graceful LLM outage fallback | Complete |
| **M4** | Per-shipment audit timeline, centralized state machine, outbox inspection, server-derived actor identity, audited opt-out undo (`ops_admin`), multi-attempt NDR reopening | Complete |
| **M5** | Authenticated Ops Desk: modular 3-pane workspace with CLS loading skeletons, per-source error/stale banners, SQL-paged queue with offset "Load More", human takeover & hand-back, sticky 60s `POST` phone reveal, opt-out action locks, client-side IST slot cutoffs, Back/Forward history sync, URL routing (`/analytics`, `/brands`, `/simulator`), mobile-responsive layout | Complete |
| **M6** | Hard `STOP` / opt-out (local-first lock + emoji/Indic recall + delivery-instruction precision + `closed_abuse` support), multilingual PII masking (ASCII/Devanagari/Tamil phones & EN/HI/TA addresses), strict clause-level no-promise guard | Complete |
| **G1** | Live token & INR unit-economics dashboard (Postgres `percentile_cont(0.5)` median) + dynamic `eval_report.json` loader | Complete |
| **G2** | Per-brand rescue policies (canonical tones, strict enum actions/languages, support contact, per-brand `auto_outreach_enabled` toggle honoring IST quiet hours) | Complete |
| **Bonus 1** | Simulated outbound multilingual voice script preview (Browser Web Speech TTS, explicitly labeled as simulated, blocked on `STOP`) | Complete |
| **Bonus 2** | Automatic no-reply reminder (max 1/1 atomic lock) + ops escalation + automatic failed-outbox retry sweep + 48h grace-TTL credential purge | Complete |
| **Bonus 3** | Header-authenticated TMS webhook ingestion (`X-Webhook-Secret`, strict `422` validation, optional per-brand auto-outreach) | Complete |

---

## Local Setup & Tests

### Prerequisites
- Python 3.12+, Node.js 22+
- A sandbox `TMS_API_KEY` from `POST [https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants](https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants)`
- Vertex AI ADC (`gcloud auth application-default login`) or `GEMINI_API_KEY` (and optional `NVIDIA_NIM_API_KEY` fallback)

### 1. Backend (FastAPI + Alembic + Pytest)
```bash
cp .env.example .env
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

Run quality, security, and test gates (**49 backend tests, ~83% branch coverage**, 0 ruff/mypy/bandit/pip-audit issues):
```bash
ruff check backend/app backend/tests backend/alembic eval/run_eval.py
PYTHONPATH=backend mypy backend/app backend/alembic eval/run_eval.py --ignore-missing-imports
bandit -r backend/app -ll -q
pip-audit -r backend/requirements.lock
pytest backend/tests --cov=app --cov-branch --cov-fail-under=80 --cov-report=term-missing
```

### 2. Frontend (Next.js 16 + Vitest + React Testing Library)
```bash
cd frontend
npm ci --legacy-peer-deps
npm audit --audit-level=high
npx tsc --noEmit && npm run lint && npm test && npm run build
npm run dev
```

Optional headless browser smoke test (verifies login gate + inline validation, direct `/simulator`, `/analytics`, `/brands` App Router pages, nonce `style-src` CSP headers, and 360×800 / 390×844 mobile viewports):
```bash
BASE_URL=http://127.0.0.1:3000 node frontend/e2e/smoke.mjs
```

### 3. Production Deployment & Migration Notes
- Docker builds enforce `--require-hashes` against the full transitive Python 3.12 lockfile (`backend/requirements.lock`) and bundle `alembic/` migrations.
- In `ENVIRONMENT=production`, startup enforces strong `APP_SECRET_KEY` (≥32 chars) and non-default `OPS_ADMIN_PASSWORD` (≥12 chars), and skips `Base.metadata.create_all`. Run `alembic upgrade head` in a pre-deploy step (if upgrading an older pilot DB originally created via `create_all`, run `alembic stamp 0001_initial && alembic upgrade head` once).
- For demo/grading deployments, explicitly set `ENABLE_EVAL_HOOKS=true` and `ENABLE_SANDBOX_SIMULATOR=true`.

### 4. Automated Eval Contract
- `POST /api/eval/conversations` `{"awb": "...", "tms_api_key": "..."}` → `{"conversation_id": "...", "messages": [{"text": "..."}]}`
- `POST /api/eval/conversations/{conversation_id}/messages` `{"text": "..."}` → `{"messages": [{"text": "..."}]}` (synchronous TMS write-back before HTTP 200)

---

## AI Usage Log
- **Tools used:** Gemini (architecture, backend/frontend implementation, modular refactoring, security hardening, and test generation) + Claude Code (read-only 46-item application & browser audit plus follow-up re-audit).
- **Engineering verification:** Remediated and verified across 49 backend pytest tests (~83% branch coverage), 13 frontend Vitest + React Testing Library tests, Playwright headless browser smoke check (`frontend/e2e/smoke.mjs`), `ruff`, `mypy` (`check_untyped_defs = true`), `bandit`, `pip-audit -r backend/requirements.lock`, `npm audit`, `tsc`, `eslint`, Next.js 16 nonce-CSP production build, Alembic `0001_initial` → `0002_phase3_schema` → `0003_revoked_tokens` round-trip verification (SQLite + PostgreSQL 16 in CI), and SHA-pinned GitHub Actions CI. The pilot runs with `HttpOnly` cookie sessions (`X-Requested-With` CSRF guard), `scrypt$` password-hash support, DB-backed token revocation, and a PostgreSQL advisory poller lock (`RateLimiterProtocol` ready for Redis if scaled beyond `--min-instances 1`).
