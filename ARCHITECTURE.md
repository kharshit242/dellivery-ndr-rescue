# Architecture — Dellivery NDR Rescue

## 1. High-Level System Architecture

A single public URL on **Vercel** serves both the Next.js 16 Ops Console / WhatsApp Simulator UI (with per-request nonce CSP via `src/proxy.ts` and HSTS) and proxies `/api/*` and `/health` to a **Google Cloud Run (`asia-south1`)** FastAPI container backed by **Cloud SQL Postgres 16** (private Unix socket, Alembic migrations) and **Vertex AI Gemini 3.5 Flash-Lite** (with automatic NVIDIA NIM fallback).

```mermaid
flowchart LR
    subgraph Client["Browser / Evaluator"]
        UI["Next.js 16 Ops Desk & Simulator"]
        EVAL["Automated Eval Harness<br/>POST /api/eval/*"]
    end

    subgraph Edge["Vercel (bom1)"]
        NX["Next.js App Router + src/proxy.ts<br/>Nonce CSP + /api/* Proxy Rewrites"]
    end

    subgraph GCP["Google Cloud Platform (asia-south1)"]
        API["FastAPI Backend (Cloud Run)<br/>SecurityMiddleware + Modular Ops Routers"]
        POLL["4-Stage Background Poller (60s)<br/>Sync · Reminders · Outbox Retry · Key Purge"]
        ORCH["Hybrid NDR Orchestrator<br/>(State Machine + Deterministic Guards)"]
        TMS_C["Resilient TMS Client<br/>(Per-Key Bucket + Backoff + Outbox)"]
        SQL[("Cloud SQL Postgres 16<br/>8 Tables · Alembic · Unix Socket")]
        VAI["Vertex AI<br/>gemini-3.5-flash-lite (10s cap)"]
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
    VAI -.->|"On Error (<15s total)"| NIM
    ORCH --> TMS_C
    TMS_C <-->|"Bearer Key + Idempotency-Key"| TMS
    API <--> SQL
    TMS_C <--> SQL
```

### Modular Code Organization

* **Backend API (`backend/app/api/`):** `ops_routes.py` aggregates `ops_auth.py` (auth, revocation, metrics, eval report), `ops_shipments.py` (SQL-paged queue, detail, audited phone reveal), `ops_actions.py` (takeover, human reply, undo opt-out, manual TMS write-back, reminder, voice preview), `ops_brands.py` (brand policies, sync-now, header-authenticated webhook), and `ops_common.py` (shared schemas, fail-closed tenant hash, dialect-aware Postgres `percentile_cont(0.5)` median).
* **Backend Services (`backend/app/services/`):** `orchestrator.py` delegates templates/localized copy to `orchestrator_templates.py`, shipment ingestion to `ndr_ingestion.py`, payload validation to `ndr_schema.py`, transitions to `state_machine.py`, and unified write-back outcomes to `outbox_effects.py`.
* **Frontend Ops Desk (`frontend/src/components/`):** `OpsConsole.tsx` composes `ops/useOpsConsole.ts`, `ops/OpsQueuePane.tsx`, `ops/OpsChatPane.tsx`, and `ops/OpsDetailPanel.tsx`.

---

## 2. Data Model (Cloud SQL Postgres 16 — 8 Tables)

All 8 tables use SQLAlchemy 2.0 async models with native PostgreSQL `JSONB` in production (falling back to `JSON` for in-memory SQLite `pytest` runs) and versioned Alembic migrations (`0001_initial`, `0002_phase3_schema`). A dialect-safe partial unique index (`uq_conv_one_active_per_shipment`) enforces at most one active or awaiting-confirmation conversation per shipment.

```mermaid
erDiagram
    BRAND_CONFIGS {
        uuid id PK
        text brand_name UK
        text tone
        jsonb allowed_actions
        jsonb supported_languages
        text support_contact
        boolean auto_outreach_enabled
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

    POLLER_STATE {
        text key PK
        int cursor_page
        timestamptz updated_at
    }

    REVOKED_TOKENS {
        text jti PK
        timestamptz expires_at
        timestamptz revoked_at
    }

    SHIPMENTS ||--o{ CONVERSATIONS : has
    CONVERSATIONS ||--o{ MESSAGES : contains
    SHIPMENTS ||--o{ TIMELINE_EVENTS : records
    SHIPMENTS ||..o{ TMS_OUTBOX : "logical (tenant_key_hash, awb)"
    CONVERSATIONS ||--o{ LLM_USAGE_LOGS : tracks
```

---

## 3. Fault Tolerance & Crash-Safe Idempotency (M2 + M4)

The Dellivery TMS enforces a **30 req/min per-key limit**, injects **random 500s**, and **occasionally drops HTTP responses after a write already succeeded** on the server.

1. **Per-Key Token Bucket (`24 req/min`):** Bounded LRU buckets keyed by `sha256(tms_api_key)` prevent the background poller from starving automated evaluator requests on separate tenant keys.
2. **Cross-Action Versioned Outbox (`tms_outbox`):** Persists each write with a deterministic `Idempotency-Key` before calling TMS, compares against the latest active delivery write across *all* delivery actions (`reattempt -> rto -> reattempt` allocates a fresh versioned key), marks obsolete pending/failed writes `superseded`, and marks permanent non-429 `4xx` responses `rejected`.
3. **4-Stage Isolated Poller & Persisted Cursor:** `run_poll_cycle` executes (1) savepoint-isolated NDR sync using DB-persisted `PollerState.cursor_page`, (2) atomic max-1 reminder sweep, (3) failed-outbox retry sweep applying `apply_tms_write_outcome` uniformly, and (4) 48h grace-TTL cleanup clearing `Conversation.tms_api_key` once resolved with zero pending/failed outbox rows.
4. **DB Connection Hygiene:** Implicit SQL read transactions are closed before awaiting external LLM calls, live pincode checks, and TMS write-backs.

---

## 4. Hybrid Orchestrator, Security & Deterministic Guardrails (M3 + M6)

The LLM acts strictly as a **structured intent & slot extractor (`AgentDecision` Pydantic schema)** inside a deterministic state machine (`state_machine.py`) with bounded timeouts (`10s` per provider, `HttpRetryOptions(attempts=1)`, `15s` overall deadline):

| Guardrail | Enforcement Layer | Behavior |
| :--- | :--- | :--- |
| **Ops Auth, RBAC & Revocation** | `security.py`, `ops_auth.py`, `main.py` | HMAC-SHA256 session tokens delivered via `HttpOnly; SameSite=Lax` cookie (`X-Requested-With` CSRF guard on cookie mutations) or `Authorization: Bearer`, stdlib `scrypt$` password hashes (`OPS_ADMIN_PASSWORD_HASH` / `OPS_USERS_JSON` `password_hash`), persistent DB-backed `revoked_tokens` table + L1 cache, admin-only brand policy & opt-out undo routes, fail-closed tenant hash (`503` if `TMS_API_KEY` empty), `MultiFernet` rotation, and production startup fail-fast checks. |
| **Pure-ASGI Security & Rate Limits** | `security.py`, `frontend/src/proxy.ts` | Streaming body-size cap (`413`) preserving CORS headers, trusted-proxy `X-Forwarded-For` parsing (`TRUSTED_PROXY_HOPS`), per-IP, per-conversation, hourly `/api/chat/sandbox-ndr`, and dedicated `/api/eval/*` limiters (`429`), plus HSTS and per-request nonce CSP in production. |
| **Hard `STOP` Opt-Out** | Pre-LLM check (`safety.py` + `orchestrator.py`) | Matches EN/Hinglish/HI/TA/emoji opt-out phrases while preserving time-window & alternate-channel instructions; honored even on `closed_abuse` threads; persists local `opted_out=True` before TMS sync. |
| **Multilingual PII Boundary** | Pre-LLM + Log sanitizer (`safety.py`) | Masks ASCII, Devanagari (`०-९`), and Tamil (`௦-௯`) phones, emails, full & individual name tokens, and EN/HI/TA house/flat units and street addresses (`[UNIT_X]`). |
| **No-Promise Policy Guard** | Post-LLM clause check (`safety.py`) | Blocks commercial promise concepts (`discount`, `refund`, `cashback`, `free delivery`, `waiver`) across EN/Hinglish/HI/TA whenever an explicit promise verb appears or strict refusal / non-promising support redirect is absent. |
| **IST Date, Sunday & Slot Cutoffs** | Deterministic validator (`validators.py`) | Enforces `today <= date <= today + 3 days` in `Asia/Kolkata`, blocks Sundays, and enforces same-day IST slot cutoffs (`morning < 12:00`, `afternoon < 16:00`, `evening < 20:00`) on backend and frontend. |
| **Header-Only Webhook Security** | `ops_brands.py`, `ndr_schema.py` | `POST /api/webhooks/tms` validates `X-Webhook-Secret` header only (query tokens rejected with `401`) and rejects malformed payloads with `422`. |

---

## 5. Key Engineering Trade-Offs

* **Cloud SQL (`db-f1-micro` in `asia-south1`) + Alembic Migrations:** Schema evolution is managed by frozen Alembic migrations (`0001_initial`, `0002_phase3_schema`, `0003_revoked_tokens`); in `ENVIRONMENT=production`, `init_db()` verifies connectivity (`SELECT 1`) instead of running `create_all`. `BrandConfig` is intentionally a global brand policy catalog, while operational tables are isolated by `tenant_key_hash`.
* **Horizontal Scaling Readiness:** Background polling is guarded by a PostgreSQL advisory leader lock (`pg_try_advisory_lock`) and logout revocation is persisted in `revoked_tokens`. Rate limiting currently uses bounded in-memory `OrderedDict` buckets behind `RateLimiterProtocol` so Redis can be plugged in if scaled past the single-replica pilot (`--min-instances 1`).
* **Dialect-Aware Median Aggregation:** `compute_median_resolution_secs` executes native SQL `percentile_cont(0.5)` on PostgreSQL and falls back cleanly to Python `statistics.median` on SQLite tests.
* **Secure-by-Default Feature Flags:** `ENABLE_EVAL_HOOKS` and `ENABLE_SANDBOX_SIMULATOR` default to `false` in code and are explicitly enabled via environment variables on demo/grading deployments.
* **Vertex AI ADC vs. Static API Keys:** Cloud Run authenticates to `gemini-3.5-flash-lite` via IAM (`roles/aiplatform.user`) with bounded HTTP timeouts and automatic failover to NVIDIA NIM (`nemotron-3.5-super-vl-120b-a12b`).
* **Web-Based WhatsApp Simulator + Web Speech Voice Preview:** Enables zero-friction evaluation without Meta template approval or DLT/TRAI registration delays, while explicitly labeling browser TTS voice previews as simulated (`simulated: true`).