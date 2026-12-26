import {
  ChatMessage,
  formatISODateShort,
  formatISTTime,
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
