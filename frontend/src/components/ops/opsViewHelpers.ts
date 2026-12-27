import {
  ChatMessage,
  formatActionLabel,
  formatISODateShort,
  formatISTTime,
  formatTone,
  humanizeTimelineEvent,
  ShipmentDetail,
} from "@/lib/api";

export type ChatFeedItem =
  | { kind: "msg"; id: string; at: number; msg: ChatMessage }
  | { kind: "divider"; id: string; at: number; label: string; tone: "amber" | "teal" | "rose" };

const DIVIDER_EVENTS = new Set([
  "human_takeover",
  "ai_resumed",
  "voice_call_simulated",
  "voice_call_initiated",
  "escalated_no_reply",
  "escalated_abuse",
  "opted_out",
]);

export function buildChatFeed(detail: ShipmentDetail | null): ChatFeedItem[] {
  if (!detail) return [];
  const items: ChatFeedItem[] = detail.messages.map((m) => ({
    kind: "msg",
    id: m.id,
    at: m.created_at ? new Date(m.created_at).getTime() : 0,
    msg: m,
  }));

  for (const ev of detail.timeline) {
    if (!DIVIDER_EVENTS.has(ev.event_type)) continue;
    const h = humanizeTimelineEvent(ev);
    const tone: "amber" | "teal" | "rose" =
      ev.event_type === "opted_out" || ev.event_type === "escalated_abuse"
        ? "rose"
        : ev.event_type === "ai_resumed" ||
          ev.event_type === "voice_call_simulated" ||
          ev.event_type === "voice_call_initiated"
        ? "teal"
        : "amber";
    items.push({
      kind: "divider",
      id: `div-${ev.id}`,
      at: ev.created_at ? new Date(ev.created_at).getTime() : 0,
      label: `${h.title} · ${formatISTTime(ev.created_at)}`,
      tone,
    });
  }
  return items.sort((a, b) => a.at - b.at);
}

export function getChatStatusBadge(
  detail: ShipmentDetail | null,
  flags: {
    isOptedOut: boolean;
    isClosedAbuse: boolean;
    isResolved: boolean;
    isEscalated: boolean;
  }
): { label: string; cls: string; dot: string } | null {
  if (!detail) return null;
  if (!detail.conversation) {
    return {
      label: "Pending",
      cls: "border-[rgba(56,189,248,0.25)] bg-[rgba(56,189,248,0.12)] text-[#38BDF8]",
      dot: "bg-[#38BDF8]",
    };
  }
  if (flags.isOptedOut) {
    return { label: "Opted Out", cls: "border-[#27272A] bg-[#18181B] text-[#A1A1AA]", dot: "bg-[#71717A]" };
  }
  if (flags.isClosedAbuse) {
    return { label: "Closed", cls: "border-[#27272A] bg-[#18181B] text-[#A1A1AA]", dot: "bg-[#71717A]" };
  }
  if (detail.shipment.resolution_status === "rto") {
    return {
      label: "RTO",
      cls: "border-[rgba(244,63,94,0.25)] bg-[rgba(244,63,94,0.12)] text-[#FB7185]",
      dot: "bg-[#F43F5E]",
    };
  }
  if (flags.isResolved) {
    return {
      label: "Resolved",
      cls: "border-[rgba(16,185,129,0.25)] bg-[rgba(16,185,129,0.12)] text-[#34D399]",
      dot: "bg-[#10B981]",
    };
  }
  if (flags.isEscalated) {
    return {
      label: "Escalated",
      cls: "border-[rgba(245,158,11,0.25)] bg-[rgba(245,158,11,0.12)] text-[#FBBF24]",
      dot: "bg-[#F59E0B]",
    };
  }
  if (detail.conversation.mode === "human") {
    return {
      label: "Human Active",
      cls: "border-[#3F3F46] bg-[#18181B] text-[#FAFAFA]",
      dot: "bg-[#F59E0B] animate-pulse",
    };
  }
  return {
    label: "AI Active",
    cls: "border-[rgba(20,184,166,0.28)] bg-[rgba(20,184,166,0.12)] text-[#2DD4BF]",
    dot: "bg-[#14B8A6] animate-pulse",
  };
}

export function getPendingStateBanner(
  detail: ShipmentDetail | null,
  flags: { isEscalated: boolean; isTerminalChat: boolean }
): { amber: boolean; text: string } | null {
  const p = detail?.conversation?.pending_action;
  if (!p || typeof p !== "object" || flags.isTerminalChat) return null;
  const action = String(p.action || "");
  const ready = Boolean(p.ready_to_write);
  const prefix = flags.isEscalated
    ? "Pending action (awaiting ops / expired)"
    : ready
    ? "Ready for TMS Write"
    : "Collecting details";

  if (action === "reattempt") {
    const dateStr = formatISODateShort(String(p.date || ""));
    const slotRaw = String(p.slot || "");
    const slotStr = slotRaw ? slotRaw[0].toUpperCase() + slotRaw.slice(1) : "";
    return {
      amber: flags.isEscalated,
      text: ready
        ? `${prefix}: Re-attempt ${dateStr}${slotStr ? `, ${slotStr}` : ""}${flags.isEscalated ? "" : " — awaiting customer confirmation"}`
        : `${prefix}: Re-attempt date & slot`,
    };
  }
  if (action === "address_update") {
    if (ready) {
      return {
        amber: flags.isEscalated,
        text: `${prefix}: ${String(p.line1 || "")}, ${String(p.pincode || "")}${flags.isEscalated ? "" : " — awaiting confirmation"}`,
      };
    }
    const missing: string[] = [];
    if (!p.line1) missing.push("house/flat");
    if (!p.landmark) missing.push("landmark");
    if (!p.pincode) missing.push("6-digit pincode");
    return { amber: flags.isEscalated, text: `${prefix}: Address missing ${missing.join(", ")}` };
  }
  if (action === "prepaid") {
    return { amber: flags.isEscalated, text: `${prefix}: Switch COD → Prepaid UPI link` };
  }
  if (action === "rto") {
    return { amber: flags.isEscalated, text: `${prefix}: Confirm Return (RTO)` };
  }
  return null;
}

const STAGE_LABELS: Record<string, { badge: string; detail: string }> = {
  "stage1_extract+stage2_verbalize": {
    badge: "AI Drafted",
    detail: "Drafted by AI and checked against policy",
  },
  stage0_fast_path: {
    badge: "Instant Confirm",
    detail: "Confirmed directly from the customer's reply",
  },
  stage0_already_booked: {
    badge: "Already Booked",
    detail: "Replied with the existing booking (no duplicate update)",
  },
  "stage1_extract+deterministic_fallback": {
    badge: "Standard Reply",
    detail: "Used a safe standard reply after automated check",
  },
  "stage1_extract+deterministic_template": {
    badge: "Policy Reply",
    detail: "Sent a standard policy response",
  },
  deterministic_template: {
    badge: "Policy Reply",
    detail: "Sent a standard policy response",
  },
  stage1_outage: {
    badge: "AI Unavailable",
    detail: "AI service unavailable; escalated to Ops Desk",
  },
  outbox_retry_receipt: {
    badge: "Sync Receipt",
    detail: "Sent after a delayed courier update succeeded",
  },
};

const OUTCOME_LABELS: Record<string, string> = {
  confirm_prepaid: "Asking to confirm prepaid",
  confirm_reattempt: "Asking to confirm re-attempt",
  confirm_address_update: "Asking to confirm address",
  confirm_rto: "Asking to confirm return (RTO)",
  committed_action: "Saved to courier",
  already_booked: "Already booked",
  invalid_pincode: "Pincode rejected",
  missing_address_fields: "Asked for missing address",
  pick_date_slot: "Asked for date & slot",
  slot_passed: "Slot already passed",
  reject_pending: "Proposal cancelled",
  action_disabled: "Not allowed by brand policy",
  close_politely: "Closed politely (frustrated)",
  no_promise: "Declined refund/discount",
  opt_out: "Customer opted out",
  redirect: "Redirected to delivery",
  clarify: "Asked for clarification",
  llm_outage_fallback: "Escalated to Ops Desk",
  tms_write_pending: "Pending courier confirmation",
  tms_write_rejected: "Courier rejected update",
};

const VALIDATION_LABELS: Record<string, string> = {
  unserviceable_pincode: "Pincode not serviceable",
  invalid_pincode_format: "Invalid pincode format",
  missing_pincode: "Missing pincode",
  slot_already_passed: "Today's slot passed",
  out_of_window: "Date outside 3-day window",
  sunday_not_allowed: "No Sunday delivery",
  not_ready_to_confirm: "Details incomplete",
  no_new_slot_extracted: "No new details found",
};

const FALLBACK_LABELS: Record<string, string> = {
  empty_reply: "AI returned blank text",
  placeholder_token_leak: "Blocked unredacted placeholder",
  final_placeholder_guard: "Blocked unredacted placeholder",
  no_promise_violation: "Blocked discount/refund promise",
  final_no_promise_guard: "Blocked discount/refund promise",
  premature_commitment: "Blocked early booking claim",
  script_mismatch: "Language check failed",
  english_lead_in: "Kept reply in customer's language",
  duplicate_reply: "Avoided repeating last message",
  budget_exhausted: "AI took too long",
  confirmation_intro_too_long: "Lead-in was too long",
  confirmation_intro_duplicate_facts: "Avoided repeating summary",
};

const POLICY_LABELS: Record<string, string> = {
  opt_out: "Opt-out policy applied",
  abuse_close: "Frustrated-customer close policy",
  no_promise: "No discount/refund promise policy",
  outage_escalate: "Service outage escalation policy",
  ist_cutoff: "IST delivery window & cutoff check",
  sunday_shift: "Shifted Sunday delivery to Monday",
};

const FAQ_LABELS: Record<string, string> = {
  address_fee: "FAQ: Address update fee",
  courier_call: "FAQ: Courier call before delivery",
  delivery_window: "FAQ: Delivery days & time slots",
  payment_options: "FAQ: COD vs prepaid payment",
};

function toTitleLabel(raw: string): string {
  return raw
    .replace(/[_-]+/g, " ")
    .trim()
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function humanizeGroundingRef(ref: string): string {
  if (ref === "brand_cfg:allowed_actions") return "Checked against brand's allowed actions";
  if (ref.startsWith("brand_cfg:tone=")) {
    return `Brand tone: ${formatTone(ref.slice("brand_cfg:tone=".length))}`;
  }
  if (ref.startsWith("tms:pincode_check:")) {
    const rest = ref.slice("tms:pincode_check:".length);
    const [pin, status = ""] = rest.split("=");
    if (status === "serviceable") return `Pincode ${pin} is serviceable`;
    if (status === "unserviceable" || status === "not_serviceable") {
      return `Pincode ${pin} is not serviceable`;
    }
    if (status === "invalid_6_digit_format") return `Pincode ${pin} format is invalid`;
    return `Pincode ${pin} check: ${toTitleLabel(status || "checked")}`;
  }
  if (ref.startsWith("tms:write:")) {
    return `Courier update: ${formatActionLabel(ref.slice("tms:write:".length))}`;
  }
  if (ref.startsWith("policy:")) {
    const key = ref.slice("policy:".length);
    return POLICY_LABELS[key] || `${toTitleLabel(key)} policy`;
  }
  if (ref.startsWith("faq:")) {
    const key = ref.slice("faq:".length);
    return FAQ_LABELS[key] || `FAQ: ${toTitleLabel(key)}`;
  }
  if (ref.startsWith("shipment:status=")) {
    return `Shipment status: ${toTitleLabel(ref.slice("shipment:status=".length))}`;
  }
  if (ref === "source:outbox_retry") return "Delayed retry succeeded";
  return toTitleLabel(ref.replace(/[:=]/g, " "));
}

function humanizeFallbackReason(raw: string): string {
  if (FALLBACK_LABELS[raw]) return FALLBACK_LABELS[raw];
  if (raw.startsWith("missing_")) return "Missed a required detail";
  return "Used safe standard reply";
}

export interface HumanizedMessageProvenance {
  stageBadge: string | null;
  stageDetail: string | null;
  outcomeLabel: string | null;
  validationLabel: string | null;
  fallbackLabel: string | null;
  checkLabels: string[];
}

export function humanizeMessageProvenance(
  meta: Record<string, unknown> | null | undefined
): HumanizedMessageProvenance | null {
  if (!meta) return null;
  const stageUsed = typeof meta.stage_used === "string" && meta.stage_used ? meta.stage_used : null;
  const outcomeCode =
    typeof meta.outcome_code === "string" && meta.outcome_code ? meta.outcome_code : null;
  const validationReason =
    typeof meta.validation_reason === "string" && meta.validation_reason
      ? meta.validation_reason
      : null;
  const fallbackReason =
    typeof meta.verbalizer_fallback_reason === "string" && meta.verbalizer_fallback_reason
      ? meta.verbalizer_fallback_reason
      : null;
  const groundingRefs = Array.isArray(meta.grounding_refs)
    ? meta.grounding_refs.filter((r): r is string => typeof r === "string" && r.length > 0)
    : [];

  if (!stageUsed && !outcomeCode && !validationReason && !fallbackReason && groundingRefs.length === 0) {
    return null;
  }

  const stageInfo = stageUsed ? STAGE_LABELS[stageUsed] : undefined;
  return {
    stageBadge: stageInfo?.badge ?? (stageUsed ? toTitleLabel(stageUsed.replace(/\+/g, " ")) : null),
    stageDetail: stageInfo?.detail ?? (stageUsed ? toTitleLabel(stageUsed.replace(/\+/g, " ")) : null),
    outcomeLabel: outcomeCode ? OUTCOME_LABELS[outcomeCode] ?? toTitleLabel(outcomeCode) : null,
    validationLabel: validationReason
      ? VALIDATION_LABELS[validationReason] ?? toTitleLabel(validationReason)
      : null,
    fallbackLabel: fallbackReason ? humanizeFallbackReason(fallbackReason) : null,
    checkLabels: groundingRefs.map(humanizeGroundingRef),
  };
}
