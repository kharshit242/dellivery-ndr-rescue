# Architecture — Dellivery NDR Rescue

This document covers the three core architectural views: **1. System Diagram**, **2. Data Model**, and **3. Engineering Trade-Offs**, aligned with the end-to-end flow:

> **NDR events from the TMS (webhook or polling) → agent orchestrator → customer channel (WhatsApp-style web chat) → TMS write-back → ops console.**

---

## 1. Architecture Diagram

### 1.1 End-to-End Flow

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
    WRITE -->|"Status + Audit Trail"| OPS
    INGEST <--> DB
    ORCH <--> DB
    WRITE <--> DB
    OPS <--> DB
```

### 1.2 Deployment & 2-Stage Pipeline Detail

A single public URL on **Vercel** serves the Next.js 16 Ops Console and `/simulator` UI (with per-request nonce CSP via `frontend/src/proxy.ts` and HSTS) and proxies `/api/*` and `/health` to **Google Cloud Run (`asia-south1`, `dellivery-ndr-api`)** backed by **Cloud SQL Postgres 16** (private Unix socket, Alembic migrations) and **Vertex AI `gemini-3.5-flash-lite`** (automatic NVIDIA NIM fallback).

```mermaid
flowchart TD
    U["Customer / Ops Agent / Eval Harness"] --> NX["Vercel Next.js 16 + src/proxy.ts"]
    NX --> API["Cloud Run FastAPI (--workers 1)"]
    TMS["Dellivery TMS Sandbox"] <-->|"Webhook / 60s Poller / Writes"| API

    API --> S0["Stage 0 (0 LLM calls): STOP Opt-Out + Pure Turn-2 Confirm"]
    S0 -->|"Non-trivial turn"| S1["Stage 1 extract() (temp=0.0, AgentExtraction, PII-Masked)"]
    S1 --> VAL["Deterministic Validator + Slot Gating -> TurnOutcome"]
    VAL -->|"opt_out / abuse / no_promise / receipt"| TPL["Deterministic Template (Skips Stage 2)"]
    VAL -->|"confirm_* / clarify / mixed / hints"| S2["Stage 2 verbalize() (temp=0.15, VerbalizedReply, <=4s cap)"]
    S2 -->|"Token leak / premature claim / script / fact guard"| FB["Safe Template Fallback (No Escalation)"]
    S2 -->|"Valid lead-in / reply"| ASM["Assemble Confirmation Block + Localized CTA"]
    VAL --> OUT["TMS Client + Outbox (Idempotency-Key)"]
    OUT --> TMS
    API <--> PG[("Cloud SQL Postgres 16 (9 Tables)")]
```

### Modular Code Organization

* **Backend API (`backend/app/api/`):** `ops_routes.py` aggregates `ops_auth.py` (auth, revocation, metrics, eval report), `ops_shipments.py` (SQL-paged queue, detail, audited phone reveal), `ops_actions.py` (takeover, human reply, undo opt-out, manual TMS write-back, reminder, simulated voice preview), `ops_brands.py` (brand policies, sync-now, header-only `X-Webhook-Secret` webhook), and `ops_common.py` (shared schemas, fail-closed tenant hash, dialect-aware Postgres `percentile_cont(0.5)` median). `chat_routes.py` serves `/simulator`; `eval_routes.py` preserves `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages`.
* **Backend Services (`backend/app/services/`):**
  * `llm_client.py`: 2-stage `extract()` and `verbalize()` (plus backward-compatible `decide()`), shared Gemini/NIM fallback, bounded deadlines, and per-stage `LlmUsageLog` accounting.
  * `orchestrator.py`: Stage 0 → Stage 1 → Validation → Stage 2 sequencing, `<=4s` verbalizer cap inside `OVERALL_DEADLINE_SECONDS = 15.0`, non-PII provenance metadata persisted in `Message.metadata_json`.
  * `orchestrator_actions.py`: Pure `is_direct_confirmation()`, `clean_field()` recovery, explicit slot-extraction gating across `collecting_address` / `needs_pincode` / `collecting_reattempt`, loop-breaking `attempt_count` + `last_validation_reason`, escalation offer at `attempt_count >= 3`, and `TurnOutcome` emission.
  * `orchestrator_templates.py`: `TurnOutcome`, 6 canonical `TONE_STYLE_GUIDES`, `GROUNDING_BUNDLE`, `EXTRACT_SYSTEM_PROMPT`, `VERBALIZE_SYSTEM_PROMPT`, localized `CONFIRMATION_CTAS`, `LOCALIZED_NEAR` / `•` summary blocks, and deterministic fallbacks.
  * `safety.py`: Case/whitespace-tolerant `PLACEHOLDER_TOKEN_RE`, EN/HI/TA phone/email/name/unit masking, freeform building/society masking with landmark preposition/postposition exclusion, clause-aware `violates_no_promise_policy()`, and `contains_premature_commitment()`.
  * `validators.py`: IST date/Sunday/cutoff checks, live pincode checks, `allow_freeform` address-shape fallback parser (filtering apology/filler commas), and Indic-digit-normalized `verify_verbalized_reply()`.
  * `poller.py`, `tms_client.py`, `outbox_effects.py`, `ndr_ingestion.py`, `ndr_schema.py`, `state_machine.py`, `security.py`.
* **Frontend (`frontend/src/components/`):** `OpsConsole.tsx` composes `ops/useOpsConsole.ts`, `ops/OpsQueuePane.tsx`, `ops/OpsChatPane.tsx` (compact provenance chips + collapsed `"Show grounding details"` toggle; zero inline `style={{`), and `ops/OpsDetailPanel.tsx`. Customer chat bubbles never show provenance chips.

---

## 2. Data Model (Cloud SQL Postgres 16 — 9 Tables)

All 9 tables use SQLAlchemy 2.0 async models with native PostgreSQL `JSONB` in production (falling back to `JSON` for in-memory SQLite `pytest` runs) and frozen Alembic migrations (`0001_initial_schema`, `0002_phase3_schema`, `0003_revoked_tokens`). The 2-stage pipeline requires **zero DB schema changes** because it reuses `Conversation.pending_action_json`, `Message.metadata_json`, and `LlmUsageLog` (one row per LLM stage).

A dialect-safe partial unique index (`uq_conv_one_active_per_shipment`) enforces at most one `active` or `awaiting_confirmation` conversation per shipment.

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

### Key JSONB & Security Semantics

* **`Conversation.tms_api_key`:** Fernet-encrypted at rest (`enc:v1:...`, supporting `MultiFernet` rotation) and cleared 48h after resolution once zero pending/failed outbox rows remain.
* **`Conversation.pending_action_json`:** Holds structured partial/ready state including `status` (`collecting_address`, `needs_pincode`, `collecting_reattempt`, `ready`), `missing_fields`, `last_validation_reason`, `attempt_count`, and `ready_to_write`. Stage 1 receives only non-PII flags/metadata (`pending_safe`), never raw `line1` or `landmark`.
* **`Message.metadata_json` (Ops provenance, zero PII):** Stores `stage_used`, `outcome_code`, `validation_reason`, `grounding_refs` (e.g., `tms:pincode_check:411021=serviceable`, `policy:ist_cutoff`, `brand_cfg:tone=formal_premium`), `verbalizer_fallback_reason`, and combined token/cost/latency metrics.
* **`Message.redacted_text`:** Persisted via `redact_for_logs()` over the full assembled message before storage; only redacted history is passed back to Stage 1 (last 8 turns) and Stage 2 (last 4 turns).

---

## 3. Reliability, Guardrails & Security Controls

| Layer | Enforcement | Behavior |
| :--- | :--- | :--- |
| **Fault-Tolerant TMS Client** | `tms_client.py`, `tms_outbox` | Bounded LRU per-key `24 req/min` bucket, retries with backoff on transient 5xx/dropped responses, rejects non-JSON `2xx`, cross-action versioned `Idempotency-Key`s, marks stale writes `superseded`, permanent `4xx` as `rejected`. |
| **4-Stage Background Poller** | `poller.py`, `poller_state` | Postgres advisory leader lock (`pg_try_advisory_lock`); runs (1) savepoint-isolated NDR sync with persisted cursor, (2) atomic max-1 reminder sweep, (3) failed-outbox retry sweep, and (4) 48h `tms_api_key` grace purge. |
| **Hard `STOP` & Safety Bypasses** | `safety.py`, `orchestrator.py` | Pre-LLM EN/Hinglish/HI/TA/emoji opt-out (preserving time-window / alternate-channel instructions, honored even on `closed_abuse`), local `opted_out=True` committed before TMS sync; `opt_out`, `close_politely`, `no_promise`, and post-TMS `committed_action` receipts skip Stage 2 entirely. |
| **PII Boundary** | `safety.py`, `orchestrator.py` | Permanently masks EN/HI/TA phones, emails, names, and stored addresses. Reversibly tokenizes `[UNIT_N]` for units, numbered streets, and freeform buildings/societies while excluding landmark-preceded/followed spans. Stage 2 never receives raw `address_line1`. |
| **False-Confirmation & Fact Guards** | `safety.py`, `validators.py`, `orchestrator_templates.py` | Stage 2 emits only a 1-sentence tone-matched lead-in on `confirm_*` turns (checked for length, duplicate facts, `contains_premature_commitment()`, and `violates_no_promise_policy()`); Python appends the verified summary block (`•` + localized `"near"` connector) and localized CTA. Non-confirm turns pass Indic-digit-normalized script/fact checks. |
| **Ops Auth, RBAC & Edge Security** | `security.py`, `ops_auth.py`, `frontend/src/proxy.ts` | `HttpOnly; SameSite=Lax` cookie (`X-Requested-With` CSRF check) or Bearer token, `scrypt$` password hashes, persistent DB `revoked_tokens` + L1 cache, admin-only policy/opt-out undo routes, fail-closed tenant hash (`503` if `TMS_API_KEY` empty), header-only `X-Webhook-Secret`, streaming `413` cap preserving CORS, per-IP/conv/eval rate limits, HSTS, and nonce CSP. |

**Latest Verified Eval (`eval/run_eval.py`, `gemini-3.5-flash-lite`):** **306/306 (100.0%)**, `en` 95/95, `hi` 71/71, `hinglish` 89/89, `ta` 51/51, `address_update` 57/57, **0 PII leaks**, **0 promise violations**, 525 live calls (281 `extract` + 244 `verbalize`), **₹0.1448 LLM-only / ₹0.3391 total per rescued shipment**.

---

## 4. Key Trade-Offs

* **2-Stage (`Extract` → `Validate` → `Verbalize`) vs. Single-Stage LLM:** Adds a second lightweight LLM call on verbalized turns (~1.7 calls/conv average after Stage 0 fast-path and deterministic safety skips; ₹0.1448 LLM-only per rescued shipment) in exchange for strict separation of structured extraction (`temp=0.0`, no `reply_text`) from grounded tone-matched phrasing (`temp=0.15`), zero raw `address_line1` exposure to Stage 2, and clean template fallback with **no unnecessary escalation** if Stage 2 times out or fails a guard. `LLMClient.decide()` is kept intact for backward compatibility.
* **No New DB Migration for 2-Stage & Provenance:** Reusing `Message.metadata_json`, `Conversation.pending_action_json`, and `LlmUsageLog` (one row per stage) avoided schema migration risk and deployment downtime, at the cost of not having a separate `stage` column on `llm_usage_logs` for SQL-only stage breakdowns.
* **Deterministic Confirmation Summary + Lead-In vs. Full Freeform Generation:** Capping Stage 2 to a single tone-matched lead-in sentence on `confirm_*` turns slightly reduces phrasing freedom in exchange for guaranteeing zero hallucinated pincodes, dates, amounts, duplicate details, or stray English glue words in Hindi/Tamil replies.
* **Landmark Exclusion in Freeform PII Masking:** Public landmarks (`near`, `opp.`, `ke paas`, `அருகில்`, etc.) remain unmasked so Stage 1 reliably extracts landmarks alongside units/pincodes, while personal building/apartment/society names without `Flat`/`House` prefixes are still tokenized as `[UNIT_N]`.
* **Web-Based WhatsApp Simulator + Browser TTS Voice Preview:** Avoids Meta WhatsApp Business template approvals and TRAI/DLT registration delays for zero-friction evaluation, while explicitly labeling voice previews as simulated (`simulated: true`).
* **Single-Worker In-Memory Rate Limiters + Postgres Leader Lock:** Keeps deployment lean (`db-f1-micro`, Cloud Run `--workers 1`) while ensuring safe single-leader polling (`pg_try_advisory_lock`) and multi-replica-safe logout revocation (`revoked_tokens`). `RateLimiterProtocol` isolates rate limiting so Redis can replace the bounded in-memory `OrderedDict` buckets when scaling past one instance.
* **Cloud SQL + Frozen Alembic Migrations + Secure Defaults:** Production `init_db()` validates connectivity (`SELECT 1`) instead of calling `create_all`; `BrandConfig` is a global brand policy catalog while operational tables are isolated by `tenant_key_hash`. `ENABLE_EVAL_HOOKS` and `ENABLE_SANDBOX_SIMULATOR` default to `false` in code and are explicitly enabled only via environment config.
* **Vertex AI ADC vs. Static API Keys:** Cloud Run authenticates to `gemini-3.5-flash-lite` via IAM (`roles/aiplatform.user`) with bounded timeouts (`10s` per provider, `15s` overall, `HttpRetryOptions(attempts=1)`) and automatic NVIDIA NIM failover, reducing secret sprawl at the cost of GCP IAM coupling.
* **Dialect-Aware Median Aggregation:** `compute_median_resolution_secs` executes native SQL `percentile_cont(0.5)` on PostgreSQL and falls back to Python `statistics.median` on SQLite unit tests.
