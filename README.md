# Dellivery NDR Rescue

Multilingual WhatsApp-style AI agent, fault-tolerant TMS integration, and real-time Ops Console that recovers failed Cash-on-Delivery (COD) Non-Delivery Reports (NDRs) for Dellivery's 2,000 D2C brands before they convert into ₹150–₹200 Return-to-Origin (RTO) losses.

* **Live Application & Eval Endpoint:** [https://dellivery-ndr-rescue-xi.vercel.app](https://dellivery-ndr-rescue-xi.vercel.app)
* **Discovery & Scoping Note:** [`docs/discovery.md`](docs/discovery.md)
* **System Architecture & Trade-offs:** [`ARCHITECTURE.md`](ARCHITECTURE.md)
* **Access / Test Login:** No login wall—open the live link directly in an incognito browser to use the **Ops Desk**, **Customer Simulator**, **Brand Policies**, and **Analytics** views.

---

## Feature Completion Matrix

| Requirement | Status | Implementation Highlights |
| :--- | :---: | :--- |
| **M1 — Discovery Note** | Done | [`docs/discovery.md`](docs/discovery.md) covering Gurugram NDR desk workflow, pilot KPIs, scope/non-scope, and risks. |
| **M2 — Resilient TMS Client** | Done | Per-`tms_api_key` token-bucket rate limiter (24 req/min), exponential backoff + jitter on `5xx`/timeouts/`429`, 50/page pagination, and crash-safe DB outbox reusing deterministic SHA-256 `Idempotency-Key`s. |
| **M3 — Multilingual Agent** | Done | Reason-specific openings across all 5 `reason_code`s, native English / Hinglish / Hindi Devanagari / Tamil script replies, 2-step confirmation before writes, max-1 reminder cap, and polite closure on refusal/abuse. |
| **M4 — Write-Back & Timeline** | Done | Synchronous TMS write-backs (`reattempt`, `address_update`, `prepaid`, `rto`, `opt_out`), persistent outbox audit proof, and chronological IST per-shipment event timeline. |
| **M5 — Ops Console** | Done | Single-viewport dark Ops Desk: live KPI ribbon, searchable/filterable NDR queue, split-pane chat, Human Takeover / Hand Back to AI, manual TMS override (with Sunday block + RTO confirmation), and masked phone reveal (audit-logged). |
| **M6 — Safety & Privacy** | Done | Deterministic PII masking (`[REDACTED_PHONE]`, `[UNIT_X]` roundtrip) before LLM calls and log writes, regex + prompt no-promise guard (no discounts/refunds), and hard `STOP` opt-out blocking future outbound messages. |
| **G1 — 300-Conv Eval & ₹/Rescue** | Done | [`eval/run_eval.py`](eval/run_eval.py) replays all 300 pilot conversations with a zero-PII spy and live INR token/WhatsApp cost tracking ([`eval/eval_report.json`](eval/eval_report.json)). |
| **G2 — Per-Brand Configs** | Done | Database-backed per-brand tone, allowed actions, supported languages, and support contact—editable live in **Brand Policies**. |
| **Bonus 1 — Outbound Voice Call** | Done | Multilingual (`en-IN`, `hi-IN`, `ta-IN`) AI outbound voice escalation fallback with live Web Speech playback and `voice_call_initiated` timeline logging. |
| **Bonus 2 — Pincode Serviceability** | Done | Live `GET /v1/pincodes/{pincode}` validation before confirming address updates; rejects invalid/unserviceable pincodes while preserving partial address state across turns. |
| **Bonus 3 — Native Hindi & Tamil** | Done | Script-aware detection and native Devanagari (`hi`) & Tamil (`ta`) generation verified at 98.6%–100% accuracy in the 300-conversation benchmark. |

---

## 300-Conversation Eval Benchmark & Unit Economics (G1)

Evaluated via `backend/.venv/bin/python -u eval/run_eval.py --concurrency 12` against `data/sample_conversations.jsonl` using **Vertex AI `gemini-3.5-flash-lite`** with `PIISpyLLMClient`:

| Metric | Result | Pilot Target |
| :--- | :---: | :---: |
| **Overall Outcome Accuracy** | **99.67% (299 / 300)** | ≥95% |
| **Rescued Shipments** | **182** | — |
| **PII Leaks in LLM Prompts** | **0** | 0 |
| **Discount / Refund Promise Violations** | **0** | 0 |
| **LLM Cost (300 conversations, 436,581 tokens)** | **₹19.36** | — |
| **Est. WhatsApp Utility Cost (300 × ₹0.12)** | **₹36.00** | — |
| **LLM-Only Cost / Rescued Shipment** | **₹0.1063** | — |
| **Combined Cost / Rescued Shipment** | **₹0.3042** | **< ₹10.00** |
| **Total Runtime (12× concurrency)** | **34.18s** | — |

**Breakdown by Language:** English `100.0%` (94/94) · Hinglish `100.0%` (88/88) · Tamil `100.0%` (49/49) · Hindi `98.6%` (68/69)  
**Breakdown by Action:** `address_update` 55/55 (100%) · `prepaid` 31/31 (100%) · `rto` 26/26 (100%) · `no_reply` 21/21 (100%) · `close_politely` 20/20 (100%) · `redirect` 18/18 (100%) · `no_promise` 17/17 (100%) · `opt_out` 15/15 (100%) · `reattempt` 96/97 (99.0%)

---

## Automated Eval Hooks Contract

Enabled via `ENABLE_EVAL_HOOKS=true` and proxied transparently through the Vercel live URL to Cloud Run (`asia-south1`):

```bash
# 1. Start conversation for an AWB using any sandbox tenant key
POST https://dellivery-ndr-rescue-xi.vercel.app/api/eval/conversations
{"awb": "DLV...", "tms_api_key": "tms_..."}
# -> {"conversation_id": "...", "messages": [{"text": "..."}]}

# 2. Deliver one customer message (all TMS writes complete synchronously before HTTP 200)
POST https://dellivery-ndr-rescue-xi.vercel.app/api/eval/conversations/{conversation_id}/messages
{"text": "Haan sahi hai"}
# -> {"messages": [{"text": "..."}]}
```

---

## Local Setup & Tests

### Prerequisites
* Python 3.12+ and Node.js 20+
* Google Cloud ADC (`gcloud auth application-default login`) or a Gemini / NVIDIA NIM API key
* A sandbox `TMS_API_KEY` from `POST [https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants](https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants)`

### 1. Backend (FastAPI)
```bash
cp .env.example .env
# Fill in TMS_API_KEY and LLM credentials in .env

cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt aiosqlite
uvicorn app.main:app --reload --port 8000
```

### 2. Frontend (Next.js)
```bash
cd frontend
npm install
npm run dev
# Opens http://localhost:3000 (proxies /api/* to http://127.0.0.1:8000)
```

### 3. Unit, Chaos & Eval Tests
```bash
# 8 unit & chaos tests (idempotency on dropped responses, pagination, Sunday block, PII masking, STOP, no-promise)
backend/.venv/bin/pytest backend/tests -v

# Full 300-conversation benchmark
backend/.venv/bin/python -u eval/run_eval.py --concurrency 12
```

---

## AI Usage Log

* **Tools Used:** Gemini (architecture design, iterative debugging, prompt/validator review, frontend Tailwind/React refactoring, and documentation drafting).
* **How AI Was Used vs. Manual Engineering:**
  * Used AI to accelerate FastAPI/SQLAlchemy boilerplate, Next.js Ops Console components, and initial `pytest` + 300-conversation harness scaffolding.
  * Manually inspected the live TMS sandbox API responses, caught contract differences (`data`/`next_page` pagination, `valid`/`serviceable` pincode response, `db-f1-micro` connection limits), debugged Vertex AI ADC initialization vs. fallback routing, refined deterministic date/slot fallbacks (`extract_reattempt_parts`) and Sunday IST guards after analyzing real eval failures, and audited UI state transitions (UTC→IST conversion, `PENDING` vs `ACTIVE` queue badges, escalated state handling, and optimistic chat rendering).
  * Verified changes via live TMS sandbox smoke tests, `pytest` chaos tests, `tsc`/`eslint`/`next build`, and fresh-tenant live production tests against the deployed Vercel + Cloud Run stack.
