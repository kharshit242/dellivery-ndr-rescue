# Architecture — Dellivery NDR Rescue

## 1. High-Level System Architecture

A single public URL on **Vercel** serves both the Next.js Ops Console / WhatsApp Simulator UI and proxies `/api/*` and `/health` to a **Google Cloud Run (`asia-south1`)** FastAPI container backed by **Cloud SQL Postgres 16** (private Unix socket) and **Vertex AI Gemini 3.5 Flash-Lite** (with automatic NVIDIA NIM fallback).

```mermaid
flowchart LR
    subgraph Client["Browser / Evaluator"]
        UI["Next.js Ops Desk & Simulator"]
        EVAL["Automated Eval Harness<br/>POST /api/eval/*"]
    end

    subgraph Edge["Vercel (bom1)"]
        NX["Next.js App Router<br/>+ /api/* Proxy Rewrites"]
    end

    subgraph GCP["Google Cloud Platform (asia-south1)"]
        API["FastAPI Backend (Cloud Run)<br/>min-instances=1 · no-cpu-throttling"]
        POLL["Background Poller (60s)<br/>+ 1-Reminder Scheduler"]
        ORCH["Hybrid NDR Orchestrator<br/>(Deterministic Guards + State Machine)"]
        TMS_C["Resilient TMS Client<br/>(Per-Key Bucket + Backoff + Outbox)"]
        SQL[("Cloud SQL Postgres 16<br/>db-f1-micro · Unix Socket")]
        VAI["Vertex AI<br/>gemini-3.5-flash-lite"]
    end

    NIM["NVIDIA NIM Fallback<br/>nvidia/nemotron-3.5-super-vl-120b-a12b"]
    TMS["Dellivery TMS Sandbox<br/>(30 RPM, 50/page, Chaos 500s)"]

    UI --> NX
    EVAL --> NX
    NX --> API
    API --> ORCH
    POLL --> TMS_C
    POLL --> ORCH
    ORCH -->|"PII-Redacted Prompt"| VAI
    VAI -.->|"On Error"| NIM
    ORCH --> TMS_C
    TMS_C <-->|"Bearer Key + Idempotency-Key"| TMS
    API <--> SQL
    TMS_C <--> SQL
```

---

## 2. Data Model (Cloud SQL Postgres 16)

All 7 tables use SQLAlchemy 2.0 async models with native PostgreSQL `JSONB` in production (falling back to `JSON` for in-memory SQLite `pytest` runs).

```mermaid
erDiagram
    BRAND_CONFIGS {
        uuid id PK
        text brand_name UK
        text tone
        jsonb allowed_actions
        jsonb supported_languages
        text support_contact
        timestamptz created_at
    }

    SHIPMENTS {
        uuid id PK
        text tenant_key_hash
        text ndr_id
        text awb
        text brand
        text reason_code
        text courier_remark
        int attempt_no
        timestamptz attempted_at
        text payment_mode
        int cod_amount
        text customer_name
        text customer_phone
        text preferred_language
        text address_line1
        text address_city
        text address_pincode
        jsonb items_json
        text resolution_status
        text final_action
        timestamptz created_at
        timestamptz updated_at
    }

    CONVERSATIONS {
        uuid id PK
        uuid shipment_id FK
        text awb
        text tenant_key_hash
        text tms_api_key
        text status
        text mode
        text detected_language
        jsonb pending_action_json
        timestamptz reminder_sent_at
        boolean opted_out
        timestamptz resolved_at
        timestamptz created_at
        timestamptz updated_at
    }

    MESSAGES {
        uuid id PK
        uuid conversation_id FK
        text sender
        text text
        text redacted_text
        text language
        jsonb metadata_json
        timestamptz created_at
    }

    TIMELINE_EVENTS {
        uuid id PK
        uuid shipment_id FK
        text awb
        text event_type
        text actor
        text summary
        jsonb details_json
        timestamptz created_at
    }

    TMS_OUTBOX {
        uuid id PK
        text idempotency_key UK
        text tenant_key_hash
        text awb
        text action_type
        text endpoint
        jsonb request_payload
        text status
        int attempts
        int last_http_status
        jsonb response_payload
        text last_error
        timestamptz created_at
        timestamptz updated_at
    }

    LLM_USAGE_LOGS {
        uuid id PK
        uuid conversation_id FK
        text provider
        text model
        int input_tokens
        int output_tokens
        float cost_usd
        float cost_inr
        int latency_ms
        timestamptz created_at
    }

    SHIPMENTS ||--o{ CONVERSATIONS : has
    CONVERSATIONS ||--o{ MESSAGES : contains
    SHIPMENTS ||--o{ TIMELINE_EVENTS : records
    SHIPMENTS ||--o{ TMS_OUTBOX : writes
    CONVERSATIONS ||--o{ LLM_USAGE_LOGS : tracks
```

---

## 3. Fault Tolerance & Crash-Safe Idempotency (M2 + M4)

The Dellivery TMS enforces a **30 req/min per-key limit**, injects **random 500s**, and **occasionally drops HTTP responses after a write already succeeded** on the server.

1. **Per-Key Token Bucket (`24 req/min`):** Rate limiting is keyed by `sha256(tms_api_key)`, rather than globally. That keeps our background poller (using our own tenant key) from starving automated evaluator requests using separate tenant keys.
2. **Deterministic Transactional Outbox (`tms_outbox`):** Before firing any write (`reattempt`, `address_update`, `prepaid`, `rto`, `opt_out`), the client computes:
   ```text
   Idempotency-Key = "dlv-" + sha256(f"{tenant_hash}:{awb}:{action_type}:{canonical_json_payload}")[:36]
   ```
   and persists the row to Postgres **before** the HTTP call.
3. **Dropped-Response Recovery:** On `5xx`, timeout, or remote disconnect, the client retries up to 5 times with exponential backoff + jitter using the **same persisted `Idempotency-Key`**. If a prior attempt succeeded on TMS before the connection dropped, TMS can deduplicate safely without double-booking.
4. **Synchronous Eval Guarantees:** `POST /api/eval/conversations/{id}/messages` awaits pincode validations and idempotent TMS write-backs before returning HTTP 200 instead of deferring writes to an async worker.

---

## 4. Hybrid Orchestrator & Deterministic Guardrails (M3 + M6)

We avoid giving the LLM raw tool-calling authority over TMS mutations. Instead, the LLM acts as a **structured intent & slot extractor (`AgentDecision` Pydantic schema)** inside a deterministic state machine:

| Guardrail | Enforcement Layer | Behavior |
| :--- | :--- | :--- |
| **Hard `STOP` Opt-Out** | Pre-LLM deterministic check (`safety.py`) | Matches English/Hinglish/Hindi/Tamil opt-out phrases before calling the LLM; writes `/opt-out` to TMS, marks `opted_out=True`, and returns `[]` on subsequent messages. |
| **PII Redaction Boundary** | Pre-LLM + Log sanitizer (`safety.py`) | Replaces phone numbers (`[REDACTED_PHONE]`), customer name (`[CUSTOMER_NAME]`), stored street addresses, and new flat/house numbers (`[UNIT_1]`, restored strictly inside the TMS payload after LLM extraction), and redacts `courier_remark` before passing context to the LLM. Verified at **0 leaks** across the 300-conversation eval. |
| **No-Promise Policy Guard** | Post-LLM deterministic check (`safety.py`) | Inspects candidate agent replies across English, Hinglish, Hindi Devanagari, and Tamil script for prohibited refund/discount/waiver promises and rewrites safely with zero TMS writes. |
| **IST Date & Sunday Guard** | Deterministic validator (`validators.py`) | Enforces `today <= date <= today + 3 days` in `Asia/Kolkata` and blocks Sundays (weekday `6`), shifting or prompting for Mon–Sat. |
| **Live Pincode Verification** | Deterministic TMS check (`validators.py`) | Calls `GET /v1/pincodes/{pin}` before confirming any address update; retains extracted `line1`/`landmark` across turns when a customer fixes a bad pincode. |
| **2-Step Confirmation** | Conversation state (`pending_action_json`) | Mutating intents stage `pending_action_json` and ask for explicit customer confirmation before writing to TMS. |

---

## 5. Key Scoping & Engineering Trade-Offs

* **Cloud SQL (`db-f1-micro` in `asia-south1`) vs. Serverless Free Postgres:** Chosen over free serverless Postgres tiers because the 60-second background TMS poller runs 24/7 and would likely exhaust free monthly compute quotas before the Jan 31 evaluation window. SQLAlchemy's connection pool is capped at `pool_size=5, max_overflow=2` (up to 21 connections when deployed with Cloud Run `--max-instances=3`) to stay below `db-f1-micro`'s 25-connection ceiling.
* **Startup `create_all` vs. Migration Tooling:** For the 5-day pilot, tables are initialized idempotently via `Base.metadata.create_all` during FastAPI lifespan startup (`app/db/session.py`), avoiding premature Alembic boilerplate; versioned migrations would be added post-pilot once schema changes stabilize.
* **Vertex AI ADC vs. Static API Keys:** Cloud Run authenticates to `gemini-3.5-flash-lite` via IAM (`roles/aiplatform.user`) without long-lived Gemini API keys in env vars, falling back to NVIDIA NIM (`nemotron-3.5-super-vl-120b-a12b`) on repeated provider errors.
* **Web-Based WhatsApp Simulator + Web Speech Voice Fallback vs. Meta/Twilio Telephony:** Enables incognito testing for evaluators without WhatsApp Business template approval or DLT/TRAI telemarketing registration delays, while keeping the channel adapter decoupled so Meta Cloud API and Exotel/Twilio webhooks can drop in later.
* **Single Unified Live URL:** Next.js `rewrites()` proxies `/api/*` and `/health` from Vercel to Cloud Run so evaluators interact with one domain for both UI inspection and automated `/api/eval/*` grading.
