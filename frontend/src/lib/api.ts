export interface OpsMetrics {
  total_shipments: number;
  contacted: number;
  uncontacted?: number;
  in_progress?: number;
  pending_conversations?: number;
  resolved: number;
  rescued: number;
  rescued_booked?: number;
  rescue_rate_incl_escalated_pct?: number;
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
  auto_outreach_enabled?: boolean;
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
    chat_token?: string;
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

// --- IST Re-attempt Date & Same-Day Slot Helpers (AUD-14, AUD-32, AUD-33) ---

export type DeliverySlot = "morning" | "afternoon" | "evening";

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
  return new Date(Date.UTC(y, m - 1, d)).getUTCDay(); // 0 = Sun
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
    case "voice_call_simulated":
      return { title: "Simulated Voice Script (Browser TTS)", summary: cleanSummary, tone: "violet" };
    case "voice_call_initiated":
      return { title: "Simulated Voice Call Preview", summary: cleanSummary, tone: "violet" };
    case "ops_human_replied":
      return { title: "Human Ops Replied", summary: cleanSummary, tone: "amber" };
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

export interface OpsUser {
  email: string;
  name: string;
  role: string;
}

export interface EvalReport {
  available?: boolean;
  model?: string;
  provider?: string;
  total_conversations?: number;
  passed?: number;
  accuracy_pct?: number;
  rescued_shipments?: number;
  pii_leaks?: number;
  promise_violations?: number;
  cost_per_rescued_shipment_inr?: number;
  llm_only_cost_per_rescued_inr?: number;
  by_language?: Record<string, { passed: number; total: number; accuracy_pct: number }>;
}

const OPS_TOKEN_KEY = "dellivery_ops_token";
const OPS_USER_KEY = "dellivery_ops_user";
const CHAT_TOKENS_KEY = "dellivery_chat_tokens";
const SIM_SESSION_KEY = "dellivery_sim_session";

export const OPS_AUTH_EXPIRED_EVENT = "dellivery:ops-auth-expired";

export function getOpsToken(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.sessionStorage.getItem(OPS_TOKEN_KEY);
  } catch {
    return null;
  }
}

export function getOpsUser(): OpsUser | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(OPS_USER_KEY);
    return raw ? (JSON.parse(raw) as OpsUser) : null;
  } catch {
    return null;
  }
}

export function setOpsSession(token: string, user: OpsUser): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(OPS_TOKEN_KEY, token);
    window.sessionStorage.setItem(OPS_USER_KEY, JSON.stringify(user));
  } catch {}
}

export function clearOpsSession(): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.removeItem(OPS_TOKEN_KEY);
    window.sessionStorage.removeItem(OPS_USER_KEY);
    window.sessionStorage.removeItem(CHAT_TOKENS_KEY);
    window.sessionStorage.removeItem(SIM_SESSION_KEY);
  } catch {}
}

const MAX_CHAT_TOKENS = 25;

export function saveChatToken(convId: string, token: string): void {
  if (typeof window === "undefined" || !convId || !token) return;
  try {
    const raw = window.sessionStorage.getItem(CHAT_TOKENS_KEY);
    const map = raw ? (JSON.parse(raw) as Record<string, string>) : {};
    delete map[convId];
    map[convId] = token;
    const keys = Object.keys(map);
    while (keys.length > MAX_CHAT_TOKENS) {
      const oldest = keys.shift();
      if (oldest) delete map[oldest];
    }
    window.sessionStorage.setItem(CHAT_TOKENS_KEY, JSON.stringify(map));
  } catch {}
}

export function getChatToken(convId: string): string | null {
  if (typeof window === "undefined" || !convId) return null;
  try {
    const raw = window.sessionStorage.getItem(CHAT_TOKENS_KEY);
    if (!raw) return null;
    const map = JSON.parse(raw) as Record<string, string>;
    return map[convId] || null;
  } catch {
    return null;
  }
}

export function saveSimulatorSession(convId: string, awb: string): void {
  if (typeof window === "undefined" || !convId) return;
  try {
    window.sessionStorage.setItem(SIM_SESSION_KEY, JSON.stringify({ convId, awb }));
  } catch {}
}

export function getSimulatorSession(): { convId: string; awb: string } | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(SIM_SESSION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { convId?: unknown; awb?: unknown };
    if (typeof parsed.convId === "string" && parsed.convId) {
      return { convId: parsed.convId, awb: typeof parsed.awb === "string" ? parsed.awb : "" };
    }
    return null;
  } catch {
    return null;
  }
}

export function clearSimulatorSession(): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.removeItem(SIM_SESSION_KEY);
  } catch {}
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export function parseApiErrorMessage(status: number, rawBody: string): string {
  const trimmed = (rawBody || "").trim();
  if (trimmed) {
    try {
      const parsed = JSON.parse(trimmed) as { detail?: unknown; message?: string };
      if (typeof parsed.detail === "string" && parsed.detail.trim()) {
        return parsed.detail.trim();
      }
      if (Array.isArray(parsed.detail) && parsed.detail.length > 0) {
        const msgs = (parsed.detail as Array<{ msg?: string; loc?: unknown[] }>)
          .slice(0, 3)
          .map((item) => {
            if (!item?.msg) return "";
            const field = Array.isArray(item.loc) ? String(item.loc[item.loc.length - 1] ?? "") : "";
            return field ? `${field}: ${item.msg}` : item.msg;
          })
          .filter(Boolean);
        if (msgs.length > 0) {
          return msgs.join("; ");
        }
      }
      if (typeof parsed.message === "string" && parsed.message.trim()) {
        return parsed.message.trim();
      }
    } catch {
      // Fall through to plain text if short and non-HTML
      if (!trimmed.startsWith("<") && trimmed.length <= 200) {
        return trimmed;
      }
    }
  }
  if (status === 401) return "Session expired or authentication required. Please sign in.";
  if (status === 403) return "This action is not permitted by policy.";
  if (status === 404) return "Requested record was not found.";
  if (status === 413) return "Request payload is too large.";
  if (status === 429) return "Too many requests. Please wait a moment and try again.";
  if (status >= 500) return "Service is temporarily unavailable. Please try again shortly.";
  return `Request failed (HTTP ${status}).`;
}

async function apiFetch<T>(
  path: string,
  init?: RequestInit & { chatToken?: string | null; skipAuthHeader?: boolean }
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((init?.headers as Record<string, string>) || {}),
  };

  if (!init?.skipAuthHeader) {
    const opsToken = getOpsToken();
    if (opsToken && !headers.Authorization) {
      headers.Authorization = `Bearer ${opsToken}`;
    }
  }
  if (init?.chatToken) {
    headers["X-Chat-Token"] = init.chatToken;
  }

  let res: Response;
  try {
    res = await fetch(path, {
      ...init,
      headers,
      cache: "no-store",
    });
  } catch {
    throw new ApiError(0, "Unable to reach the server. Check your connection and retry.");
  }

  if (!res.ok) {
    const text = await res.text();
    if (res.status === 401 && path.startsWith("/api/ops/") && path !== "/api/ops/auth/login") {
      clearOpsSession();
      if (typeof window !== "undefined") {
        window.dispatchEvent(new CustomEvent(OPS_AUTH_EXPIRED_EVENT));
      }
    }
    throw new ApiError(res.status, parseApiErrorMessage(res.status, text));
  }
  return res.json() as Promise<T>;
}

export const api = {
  login: async (email: string, password: string) => {
    const res = await apiFetch<{
      access_token: string;
      token_type: string;
      expires_in: number;
      user: OpsUser;
    }>("/api/ops/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
      skipAuthHeader: true,
    });
    setOpsSession(res.access_token, res.user);
    return res;
  },

  getMe: () => apiFetch<OpsUser>("/api/ops/auth/me"),

  logout: async () => {
    const token = getOpsToken();
    clearOpsSession();
    if (!token) return;
    try {
      await fetch("/api/ops/auth/logout", {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
      });
    } catch {
      // Best-effort server revocation
    }
  },

  getMetrics: () => apiFetch<OpsMetrics>("/api/ops/metrics"),

  getEvalReport: () => apiFetch<EvalReport>("/api/ops/eval-report"),

  listShipments: (params: Record<string, string>) => {
    const qs = new URLSearchParams(
      Object.entries(params).filter(([, v]) => v && v !== "all")
    ).toString();
    return apiFetch<{
      items: ShipmentSummary[];
      count: number;
      total_matching?: number;
      offset?: number;
      limit?: number;
    }>(`/api/ops/shipments${qs ? `?${qs}` : ""}`);
  },

  getShipmentDetail: async (awb: string) => {
    const res = await apiFetch<ShipmentDetail>(`/api/ops/shipments/${encodeURIComponent(awb)}`);
    if (res.conversation?.id && res.conversation?.chat_token) {
      saveChatToken(res.conversation.id, res.conversation.chat_token);
    }
    return res;
  },

  revealPhone: (awb: string) =>
    apiFetch<{ awb: string; customer_phone: string; phone_masked: boolean; revealed_by: string }>(
      `/api/ops/shipments/${encodeURIComponent(awb)}/reveal-phone`,
      { method: "POST" }
    ),

  syncNow: (maxPages = 1, autoStart = false) =>
    apiFetch<{ status: string; ingested: number; skipped?: number; started: number }>(
      "/api/ops/sync-now",
      {
        method: "POST",
        body: JSON.stringify({ max_pages: maxPages, auto_start_conversations: autoStart }),
      }
    ),

  toggleTakeover: (convId: string, mode: "ai" | "human") =>
    apiFetch<{ conversation_id: string; mode: "ai" | "human" }>(
      `/api/ops/conversations/${convId}/takeover`,
      { method: "POST", body: JSON.stringify({ mode }) }
    ),

  sendHumanReply: (convId: string, text: string) =>
    apiFetch<ChatMessage>(`/api/ops/conversations/${convId}/reply`, {
      method: "POST",
      body: JSON.stringify({ text }),
    }),

  undoOptOut: (convId: string, reason: string) =>
    apiFetch<{ conversation_id: string; opted_out: boolean; status: string }>(
      `/api/ops/conversations/${convId}/undo-opt-out`,
      { method: "POST", body: JSON.stringify({ reason }) }
    ),

  sendReminder: (convId: string) =>
    apiFetch<{ sent: boolean; messages: { text: string }[] }>(
      `/api/ops/conversations/${convId}/remind`,
      { method: "POST" }
    ),

  triggerVoiceCall: (convId: string) =>
    apiFetch<VoiceCallResponse & { simulated?: boolean }>(
      `/api/ops/conversations/${convId}/voice-call`,
      { method: "POST" }
    ),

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

  createSandboxNdrChat: async (reasonCode: string, language: string, customerName: string) => {
    const res = await apiFetch<{
      awb: string;
      conversation_id: string;
      chat_token: string;
      messages: { text: string }[];
    }>("/api/chat/sandbox-ndr", {
      method: "POST",
      body: JSON.stringify({
        reason_code: reasonCode,
        language,
        customer_name: customerName,
      }),
    });
    if (res.conversation_id && res.chat_token) {
      saveChatToken(res.conversation_id, res.chat_token);
    }
    return res;
  },

  startChatForAwb: async (awb: string) => {
    const res = await apiFetch<{
      awb: string;
      conversation_id: string;
      chat_token?: string;
      resumed: boolean;
    }>(`/api/chat/start/${encodeURIComponent(awb)}`, { method: "POST" });
    if (res.conversation_id && res.chat_token) {
      saveChatToken(res.conversation_id, res.chat_token);
    }
    return res;
  },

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
    }>(`/api/chat/${convId}`, { chatToken: getChatToken(convId) }),

  sendCustomerMessage: (convId: string, text: string) =>
    apiFetch<{ messages: { text: string }[] }>(`/api/chat/${convId}/messages`, {
      method: "POST",
      body: JSON.stringify({ text }),
      chatToken: getChatToken(convId),
    }),
};
