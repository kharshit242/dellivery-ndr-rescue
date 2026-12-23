# Dellivery NDR Rescue Pilot — Discovery & Scoping Note

## 1. Problem & Current Process
Dellivery ships COD orders for ~2,000 D2C brands; **~18% fail on the first delivery attempt** (customer unreachable, address/landmark/pincode issues, COD not ready, future delivery request, or refusal). Today, a 40-person NDR desk in Gurugram manually calls customers from daily spreadsheets. They reach only **~35%** of customers, frequently after couriers have already marked shipments for Return-to-Origin (RTO). Every RTO costs the brand **₹150–₹200** in two-way freight, driving brand churn.

## 2. Users & Stakeholders
- **NDR Desk Ops Team & Lead (Fatima, 40 agents):** Need a live queue with filters, full multilingual transcripts, one-click human takeover for angry/unresponsive cases, and zero manual spreadsheet reconciliation.
- **Last-Mile Ops Head (Ritu Malhotra):** Needs measurable RTO reduction, re-attempt conversion tracking, full auditability per shipment, and rescue unit economics under **₹10 per rescued shipment**.
- **TMS Engineering (Karan):** Requires strict adherence to legacy TMS limits (30 req/min/key, 50/page pagination, unreliable webhooks, intermittent 500s) and zero duplicate bookings via `Idempotency-Key`.
- **Delivery Couriers & D2C Brands:** Couriers face penalties on double-booked re-attempts; brands prohibit unauthorized discounts, refunds, or free-delivery promises.
- **COD Customers:** Expect quick WhatsApp-style resolution in their preferred script (English, Hinglish, Hindi Devanagari, Tamil) without spam.

## 3. Pilot Success Metrics (4-Week Target)
| Metric | Baseline (Today) | 4-Week Pilot Target | How Measured |
| :--- | :--- | :--- | :--- |
| **RTO Rate (Pilot Brands)** | 31% | **< 24%** | Confirmed RTOs / total pilot NDRs |
| **Re-attempt Delivery Success** | Manual / low | **> 70%** | Rescheduled shipments delivered on next run |
| **Median Time to Resolve** | Hours–days | **< 2 hours** | `ndr.attempted_at` → confirmed TMS write-back |
| **Time to First Outreach** | Post-cutoff | **< 30 minutes** | `ndr_ingested` → first outbound message |
| **Cost per Rescued Shipment** | High manual ops cost | **< ₹10** (target < ₹1) | `(LLM tokens INR + messaging cost) / rescued` |
| **Safety & Integrity SLAs** | Manual errors | **0% duplicates, 0% PII leaks, 0% false promises** | Automated tests + audit timeline |

## 4. Scope & Non-Scope (5-Day Pilot)
**In Scope**
- Resilient TMS integration: polling (50/page) + webhook ingestion, per-key rate limiting (≤25 RPM), retries with backoff, and persistent outbox `Idempotency-Key` write-backs.
- Reason-aware multilingual WhatsApp-style agent (English, Hinglish, Hindi script, Tamil script) handling re-attempt slots (today to +3 days, no Sundays; morning/afternoon/evening), address updates (house no + landmark + live pincode serviceability check), COD-to-prepaid link switching, and confirmed RTOs.
- Strict 2-step confirmation before any TMS mutation; max 1 reminder on no-reply before ops handoff; instant `STOP` opt-out; polite non-argumentative closure on abuse; pre-LLM PII masking.
- Live Ops Console (queue, filters, shipment timeline, human takeover, KPIs, cost/rescue) + per-brand configuration (tone, allowed actions, languages) + 300-conversation evaluation harness.

**Out of Scope**
- Official Meta WhatsApp Business API template approval / production telecom onboarding (simulated via WhatsApp-style web chat for the 5-day pilot).
- Issuing refunds, discounts, partial cancellations, or payment gateway reconciliation (TMS generates payment links).
- Courier beat/route optimization, warehouse reverse-logistics workflows, or ERP/billing integration.
- Sunday re-attempt scheduling or cross-city address transfers outside serviceable pincodes.

## 5. Key Risks & Mitigations
| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| **TMS drops HTTP response after write succeeds** | Double-booked courier run & courier penalty | Persist deterministic `Idempotency-Key` in `tms_outbox` before calling TMS; reuse exact key across all retries. |
| **TMS 30 RPM cap / random 500s** | Polling stalls or eval hook failures | Per-`tms_api_key` token bucket (24 RPM) + exponential backoff with jitter + `Retry-After` handling. |
| **PII sent to third-party LLM / logs** | Legal compliance breach | Mask phone numbers, names, and stored addresses before LLM calls and strip PII from logs. |
| **LLM hallucinating dates, pincodes, or discounts** | Bad courier schedules or brand chargebacks | Deterministic IST date/Sunday validator, live TMS pincode check, 2-step confirmation gate, and post-LLM promise blocker. |
| **Customer spam / abusive interactions** | Opt-out violations & brand damage | Hard pre-LLM `STOP` interceptor calling TMS opt-out, strict 1-reminder cap, polite close + ops flag without TMS write-back on abuse. |