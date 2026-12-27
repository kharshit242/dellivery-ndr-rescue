import type {
  BrandConfigItem,
  ChatMessage,
  EvalReport,
  OpsMetrics,
  OpsUser,
  ShipmentDetail,
  ShipmentSummary,
  VoiceCallResponse,
} from "./apiTypes";
import {
  ApiError,
  clearOpsSession,
  getChatToken,
  OPS_AUTH_EXPIRED_EVENT,
  parseApiErrorMessage,
  saveChatToken,
  setOpsSession,
} from "./session";

export * from "./apiTypes";
export * from "./formatters";
export * from "./session";

async function apiFetch<T>(
  path: string,
  init?: RequestInit & { chatToken?: string | null }
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    "X-Requested-With": "fetch",
    ...((init?.headers as Record<string, string>) || {}),
  };
  if (init?.chatToken) {
    headers["X-Chat-Token"] = init.chatToken;
  }

  let res: Response;
  try {
    res = await fetch(path, {
      ...init,
      headers,
      credentials: "same-origin",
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
    });
    setOpsSession(res.access_token, res.user);
    return res;
  },

  getMe: () => apiFetch<OpsUser>("/api/ops/auth/me"),

  logout: async () => {
    try {
      await fetch("/api/ops/auth/logout", {
        method: "POST",
        credentials: "same-origin",
        headers: { "X-Requested-With": "fetch" },
      });
    } catch {
      // Best-effort server revocation
    } finally {
      clearOpsSession();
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

  getShipmentDetail: async (ref: string, includeEval = false) => {
    const qs = includeEval ? "?include_eval=true" : "";
    const res = await apiFetch<ShipmentDetail>(`/api/ops/shipments/${encodeURIComponent(ref)}${qs}`);
    if (res.conversation?.id && res.conversation?.chat_token) {
      saveChatToken(res.conversation.id, res.conversation.chat_token);
    }
    return res;
  },

  revealPhone: (ref: string) =>
    apiFetch<{ awb: string; customer_phone: string; phone_masked: boolean; revealed_by: string }>(
      `/api/ops/shipments/${encodeURIComponent(ref)}/reveal-phone`,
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

  manualTmsAction: (ref: string, payload: Record<string, unknown>) =>
    apiFetch<{ status: string; action: string; idempotency_key: string }>(
      `/api/ops/shipments/${encodeURIComponent(ref)}/manual-action`,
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

  startChatForAwb: async (ref: string) => {
    const res = await apiFetch<{
      awb: string;
      conversation_id: string;
      chat_token?: string;
      resumed: boolean;
    }>(`/api/chat/start/${encodeURIComponent(ref)}`, { method: "POST" });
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
