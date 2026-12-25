export interface OpsMetrics {
  total_shipments: number;
  contacted: number;
  uncontacted?: number;
  in_progress?: number;
  pending_conversations?: number;
  resolved: number;
  rescued: number;
  rto: number;
  escalated: number;
  opted_out: number;
  rescued_pct: number;
  median_time_to_resolve_secs?: number;
  median_time_to_resolve_mins: number;
  estimated_rto_savings_inr: number;
  llm_total_cost_inr: number;
  whatsapp_est_cost_inr: number;
  cost_per_rescued_inr: number;
  llm_cost_per_rescued_inr: number;
  total_llm_tokens: number;
  by_reason_code: Record<string, number>;
  by_status: Record<string, number>;
}

export interface ShipmentSummary {
  id: string;
  awb: string;
  ndr_id: string;
  brand: string;
  item_name?: string;
  reason_code: string;
  courier_remark: string | null;
  attempt_no: number;
  payment_mode: string;
  cod_amount: number;
  customer_name: string;
  customer_phone_masked: string;
  city: string;
  pincode: string;
  resolution_status: string;
  final_action: string | null;
  language: string;
  is_contacted?: boolean;
  conversation_id: string | null;
  conversation_status: string | null;
  conversation_mode: "ai" | "human";
  reminder_sent?: boolean;
  opted_out: boolean;
  waiting_for_reply?: boolean;
  escalation_reason?: string | null;
  last_message_sender?: string | null;
  last_message_at?: string | null;
  updated_at: string | null;
}

export interface ChatMessage {
  id: string;
  sender: "agent" | "customer" | "human_ops" | "system";
  text: string;
  redacted_text?: string;
  language?: string | null;
  metadata?: Record<string, unknown>;
  created_at: string | null;
}

export interface TimelineItem {
  id: string;
  event_type: string;
  actor: string;
  summary: string;
  details: Record<string, unknown>;
  created_at: string | null;
}

export interface OutboxItem {
  idempotency_key: string;
  action_type: string;
  endpoint: string;
  status: string;
  attempts: number;
  last_http_status: number | null;
  created_at: string | null;
}

export interface BrandConfigItem {
  brand_name: string;
  tone: string;
  allowed_actions: string[];
  supported_languages: string[];
  support_contact: string;
}

export interface ShipmentDetail {
  shipment: {
    id: string;
    awb: string;
    ndr_id: string;
    brand: string;
    reason_code: string;
    courier_remark: string | null;
    attempt_no: number;
    attempted_at: string | null;
    payment_mode: string;
    cod_amount: number;
    customer_name: string;
    customer_phone: string;
    phone_masked: boolean;
    address: { line1: string; city: string; pincode: string };
    items: { sku?: string; name: string; qty?: number }[];
    resolution_status: string;
    final_action: string | null;
  };
  brand_config: Omit<BrandConfigItem, "brand_name"> | null;
  conversation: {
    id: string;
    status: string;
    mode: "ai" | "human";
    detected_language: string;
    opted_out: boolean;
    reminder_sent_at: string | null;
    pending_action: Record<string, unknown> | null;
    resolved_at: string | null;
  } | null;
  messages: ChatMessage[];
  timeline: TimelineItem[];
  tms_outbox: OutboxItem[];
}

export interface VoiceCallResponse {
  conversation_id: string;
  awb: string;
  language: string;
  voice_locale: string;
  script: string;
  customer_phone_masked: string;
}

// --- IST Time & Human-Readable Formatters ---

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
    case "voice_call_initiated":
      return { title: "Outbound AI Voice Call", summary: cleanSummary, tone: "violet" };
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

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
    cache: "no-store",
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`API ${res.status}: ${text}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  getMetrics: () => apiFetch<OpsMetrics>("/api/ops/metrics"),

  listShipments: (params: Record<string, string>) => {
    const qs = new URLSearchParams(
      Object.entries(params).filter(([, v]) => v && v !== "all")
    ).toString();
    return apiFetch<{ items: ShipmentSummary[]; count: number; total_matching?: number }>(
      `/api/ops/shipments${qs ? `?${qs}` : ""}`
    );
  },

  getShipmentDetail: (awb: string, revealPhone = false) =>
    apiFetch<ShipmentDetail>(
      `/api/ops/shipments/${encodeURIComponent(awb)}?reveal_phone=${revealPhone}`
    ),

  syncNow: (maxPages = 1, autoStart = false) =>
    apiFetch<{ status: string; ingested: number; started: number }>("/api/ops/sync-now", {
      method: "POST",
      body: JSON.stringify({ max_pages: maxPages, auto_start_conversations: autoStart }),
    }),

  toggleTakeover: (convId: string, mode: "ai" | "human", agentName = "Fatima (NDR Desk)") =>
    apiFetch<{ conversation_id: string; mode: "ai" | "human" }>(
      `/api/ops/conversations/${convId}/takeover`,
      { method: "POST", body: JSON.stringify({ mode, agent_name: agentName }) }
    ),

  sendHumanReply: (convId: string, text: string, agentName = "Fatima (NDR Desk)") =>
    apiFetch<ChatMessage>(`/api/ops/conversations/${convId}/reply`, {
      method: "POST",
      body: JSON.stringify({ text, agent_name: agentName }),
    }),

  sendReminder: (convId: string) =>
    apiFetch<{ sent: boolean; messages: { text: string }[] }>(
      `/api/ops/conversations/${convId}/remind`,
      { method: "POST" }
    ),

  triggerVoiceCall: (convId: string) =>
    apiFetch<VoiceCallResponse>(`/api/ops/conversations/${convId}/voice-call`, {
      method: "POST",
    }),

  manualTmsAction: (awb: string, payload: Record<string, unknown>) =>
    apiFetch<{ status: string; action: string; idempotency_key: string }>(
      `/api/ops/shipments/${encodeURIComponent(awb)}/manual-action`,
      { method: "POST", body: JSON.stringify(payload) }
    ),

  listBrands: () => apiFetch<{ items: BrandConfigItem[] }>("/api/ops/brands"),

  updateBrand: (brandName: string, body: Partial<Omit<BrandConfigItem, "brand_name">>) =>
    apiFetch<BrandConfigItem>(`/api/ops/brands/${encodeURIComponent(brandName)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),

  createSandboxNdrChat: (reasonCode: string, language: string, customerName: string) =>
    apiFetch<{ awb: string; conversation_id: string; messages: { text: string }[] }>(
      "/api/chat/sandbox-ndr",
      {
        method: "POST",
        body: JSON.stringify({
          reason_code: reasonCode,
          language,
          customer_name: customerName,
        }),
      }
    ),

  startChatForAwb: (awb: string) =>
    apiFetch<{ awb: string; conversation_id: string; resumed: boolean }>(
      `/api/chat/start/${encodeURIComponent(awb)}`,
      { method: "POST" }
    ),

  getChatThread: (convId: string) =>
    apiFetch<{
      conversation_id: string;
      awb: string;
      brand: string;
      reason_code: string;
      cod_amount: number;
      items: { name: string }[];
      status: string;
      mode: "ai" | "human";
      detected_language: string;
      opted_out: boolean;
      messages: ChatMessage[];
    }>(`/api/chat/${convId}`),

  sendCustomerMessage: (convId: string, text: string) =>
    apiFetch<{ messages: { text: string }[] }>(`/api/chat/${convId}/messages`, {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
};