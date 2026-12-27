# Dellivery NDR Rescue — Discovery Note

## 1. Today's Process
Dellivery ships COD orders for ~2,000 D2C brands; **~18% fail on the first attempt** *(illustrative pilot brief baseline)* (unreachable, address/pincode issues, COD not ready, future delivery request, or refusal). Today, a 40-person NDR desk in Gurugram works daily spreadsheets and makes manual phone calls, reaching only **~35%** of customers *(illustrative pilot brief baseline)*—often after hub cutoff when parcels are already marked Return-to-Origin (RTO). Each RTO costs brands **₹150–₹200** in two-way freight.

## 2. Users
- **Dellivery NDR Ops Team (40 agents) & Last-Mile Ops Lead:** Need a filtered live queue, multilingual transcripts, one-click human takeover, audit trails, and rescue cost under **₹10/shipment**.
- **D2C Brand Ops:** Need brand-specific tones, allowed actions/languages, zero unauthorized refund or discount promises, and lower RTO rates.
- **TMS Engineering & Couriers:** Require strict compliance with TMS limits (30 RPM/key, 50/page pagination, intermittent 500s) and zero duplicate bookings.
- **COD Customers:** Need quick, spam-free resolution in English, Hinglish, Hindi (Devanagari), or Tamil.

## 3. Success Metrics (4-Week Pilot Targets)
| Metric | Baseline | Target | Measurement |
| :--- | :--- | :--- | :--- |
| **RTO Rate** | 31% *(illustrative brief baseline)* | **< 24%** | Confirmed RTOs / total pilot NDRs |
| **Re-attempt Delivery Success** | TBD *(not tracked in mock TMS)* | **> 70%** | Rescheduled shipments delivered on next attempt *(booking-only in mock TMS)* |
| **Median Time to Resolve** | Hours–days | **< 2 hours** | `Conversation.created_at → resolved_at` (live: `attempted_at → resolved_at`) |
| **Time to First Outreach** | Post-cutoff | **< 30 min** | `ndr_ingested → first outbound` *(when auto-outreach is enabled; not yet in KPI API)* |
| **Cost / Rescued Shipment** | High manual | **< ₹10** | `(LLM INR + est. ₹0.12 WhatsApp utility) / booked rescue` |
| **Safety & Integrity SLAs** | Manual errors | **0% duplicates, 0% PII leaks, 0% false promises** | Automated tests + audit timeline |

## 4. Scope & Non-Scope (5-Day Pilot)
**In Scope**
- **Resilient TMS sync & writes:** 50/page polling with persisted cursor, header-authenticated webhook (`X-Webhook-Secret`), 24 RPM/key limiter, retries/backoff, and idempotent `tms_outbox` with stale-write superseding and auto-retry sweeps.
- **Multilingual AI agent (`en`, `hinglish`, `hi`, `ta`):** Two-step propose-then-confirm flow for re-attempts (today to +3 days IST, no Sundays or passed slots), address updates (house no. + landmark + live pincode check), prepaid links, and RTOs.
- **Safety & compliance:** Local-first `STOP` opt-out, polite abuse closure, pre-LLM EN/HI/TA PII masking, clause-level no-promise guard, and atomic max-1 reminder before escalation.
- **Ops Console & policies:** Auth + RBAC (`HttpOnly` cookie, `scrypt$`, DB token revocation), tenant isolation, 60s `POST` phone reveal, human takeover, audit timeline, per-brand policies (with quiet-hours auto-outreach toggle), cost analytics, and 300+ eval harness.

**Out of Scope**
- Live Meta WhatsApp Business template approval / TRAI DLT telephony (simulated via web chat and explicitly labeled browser TTS voice preview).
- Enterprise SAML/OIDC SSO, courier `delivered` callback tracking, refunds/discounts, payment reconciliation, Sunday deliveries, and multi-replica Redis rate limiting.

## 5. Risks & Mitigations
| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| **TMS drops responses / returns HTML 200** *(technical)* | Double-booked couriers or false success | Persist versioned `Idempotency-Key` in `tms_outbox` before calling TMS, reject non-JSON 2xx bodies, supersede stale writes, auto-retry transient failures. |
| **TMS outage during `STOP` opt-out** *(operational/customer)* | Opted-out customer re-contacted | Commit local `opted_out = True` before TMS call; block outreach and retry TMS sync in background. |
| **PII sent to third-party LLM / logs** *(customer/compliance)* | Privacy breach | Strip stored names/phones/addresses; mask ASCII/Devanagari/Tamil phones, emails, and EN/HI/TA address units before LLM calls. |
| **LLM hallucinates dates, pincodes, or refunds** *(customer/brand)* | Failed delivery or brand liability | Deterministic IST Sunday/slot validator, live TMS pincode check, 2-step confirmation gate, and clause-level no-promise blocker. |
| **Spam, spoofed webhooks, or single-point scaling** *(operational)* | Customer annoyance / forged NDRs | Atomic `reminder_sent_at IS NULL` claim, constant-time `X-Webhook-Secret` header check, and Postgres advisory poller lock. |
