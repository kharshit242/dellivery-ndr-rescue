import type { OpsUser } from "./apiTypes";

const OPS_USER_KEY = "dellivery_ops_user";
const OPS_LEGACY_TOKEN_KEY = "dellivery_ops_token";
const CHAT_TOKENS_KEY = "dellivery_chat_tokens";
const SIM_SESSION_KEY = "dellivery_sim_session";
const MAX_CHAT_TOKENS = 25;

export const OPS_AUTH_EXPIRED_EVENT = "dellivery:ops-auth-expired";

// Ops auth tokens are stored in HttpOnly; SameSite=Lax cookies set by the backend (AUD-01).
// Non-sensitive user display metadata only is cached in sessionStorage for faster paint.
export function getOpsToken(): string | null {
  return null;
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

export function setOpsSession(_token: string, user: OpsUser): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.removeItem(OPS_LEGACY_TOKEN_KEY);
    window.sessionStorage.setItem(OPS_USER_KEY, JSON.stringify(user));
  } catch {}
}

export function clearOpsSession(): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.removeItem(OPS_LEGACY_TOKEN_KEY);
    window.sessionStorage.removeItem(OPS_USER_KEY);
    window.sessionStorage.removeItem(CHAT_TOKENS_KEY);
    window.sessionStorage.removeItem(SIM_SESSION_KEY);
  } catch {}
}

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
