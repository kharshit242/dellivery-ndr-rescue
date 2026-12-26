# Dellivery NDR Rescue Pilot — Discovery & Scoping Note

## 1. Problem & Current Process
Dellivery ships COD orders for ~2,000 D2C brands; **~18% fail on the first delivery attempt** (customer unreachable, address/landmark/pincode issues, COD not ready, future delivery request, or refusal). Today, a 40-person NDR desk in Gurugram manually calls customers from daily spreadsheets, reaching only **~35%** of customers—often after hub cutoff when shipments are already marked Return-to-Origin (RTO). Every RTO costs the brand **₹150–₹200** in two-way freight, driving merchant churn.

## 2. Users & Stakeholders
- **NDR Desk Ops Team & Lead (Fatima, 40 agents):** Need a live queue with filters, full multilingual transcripts, one-click human takeover for angry/unresponsive cases, and zero manual spreadsheet reconciliation.
- **Last-Mile Ops Head (Ritu Malhotra):** Needs measurable RTO reduction, re-attempt conversion tracking, full per-shipment auditability, and rescue unit economics under **₹10 per rescued shipment**.
- **TMS Engineering (Karan):** Requires strict adherence to legacy TMS limits (30 req/min/key, 50/page pagination, unreliable webhooks, intermittent 500s) and zero duplicate bookings via `Idempotency-Key`.
- **Delivery Couriers & D2C Brands:** Couriers face penalties on double-booked re-attempts; brands prohibit unauthorized discounts, refunds, or free-delivery promises.
- **COD Customers:** Expect fast WhatsApp-style resolution in their preferred script (English, Hinglish, Hindi Devanagari, Tamil) without spam.

## 3. Pilot Success Metrics & RTO Reduction Strategy (4-Week Target)
| Metric | Baseline (Today) | 4-Week Pilot Target | How Measured |
| :--- | :--- | :--- | :--- |
| **RTO Rate (Pilot Brands)** | 31% | **< 24%** | Confirmed RTOs / total pilot NDRs |
| **Re-attempt Delivery Success** | Manual / low | **> 70%** | Rescheduled shipments delivered on next attempt |
| **Median Time to Resolve** | Hours–days | **< 2 hours** | Sandbox pilot: `Conversation.created_at → resolved_at` (`get_ops_metrics`); live webhook rollout: `attempted_at → resolved_at` |
| **Time to First Outreach** | Post-cutoff | **< 30 minutes** *(when auto-outreach is enabled)* | `ndr_ingested` → first outbound message *(manual-only in default sandbox; not computed by `get_ops_metrics`)* |
| **Cost per Rescued Shipment** | High manual ops cost | **< ₹10** (benchmark ₹0.30) | `(LLM tokens INR + messaging cost) / rescued` |
| **Safety & Integrity SLAs** | Manual errors | **0% duplicates, 0% PII leaks, 0% false promises** | Automated pytest regressions + audit timeline |

**RTO Reduction Strategy (31% → <24%):**
1. **Beat hub cutoff via instant multilingual outreach:** Message customers within minutes of NDR ingestion across English, Hinglish, Hindi Devanagari, and Tamil rather than waiting for next-day spreadsheets.
2. **Fix root failure causes before re-dispatch:** Enforce live pincode serviceability + landmark capture on `ADDRESS_ISSUE`, offer one-tap prepaid switching on `COD_NOT_READY`, and confirm explicit non-Sunday IST slots before writing to TMS.
3. **Structured fallback without spam:** Send at most 1 follow-up reminder on silence, then escalate to outbound voice fallback and Gurugram ops takeover for high-value or frustrated customers.

## 4. Scope & Non-Scope (5-Day Pilot)
**In Scope**
- Resilient TMS integration: 50/page polling + authenticated webhook ingestion, per-key rate limiting (≤24 RPM), backoff retries, non-JSON 2xx rejection, and crash-safe `tms_outbox` `Idempotency-Key` writes with automatic retry sweeps.
- Hybrid multilingual agent (English, Hinglish, Hindi Devanagari, Tamil) covering re-attempt slots (today to +3 days IST, no Sundays), address updates (house no + landmark + live pincode check), prepaid link switching, and confirmed RTOs.
- Mandatory 2-step confirmation before TMS mutations; atomic max-1 reminder; local-first `STOP` opt-out; polite closure on abuse; pre-LLM PII masking and concept-level no-promise guard.
- Live Ops Console with Ops authentication, role-based access control (`ops_admin` / `ops_agent`), server-side logout revocation, fail-closed tenant isolation, `MultiFernet` credential encryption at rest, audited phone reveal, queue/filters, timeline, human takeover, brand-policy-enforced manual overrides, simulated voice preview, KPIs, per-brand configuration (including per-brand auto-outreach), and 300-conversation eval harness.

**Out of Scope**
- Official Meta WhatsApp Business API template approval / TRAI DLT telecom onboarding (simulated via WhatsApp-style web chat and browser voice playback for the 5-day pilot).
- Enterprise SAML/OIDC SSO identity provider integration (pilot uses signed per-agent credentials via `OPS_USERS_JSON` / admin account; IdP SSO integrates post-pilot).
- Issuing refunds, discounts, partial cancellations, payment reconciliation, Sunday deliveries, or courier beat optimization.

## 5. Key Assumptions
- **TMS as source of truth:** All shipment states, pincode serviceability (`GET /v1/pincodes/{pincode}`), and prepaid payment link generation are owned by Dellivery's TMS.
- **Channel parity:** Customer response behavior on the WhatsApp web simulator reflects production WhatsApp Business Cloud API interactions once templates are approved.
- **Unit economics baseline:** Blended cost assumes ₹0.12 per WhatsApp utility conversation plus Vertex AI Gemini 3.5 Flash-Lite token pricing at ₹92.5/USD and an average ₹175 RTO loss saved per rescued shipment.
- **Single-replica pilot poller:** Running `--min-instances 1` keeps the in-process 24 RPM bucket and 60s poller clean for the pilot; multi-replica production will move rate limiting to Redis and polling to Cloud Scheduler.

## 6. Key Risks & Mitigations
| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| **TMS drops HTTP response or returns HTML 200** | Double-booked courier or false success | Persist `tms_outbox` `Idempotency-Key` before calling TMS, reject non-JSON 2xx bodies, version keys on mind-changes (`morning → evening → morning`), and auto-retry failed outbox rows. |
| **TMS outage during `STOP` opt-out** | Opted-out customer gets re-contacted | Persist local `opted_out = True` and commit *before* TMS call; block new conversations on opted-out AWBs and auto-retry TMS sync in background. |
| **PII sent to third-party LLM / logs** | Legal compliance breach | Never send stored phone/name/address to LLM; scrub spaced phones, first names, and tokenize unit/street prefixes reversibly before LLM calls. |
| **LLM hallucinating dates, pincodes, or discounts** | Bad schedules or brand chargebacks | Deterministic IST Sunday validator, live TMS pincode check, 2-step confirmation gate, and clause-level concept/refusal no-promise blocker. |
| **Concurrent reminders or unauthorized webhooks** | Customer spam or spoofed NDRs | Atomic SQL `WHERE reminder_sent_at IS NULL` claim + takeover block; constant-time `X-Webhook-Secret` validation on `/api/webhooks/tms`. |

## Sandbox Operational Notes
- **Auto-outreach controls (`AUTO_START_OUTREACH` + per-brand `auto_outreach_enabled`):** Both default to `false` so polling/webhooks do not flood synthetic NDRs automatically; operators trigger outreach on demand from Ops Desk or enable global/per-brand auto-outreach (both respecting IST quiet hours `21:00–09:00` and `STOP` opt-outs).
- **Secure-by-default flags:** `ENABLE_EVAL_HOOKS` and `ENABLE_SANDBOX_SIMULATOR` default to `false` in code and are explicitly opted into on demo/grading deployments.
- **Voice Preview:** Bonus outbound voice escalation generates 4-language scripts and previews audio via Browser Web Speech TTS (`simulated: true`), explicitly labeled in UI and audit timelines until Exotel/Twilio telephony is wired.