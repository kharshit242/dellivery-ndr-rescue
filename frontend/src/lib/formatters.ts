import type { DeliverySlot, TimelineItem } from "./apiTypes";

function parseUtcDate(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const hasTz = /[zZ]|[+-]\d{2}:\d{2}$/.test(iso);
  const d = new Date(hasTz ? iso : `${iso}Z`);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function formatISTTime(iso: string | null | undefined): string {
  const d = parseUtcDate(iso);
  if (!d) return "";
  return (
    new Intl.DateTimeFormat("en-IN", {
      timeZone: "Asia/Kolkata",
      hour: "numeric",
      minute: "2-digit",
      hour12: true,
    }).format(d) + " IST"
  );
}

export function formatISODateShort(isoDate: string | null | undefined): string {
  if (!isoDate) return "";
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(isoDate.trim());
  if (!m) return isoDate;
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
  if (Number.isNaN(d.getTime())) return isoDate;
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "UTC",
    day: "numeric",
    month: "short",
  }).format(d);
}

export const SLOT_CUTOFF_HOURS_IST: Record<DeliverySlot, number> = {
  morning: 12,
  afternoon: 16,
  evening: 20,
};

export function getIstNowParts(now: Date = new Date()): {
  dateIso: string;
  weekday: string;
  hour: number;
} {
  const dateIso = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(now);
  const weekday = new Intl.DateTimeFormat("en-US", {
    timeZone: "Asia/Kolkata",
    weekday: "short",
  }).format(now);
  const hourStr = new Intl.DateTimeFormat("en-US", {
    timeZone: "Asia/Kolkata",
    hour: "2-digit",
    hour12: false,
  }).format(now);
  const parsedHour = Number(hourStr);
  return { dateIso, weekday, hour: parsedHour === 24 ? 0 : parsedHour };
}

function addDaysToIso(isoDate: string, days: number): string {
  const [y, m, d] = isoDate.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d + days));
  return dt.toISOString().slice(0, 10);
}

function isoWeekdayUtc(isoDate: string): number {
  const [y, m, d] = isoDate.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d)).getUTCDay();
}

export function getIstReattemptBounds(now: Date = new Date()): { min: string; max: string } {
  const { dateIso } = getIstNowParts(now);
  return { min: dateIso, max: addDaysToIso(dateIso, 3) };
}

export function getDefaultIstReattemptDate(now: Date = new Date()): string {
  const { dateIso } = getIstNowParts(now);
  for (let offset = 1; offset <= 3; offset++) {
    const candidate = addDaysToIso(dateIso, offset);
    if (isoWeekdayUtc(candidate) !== 0) {
      return candidate;
    }
  }
  return addDaysToIso(dateIso, 1);
}

export function getAvailableIstSlotsForDate(
  dateIso: string,
  now: Date = new Date()
): DeliverySlot[] {
  const all: DeliverySlot[] = ["morning", "afternoon", "evening"];
  if (!/^\d{4}-\d{2}-\d{2}$/.test(dateIso)) return all;
  const { dateIso: todayIso, hour } = getIstNowParts(now);
  if (dateIso < todayIso) return [];
  if (dateIso > todayIso) return all;
  return all.filter((slot) => hour < SLOT_CUTOFF_HOURS_IST[slot]);
}

export function validateIstReattemptInput(
  dateIso: string,
  slot: DeliverySlot,
  now: Date = new Date()
): string | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(dateIso)) {
    return "Please choose a valid re-attempt date (YYYY-MM-DD).";
  }
  const { min, max } = getIstReattemptBounds(now);
  if (dateIso < min || dateIso > max) {
    return `Date must be within today (${min}) to +3 days (${max}) IST.`;
  }
  if (isoWeekdayUtc(dateIso) === 0) {
    return "Sundays are not available for delivery. Please pick Mon–Sat.";
  }
  const openSlots = getAvailableIstSlotsForDate(dateIso, now);
  if (!openSlots.includes(slot)) {
    return openSlots.length > 0
      ? `Today's ${slot} slot has already passed. Available today: ${openSlots.join(", ")}.`
      : "All delivery slots for today have closed. Please pick tomorrow or a later valid date.";
  }
  return null;
}

export function formatRelativeTime(iso: string | null | undefined): string {
  const d = parseUtcDate(iso);
  if (!d) return "";
  const diffSec = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000));
  if (diffSec < 60) return "just now";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.floor(hrs / 24)}d ago`;
}

export function formatDuration(mins: number, secs?: number): string {
  const totalSec = secs !== undefined ? Math.round(secs) : Math.round(mins * 60);
  if (totalSec <= 0) return "—";
  if (totalSec < 60) return `${totalSec}s`;
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  if (m < 60) return s > 0 ? `${m}m ${s}s` : `${m}m`;
  const h = Math.floor(m / 60);
  const remM = m % 60;
  return remM > 0 ? `${h}h ${remM}m` : `${h}h`;
}

export function formatTone(tone: string): string {
  return tone
    .split("_")
    .map((w) => (w ? w[0].toUpperCase() + w.slice(1) : ""))
    .join(" & ");
}

export function formatReason(code: string): string {
  const map: Record<string, string> = {
    CUSTOMER_NOT_REACHABLE: "Not Reachable",
    ADDRESS_ISSUE: "Address Issue",
    COD_NOT_READY: "COD Not Ready",
    FUTURE_DELIVERY_REQUESTED: "Future Delivery",
    CUSTOMER_REFUSED: "Customer Refused",
  };
  return map[code] || code.replaceAll("_", " ");
}

export function formatActionLabel(action: string): string {
  const map: Record<string, string> = {
    reattempt: "Re-attempt",
    address_update: "Address Update",
    prepaid: "Prepaid Link",
    rto: "Return (RTO)",
    opt_out: "Opted Out",
  };
  return map[action] || action.replaceAll("_", " ");
}

export function formatLanguageLabel(lang: string): string {
  const map: Record<string, string> = {
    en: "English",
    hinglish: "Hinglish",
    hi: "Hindi",
    ta: "Tamil",
  };
  return map[lang.toLowerCase()] || lang.toUpperCase();
}

function normalizeSummaryText(summary: string): string {
  return summary
    .replace(/\((en|hinglish|hi|ta)\)/gi, (_, code: string) => `(${formatLanguageLabel(code)})`)
    .replace(/\bin (en|hinglish|hi|ta)\b/gi, (_, code: string) => `in ${formatLanguageLabel(code)}`)
    .replace(/\s+[—-]\s+AI auto-replies paused/gi, " · AI auto-replies paused")
    .replace(/\s*\(AI auto-replies paused\)/gi, " · AI auto-replies paused")
    .replace(/took over conversation\s+AI auto-replies paused/gi, "took over conversation · AI auto-replies paused");
}

export function humanizeTimelineEvent(ev: TimelineItem): {
  title: string;
  summary: string;
  tone: "emerald" | "amber" | "rose" | "sky" | "violet";
} {
  const d = ev.details || {};
  const cleanSummary = normalizeSummaryText(ev.summary);

  switch (ev.event_type) {
    case "ndr_ingested":
      return { title: "NDR Ingested", summary: cleanSummary, tone: "sky" };
    case "outbound_sent":
      return { title: "AI Outreach Sent", summary: cleanSummary, tone: "sky" };
    case "customer_replied":
      return { title: "Customer Replied", summary: cleanSummary, tone: "sky" };
    case "agent_replied":
      return { title: "AI Replied", summary: cleanSummary, tone: "sky" };
    case "action_proposed":
      return { title: "Action Proposed", summary: cleanSummary, tone: "violet" };
    case "pincode_checked": {
      const ok = Boolean(d.valid) && Boolean(d.serviceable);
      const pin = String(d.pincode || "");
      return {
        title: ok ? "Pincode Verified" : "Pincode Check Failed",
        summary: ok
          ? `Pincode ${pin} is valid and serviceable`
          : `Pincode ${pin} is invalid or not serviceable`,
        tone: ok ? "emerald" : "amber",
      };
    }
    case "tms_write_attempted":
      return { title: "Syncing to TMS", summary: cleanSummary, tone: "amber" };
    case "tms_write_succeeded":
      return { title: "TMS Updated", summary: cleanSummary, tone: "emerald" };
    case "ops_manual_tms_write":
      return { title: "Manual Ops TMS Update", summary: cleanSummary, tone: "emerald" };
    case "human_takeover":
      return { title: "Human Ops Took Over", summary: cleanSummary, tone: "amber" };
    case "ai_resumed":
      return { title: "Handed Back to AI", summary: cleanSummary, tone: "violet" };
    case "human_reply_sent":
    case "ops_human_replied":
      return { title: "Human Ops Replied", summary: cleanSummary, tone: "amber" };
    case "reminder_sent":
      return { title: "Reminder Sent (1/1)", summary: cleanSummary, tone: "amber" };
    case "escalated_no_reply":
      return { title: "Escalated to Ops Desk", summary: cleanSummary, tone: "amber" };
    case "escalated_abuse":
      return { title: "Escalated — Frustrated", summary: cleanSummary, tone: "rose" };
    case "policy_guard_no_promise":
      return { title: "Policy Guard Triggered", summary: cleanSummary, tone: "amber" };
    case "opted_out":
      return { title: "Customer Opted Out (STOP)", summary: cleanSummary, tone: "rose" };
    case "voice_call_simulated":
      return { title: "Simulated Voice Script (Browser TTS)", summary: cleanSummary, tone: "violet" };
    case "voice_call_initiated":
      return { title: "Simulated Voice Call Preview", summary: cleanSummary, tone: "violet" };
    case "opt_out_reversed":
      return { title: "Opt-Out Reversed (Audited)", summary: cleanSummary, tone: "amber" };
    case "ndr_reopened":
      return { title: "New Attempt — Shipment Reopened", summary: cleanSummary, tone: "sky" };
    case "tms_write_retry_succeeded":
      return { title: "TMS Auto-Retry Succeeded", summary: cleanSummary, tone: "emerald" };
    case "llm_outage_escalated":
      return { title: "AI Outage — Escalated to Ops", summary: cleanSummary, tone: "rose" };
    case "pii_phone_revealed":
      return { title: "PII Phone Revealed (Audit)", summary: cleanSummary, tone: "amber" };
    default:
      return {
        title: ev.event_type.replaceAll("_", " "),
        summary: cleanSummary,
        tone: "sky",
      };
  }
}
