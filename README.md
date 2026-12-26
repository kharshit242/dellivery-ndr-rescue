# Dellivery NDR Rescue

Multilingual WhatsApp-style AI agent and Ops Console that recovers failed Indian D2C Cash-on-Delivery (COD) shipments in **English, Hinglish, Hindi (Devanagari), and Tamil** before they turn into ₹150–₹200 RTO freight losses.

- **Live App (Unified UI + API Proxy):** https://dellivery-ndr-rescue-xi.vercel.app
- **Architecture & Data Model:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Discovery Note (M1):** [docs/discovery.md](docs/discovery.md)
- **Offline 300-Conversation Eval Report:** [eval/eval_report.json](eval/eval_report.json)

---

## Test Logins & Access (Incognito-Ready)

All Ops Console endpoints (`/api/ops/*`), customer transcripts, PII phone reveals, brand policies, and manual TMS overrides require Ops authentication, with strict per-tenant isolation and Fernet encryption at rest for stored TMS credentials:

- **Ops Console Email:** `fatima@dellivery.in`
- **Ops Console Password:** `DelliveryOps@2026`
- **One-Click Demo Fill:** Click **Fill Pilot Demo Credentials** on the Ops Login Gate in any incognito browser window.
- **Customer Simulator (`/?tab=chat`):** Open without Ops login to mint an isolated synthetic sandbox NDR and chat via a signed per-conversation `X-Chat-Token`.
- **Automated Evaluation Hooks (`/api/eval/*`):** Open when `ENABLE_EVAL_HOOKS=true` so the automated grading harness can test arbitrary fresh sandbox tenant keys synchronously.

---

## 300-Conversation Offline Benchmark & Unit Economics

Evaluated via `eval/run_eval.py` against all 300 multilingual pilot conversations (`Vertex AI gemini-3.5-flash-lite`, zero-leak multilingual PII spy checking stored phones, names, addresses, and typed ASCII/Devanagari/Tamil mobile numbers):

| Metric | Result | Target |
| :--- | :--- | :--- |
| **Overall Accuracy** | **100.0% (300 / 300)** | ≥ 90% |
| **By Language** | EN 100% (94/94) · HI 100% (69/69) · Hinglish 100% (88/88) · TA 100% (49/49) | 4 languages |
| **PII Leaks to LLM** | **0** | 0 |
| **No-Promise Policy Violations** | **0** | 0 |
| **Combined Cost / Booked Rescue** | **₹0.302** (`₹0.106` LLM + `₹0.197` est. WhatsApp utility) | < ₹10 |

---

## Feature Completion Matrix

| Milestone | Scope | Status |
| :--- | :--- | :--- |
| **M1** | Discovery note (`docs/discovery.md`) | Complete |
| **M2** | Resilient TMS client: per-key 24 RPM rate limiter, backoff/jitter, non-JSON guard, cross-action versioned `Idempotency-Key` outbox, stale-write superseding, per-item savepoint poller | Complete |
| **M3** | Multilingual AI agent (`en`, `hinglish`, `hi`, `ta`): 2-step propose-then-confirm, Sunday + same-day IST slot cutoffs, live pincode serviceability, graceful LLM outage fallback | Complete |
| **M4** | Per-shipment audit timeline, outbox inspection, server-derived actor identity, audited opt-out undo, multi-attempt NDR reopening | Complete |
| **M5** | Authenticated Ops Desk: KPI ribbon, SQL-paged queue with offset "Load More", human takeover & hand-back, sticky 60s `POST` phone reveal, draft resets on AWB switch, URL routing (`/analytics`, `/brands`, `/simulator`), mobile-responsive layout | Complete |
| **M6** | Hard `STOP` / opt-out (local-first lock + emoji/Indic recall + delivery-instruction precision), multilingual PII masking (ASCII/Devanagari/Tamil), strict no-promise guard | Complete |
| **G1** | Live token & INR unit-economics dashboard + dynamic `eval_report.json` loader | Complete |
| **G2** | Per-brand rescue policies (tone, strict enum actions/languages, support contact) | Complete |
| **Bonus 1** | Simulated outbound multilingual voice script preview (Browser Web Speech TTS, explicitly labeled as simulated, blocked on `STOP`) | Complete |
| **Bonus 2** | Automatic no-reply reminder (max 1/1 atomic lock) + ops escalation + automatic failed-outbox retry sweep | Complete |
| **Bonus 3** | Header-authenticated TMS webhook ingestion (`X-Webhook-Secret`, strict `422` validation) | Complete |

---

## Local Setup & Tests

### Prerequisites
- Python 3.12+, Node.js 22+
- A sandbox `TMS_API_KEY` from `POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants`
- Vertex AI ADC (`gcloud auth application-default login`) or `GEMINI_API_KEY` (and optional `NVIDIA_NIM_API_KEY` fallback)
- Optional: unzip the pilot pack into `data/` before running `eval/run_eval.py`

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

Run quality & test suite (30 tests, 80% branch coverage, 0 ruff/mypy errors):
```bash
ruff check backend/app backend/tests eval/run_eval.py
PYTHONPATH=backend mypy backend/app --ignore-missing-imports
pytest backend/tests --cov=app --cov-branch --cov-report=term-missing
```

### 2. Frontend (Next.js + Vitest)
```bash
cd frontend
npm ci --legacy-peer-deps
npm test
npx tsc --noEmit && npm run lint && npm run build
npm run dev
```

### 3. Automated Eval Contract
- `POST /api/eval/conversations` `{"awb": "...", "tms_api_key": "..."}` → `{"conversation_id": "...", "messages": [{"text": "..."}]}`
- `POST /api/eval/conversations/{conversation_id}/messages` `{"text": "..."}` → `{"messages": [{"text": "..."}]}` (synchronous TMS write-back before HTTP 200)

---

## AI Usage Log
- **Tools used:** Gemini (architecture, backend/frontend implementation, security hardening, and test generation) + Claude Code (read-only 46-item application & browser audit on commit `457f3f0`).
- **Engineering verification:** All 46 audit findings were systematically triaged and remediated with regression tests (30 backend pytest tests at 80% branch coverage, 3 Vitest frontend tests, 0 ruff/mypy/tsc/eslint errors, Alembic initial migration, GitHub Actions CI, and live Cloud Run + Vercel production verification).
