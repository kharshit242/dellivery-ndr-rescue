# Architecture — Dellivery NDR Rescue

## 1. Diagram

End-to-end flow: **NDR events from the TMS (webhook or polling) → agent orchestrator → customer channel (WhatsApp-style web chat) → TMS write-back → ops console.**

```mermaid
flowchart LR
    TMS_IN["Dellivery TMS Sandbox (30 RPM, 50/page, 500s)"]
    INGEST["NDR Ingestion (POST /api/webhooks/tms + 60s Poller)"]
    ORCH["2-Stage Agent Orchestrator (Extract - Validate - Verbalize)"]
    CHAT["Customer Channel (WhatsApp-style Web Chat /simulator)"]
    WRITE["TMS Write-Back (Per-Key 24 RPM + Idempotent Outbox)"]
    OPS["Ops Console (/, /analytics, /brands + Provenance Chips)"]
    DB[("Cloud SQL Postgres 16 (9 Tables)")]
    LLM["Vertex AI gemini-3.5-flash-lite + NIM Fallback"]

    TMS_IN -->|"Webhook / Polling"| INGEST
    INGEST --> ORCH
    ORCH <-->|"PII-Masked Prompts"| LLM
    ORCH <-->|"Outbound / Reply"| CHAT
    ORCH -->|"Confirmed Action"| WRITE
    WRITE -->|"Bearer + Idempotency-Key"| TMS_IN
    WRITE -->|"Status + Audit Trail + Recovery Receipt"| OPS
    INGEST <--> DB
    ORCH <--> DB
    WRITE <--> DB
    OPS <--> DB
```

### Deployment & 2-Stage Pipeline

A single public URL on **Vercel** serves the Next.js 16 Ops Console and `/simulator` UI (per-request nonce CSP via `frontend/src/proxy.ts` and HSTS) and proxies `/api/*` and `/health` to **Google Cloud Run (`asia-south1`, `dellivery-ndr-api`)** backed by **Cloud SQL Postgres 16** (`hide_parameters=True`, Unix socket, Alembic migrations) and **Vertex AI `gemini-3.5-flash-lite`** (automatic NVIDIA NIM fallback).

```mermaid
flowchart TD
    U["Customer / Ops Agent / Eval Harness"] --> NX["Vercel Next.js 16 + src/proxy.ts"]
    NX --> API["Cloud Run FastAPI (--workers 1)"]
    TMS["Dellivery TMS Sandbox"] <-->|"Webhook / 60s Poller / Writes"| API

    API --> S0["Lock-Free Stage 0: STOP Opt-Out + Human/Abuse Guard"]
    S0 --> LOCK["Per-Conversation asyncio.Lock + DB Refresh"]
    LOCK --> FAST["Pure Turn-2 Confirm Fast-Path (0 LLM calls)"]
    LOCK -->|"Non-trivial turn"| S1["Stage 1 extract() (temp=0.0, AgentExtraction, PII-Masked)"]
    S1 --> VAL["Validator + Slot Gating (Weekday, City, Pincode, Slot Carryover) -> TurnOutcome"]
    VAL -->|"opt_out / abuse / no_promise / clarify(no FAQ) / receipt"| TPL["Deterministic Template (Skips Stage 2)"]
    VAL -->|"confirm_* / FAQ / mixed / hints"| S2["Stage 2 verbalize() (temp=0.15, VerbalizedReply, <=4s cap)"]
    S2 -->|"Token leak / premature claim / script / fact guard"| FB["Safe Template Fallback (No Escalation)"]
    S2 -->|"Valid lead-in / reply"| ASM["Assemble Summary (Weekday + Localized Slot/Near) + CTA"]
    FAST --> OUT["TMS Client + Outbox (Idempotency-Key + Outage Pending Reply)"]
    VAL --> OUT
    OUT --> TMS
    API <--> PG[("Cloud SQL Postgres 16 (9 Tables)")]
```

* **Backend API (`backend/app/api/`):** `ops_auth.py` (cookie/Bearer auth, `scrypt$`, DB token revocation, `eval_hooks_enabled`, metrics, eval report), `ops_shipments.py` (SQL-paged queue, admin-only `include_eval=true` filter when `ENABLE_EVAL_HOOKS=true`, detail, audited phone reveal), `ops_actions.py` (takeover, human reply, undo opt-out, manual TMS write-back, reminder, simulated voice preview), `ops_brands.py` (brand policies, sync-now, header-only `X-Webhook-Secret` webhook), `chat_routes.py` (`/simulator`), and `eval_routes.py` (`POST /api/eval/conversations`, `POST /api/eval/conversations/{id}/messages`).
* **Backend Services (`backend/app/services/`):** `llm_client.py` (2-stage `extract()`/`verbalize()` + backward-compatible `decide()`), `orchestrator.py` (lock-free `STOP`, `_conv_locks`, post-LLM state re-read, `<=4s` Stage 2 cap inside `15s` deadline, provenance metadata), `orchestrator_actions.py` (pure confirmation check, slot gating, weekday override, `address_city` cross-region check, `followup_reattempt` carryover, `TMSClientError` handling with `tms_write_failed` + pending/rejected replies), `orchestrator_templates.py` (`TurnOutcome`, 6 canonical tones, `GROUNDING_BUNDLE`, localized dates/slots/CTAs, contradictory/English remark stripping on openers), `safety.py` (EN/HI/TA phone/email/name/unit/wing/society/intro-name masking with landmark exclusion, `stop kar do`, extended no-promise & premature-commitment guards), `validators.py` (multilingual weekday & city extractors, IST Sunday/cutoff checks, `allow_freeform` address parser, Indic-digit-normalized fact checks), `poller.py` (advisory lock, malformed-only page continuation, stale-`pending` + `failed` outbox sweep with customer recovery receipt, redacted error logs, 48h key purge), `tms_client.py`, `outbox_effects.py`, `ndr_ingestion.py`, `ndr_schema.py`, `state_machine.py`, `security.py`.
* **Frontend (`frontend/src/components/`):** `OpsConsole.tsx` composes `ops/useOpsConsole.ts`, `ops/OpsQueuePane.tsx` (admin-only `Include eval tenants` filter toggle), `ops/OpsChatPane.tsx` (provenance chips + collapsed `"Show grounding details"` toggle; zero inline `style={{`), and `ops/OpsDetailPanel.tsx`. Customer chat bubbles never show provenance chips.

---

## 2. Data Model

Cloud SQL **Postgres 16 (9 tables)** via SQLAlchemy 2.0 async models (`JSONB` in production, `JSON` fallback in SQLite tests), `hide_parameters=True` on both engines, and frozen Alembic migrations (`0001_initial_schema`, `0002_phase3_schema`, `0003_revoked_tokens`). Zero DB migration is required for the 2-stage pipeline because it reuses `Conversation.pending_action_json`, `Message.metadata_json`, and `LlmUsageLog` (one row per stage). Partial unique index `uq_conv_one_active_per_shipment` enforces at most one `active` or `awaiting_confirmation` conversation per shipment.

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

* **`Conversation.tms_api_key`:** Fernet-encrypted at rest (`enc:v1:...`, `MultiFernet` rotation) and cleared 48h after resolution once zero `pending`/`failed` outbox rows remain.
* **`Conversation.pending_action_json`:** Holds partial/ready state (`status`, `missing_fields`, `last_validation_reason`, `attempt_count`, `city`, optional `followup_reattempt`, `ready_to_write`). Stage 1 receives non-PII flags only (`pending_safe`), never raw `line1` or `landmark`.
* **`Message.metadata_json` & `Message.redacted_text`:** `metadata_json` stores zero-PII Ops provenance (`stage_used`, `outcome_code`, `validation_reason`, `grounding_refs`, `verbalizer_fallback_reason`, tokens/cost/latency). `redacted_text` is sanitized over the full assembled message before storage; only redacted history re-enters Stage 1 (last 8 turns) and Stage 2 (last 4 turns).
* **`tms_outbox`:** Cross-action versioned `Idempotency-Key`s persisted before calling TMS (`pending` → `succeeded` / `failed` / `rejected` / `superseded`). The poller sweeps both `failed` and stale `pending` rows (`updated_at <= now - 2m`) and sends a customer confirmation receipt (`stage_used="outbox_retry_receipt"`) when delivery retries succeed.

---

## 3. Trade-Offs

* **2-Stage (`Extract` → `Validate` → `Verbalize`) vs. Single-Stage LLM:** Adds a lightweight second LLM call on verbalized turns (~1.7 calls/conversation avg; committed [eval_report.json](eval/eval_report.json) reflects an earlier run before the booked-reattempt-only `rescued` change — **306/306 (100.0%)**, `en` 95/95, `hi` 71/71, `hinglish` 89/89, `ta` 51/51, **0 PII leaks**, **0 promise violations**; independent audit re-run under booked-reattempt-only scoring recorded **100 rescued** at **₹0.3014 LLM-only / ₹0.6686 total per rescued shipment** — regenerate `eval/eval_report.json` after deploy to sync the Analytics banner). In return, extraction (`temp=0.0`, no `reply_text`) is decoupled from grounded phrasing (`temp=0.15`), raw `address_line1` never reaches Stage 2, and Stage 2 failures fall back cleanly to deterministic templates without escalating. `LLMClient.decide()` remains for backward compatibility.
* **Deterministic Guards Over LLM Self-Checking:** Weekday names (`en`/`hinglish`/`hi`/`ta`) override LLM date output in code; `clarify` turns with no FAQ match skip Stage 2 to avoid invented policies; confirmation turns cap Stage 2 to a single lead-in sentence while Python appends the verified summary (`Tue, 29 Dec`, localized slot/near connector) and localized CTA. Slightly narrower phrasing freedom avoids wrong-day bookings, duplicate summaries, and stray English glue words.
* **Single Write per Confirmation (Address + Slot Carryover):** When a customer gives both a new address and a delivery slot in one message, the bot confirms the address first, queues the slot in `followup_reattempt`, and prompts to confirm the re-attempt immediately after address write-back — preserving single-write idempotency per confirmation while not dropping the requested slot.
* **Cross-Region City Prompt vs. Silent Reuse:** Because the TMS pincode endpoint returns no city, a 2-digit postal region change (e.g., `400xxx` → `411xxx`) without an explicit city triggers an extra turn asking for `city` instead of risking misrouting under the old city.
* **Lock-Free `STOP` + Per-Conversation Lock:** `STOP` and human takeover bypass `_conv_locks` so they take effect immediately, while normal turns serialize under `_conv_locks` and re-read `opted_out`/`mode`/`status` after each LLM call (dropping stale replies). Prevents concurrent `"yes"` `500` errors and post-`STOP` proposals within one worker; multi-replica locking would need a distributed lock.
* **Zero DB Migration for Provenance & Stage Cost:** Reusing `Message.metadata_json`, `pending_action_json`, and `LlmUsageLog` avoided migration risk, at the cost of not having a dedicated `stage` column on `llm_usage_logs` for SQL-only stage breakdowns.
* **Landmark Exclusion in Freeform PII Masking:** Public landmarks (`near`, `opp.`, `ke paas`, `அருகில்`) remain unmasked so Stage 1 extracts landmarks reliably, while personal units, `Wing`/`Tower` flats, post-unit societies, freeform buildings/societies, and self-introduced customer names are masked.
* **Tenant Isolation with Admin-Only Eval Filter:** Default Ops Console queries stay locked to the server's `TMS_API_KEY` tenant (eval-hook tenants appear only when an `ops_admin` toggles `include_eval=true` with `ENABLE_EVAL_HOOKS=true`). Prevents cross-tenant leaks while keeping judge evaluation conversations inspectable.
* **Web Simulator + Browser TTS vs. Live WhatsApp/PSTN:** Avoids Meta template approval and TRAI/DLT delays for zero-friction evaluation, with voice preview explicitly labeled as simulated (`simulated: true`).
* **Single-Worker Rate Limits + Postgres Leader Lock + Secure Defaults:** Cloud Run runs `--workers 1` with bounded in-memory `OrderedDict` buckets behind `RateLimiterProtocol` (Redis-ready for horizontal scale), Postgres advisory leader lock (`pg_try_advisory_lock`) for polling, persistent `revoked_tokens` for logout across replicas, `hide_parameters=True` on SQL engines, Vertex AI ADC IAM auth (`roles/aiplatform.user`), and `ENABLE_EVAL_HOOKS` / `ENABLE_SANDBOX_SIMULATOR` defaulting to `false`.
* **Dialect-Aware Median & Frozen Alembic Migrations:** `compute_median_resolution_secs` uses Postgres `percentile_cont(0.5)` with SQLite `statistics.median` fallback; production `init_db()` runs `SELECT 1` instead of `create_all`.
