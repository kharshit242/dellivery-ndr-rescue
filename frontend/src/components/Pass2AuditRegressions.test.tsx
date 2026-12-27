// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { NextRequest } from "next/server";
import {
  api,
  clearOpsSession,
  getChatToken,
  getSimulatorSession,
  saveChatToken,
  saveSimulatorSession,
  setOpsSession,
} from "@/lib/api";
import { config as proxyConfig, proxy } from "@/proxy";
import OpsConsole from "./OpsConsole";
import OpsChatPane from "./ops/OpsChatPane";
import BrandConfigsTab from "./BrandConfigsTab";
import AnalyticsView from "./AnalyticsView";
import type { OpsMetrics, ShipmentDetail, ShipmentSummary } from "@/lib/api";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.sessionStorage.clear();
});

const mkSummary = (id: string, awb: string, name: string): ShipmentSummary => ({
  id,
  awb,
  ndr_id: `NDR-${awb}`,
  brand: "Wakefit",
  reason_code: "ADDRESS_ISSUE",
  courier_remark: "Incomplete address",
  attempt_no: 1,
  payment_mode: "COD",
  cod_amount: 599,
  customer_name: name,
  customer_phone_masked: "******3210",
  city: "Pune",
  pincode: "411021",
  resolution_status: "active",
  final_action: null,
  language: "en",
  is_contacted: true,
  conversation_id: `conv-${awb}`,
  conversation_status: "active",
  conversation_mode: "ai",
  opted_out: false,
  updated_at: "2026-12-26T10:00:00Z",
});

const mkDetail = (id: string, awb: string, name: string): ShipmentDetail => ({
  shipment: {
    id,
    awb,
    ndr_id: `NDR-${awb}`,
    brand: "Wakefit",
    reason_code: "ADDRESS_ISSUE",
    courier_remark: "Incomplete address",
    attempt_no: 1,
    attempted_at: "2026-12-26T08:00:00Z",
    payment_mode: "COD",
    cod_amount: 599,
    customer_name: name,
    customer_phone: "******3210",
    phone_masked: true,
    address: { line1: "12 MG Road", city: "Pune", pincode: "411021" },
    items: [{ name: "Pillow" }],
    resolution_status: "active",
    final_action: null,
  },
  brand_config: null,
  conversation: {
    id: `conv-${awb}`,
    status: "active",
    mode: "ai",
    detected_language: "en",
    opted_out: false,
    reminder_sent_at: null,
    pending_action: null,
    resolved_at: null,
  },
  messages: [
    {
      id: `m-${awb}`,
      sender: "agent",
      text: `Hello ${name}`,
      created_at: "2026-12-26T09:00:00Z",
    },
  ],
  timeline: [],
  tms_outbox: [],
});

const sampleMetrics: OpsMetrics = {
  total_shipments: 2,
  contacted: 2,
  uncontacted: 0,
  in_progress: 2,
  resolved: 0,
  rescued: 0,
  delivered: null,
  delivered_tracking_available: false,
  rto: 0,
  escalated: 0,
  opted_out: 0,
  rescued_pct: 0,
  rescue_rate_incl_escalated_pct: 0,
  median_time_to_resolve_mins: 0,
  estimated_rto_savings_inr: 0,
  llm_total_cost_inr: 0,
  whatsapp_est_cost_inr: 0.24,
  cost_per_rescued_inr: 0,
  llm_cost_per_rescued_inr: 0,
  total_llm_tokens: 0,
  by_reason_code: { ADDRESS_ISSUE: 2 },
  by_status: { active: 2 },
};

describe("Pass 2 frontend audit regressions", () => {
  it("keeps raw Ops token out of sessionStorage and clears chat/sim tokens on sign-out (AUD-01)", () => {
    setOpsSession("ops-tok", { email: "test@dellivery.com", name: "NDR Desk Ops", role: "ops_admin" });
    expect(window.sessionStorage.getItem("dellivery_ops_token")).toBeNull();
    saveSimulatorSession("conv-1", "DLV-1");
    for (let i = 0; i < 30; i++) {
      saveChatToken(`conv-${i}`, `tok-${i}`);
    }
    expect(getChatToken("conv-0")).toBeNull();
    expect(getChatToken("conv-29")).toBe("tok-29");
    expect(getSimulatorSession()?.convId).toBe("conv-1");

    clearOpsSession();
    expect(getChatToken("conv-29")).toBeNull();
    expect(getSimulatorSession()).toBeNull();
  });

  it("resets chat draft, address fields, manualSlot, and stale detail on shipment switch (AUD-12)", async () => {
    vi.spyOn(api, "getMetrics").mockResolvedValue(sampleMetrics);
    vi.spyOn(api, "listShipments").mockResolvedValue({
      items: [mkSummary("id-1", "DLV-AAA", "Asha"), mkSummary("id-2", "DLV-BBB", "Vikram")],
      count: 2,
      total_matching: 2,
    });
    vi.spyOn(api, "getShipmentDetail").mockImplementation(async (ref) =>
      ref === "id-2" || ref === "DLV-BBB"
        ? mkDetail("id-2", "DLV-BBB", "Vikram")
        : mkDetail("id-1", "DLV-AAA", "Asha")
    );

    render(<OpsConsole opsRole="ops_admin" onOpenCustomerChat={vi.fn()} />);
    await screen.findByText("Hello Asha");

    // Enter draft reply + change manualSlot + fill address draft on DLV-AAA
    const replyInput = screen.getByLabelText("Type reply as Human Ops") as HTMLInputElement;
    fireEvent.change(replyInput, { target: { value: "Draft meant only for Asha" } });
    expect(replyInput.value).toBe("Draft meant only for Asha");

    fireEvent.click(screen.getByRole("tab", { name: "Action" }));
    const slotSelect = screen.getByLabelText("Re-attempt delivery time slot") as HTMLSelectElement;
    fireEvent.change(slotSelect, { target: { value: "morning" } });
    expect(slotSelect.value).toBe("morning");

    fireEvent.click(screen.getByRole("button", { name: "Update Address" }));
    const addrInput = screen.getByLabelText("House number and street address") as HTMLInputElement;
    fireEvent.change(addrInput, { target: { value: "Flat 99, Wrong Customer" } });
    expect(addrInput.value).toBe("Flat 99, Wrong Customer");

    // Switch to DLV-BBB -> all drafts must reset
    fireEvent.click(screen.getByRole("button", { name: /DLV-BBB/i }));
    await screen.findByText("Hello Vikram");

    expect((screen.getByLabelText("Type reply as Human Ops") as HTMLInputElement).value).toBe("");
    const resetSlot = screen.getByLabelText("Re-attempt delivery time slot") as HTMLSelectElement;
    expect(resetSlot.value).toBe("evening");
    fireEvent.click(screen.getByRole("button", { name: "Update Address" }));
    expect((screen.getByLabelText("House number and street address") as HTMLInputElement).value).toBe("");
  });

  it("enforces admin role gating in BrandConfigsTab and locks closed_abuse in OpsChatPane (AUD-01, AUD-15)", async () => {
    vi.spyOn(api, "listBrands").mockResolvedValue({
      items: [
        {
          brand_name: "Wakefit",
          tone: "warm_friendly",
          allowed_actions: ["reattempt"],
          supported_languages: ["en"],
          support_contact: "support@wakefit.co",
          auto_outreach_enabled: false,
        },
      ],
    });
    render(<BrandConfigsTab opsRole="ops_agent" />);
    await screen.findByText("Wakefit");
    expect((screen.getByRole("button", { name: /Save/i }) as HTMLButtonElement).disabled).toBe(true);
    cleanup();

    render(
      <OpsChatPane
        isAdmin={false}
        detail={mkDetail("id-1", "DLV-ABUSE", "Rohan")}
        showDetailSkeleton={false}
        chatStatusBadge={{ label: "Closed", cls: "", dot: "" }}
        pendingStateBanner={null}
        voiceCall={null}
        onDismissVoiceCall={vi.fn()}
        chatFeed={[]}
        chatScrollRef={{ current: null }}
        isEscalated={false}
        isOptedOut={false}
        isClosedAbuse={true}
        isResolved={false}
        isTerminalChat={true}
        reminderAlreadySent={false}
        voiceRecommended={false}
        moreMenuOpen={false}
        onToggleMoreMenu={vi.fn()}
        onCloseMoreMenu={vi.fn()}
        moreMenuRef={{ current: null }}
        chatInput=""
        onChatInputChange={vi.fn()}
        sendingReply={false}
        onStartOutreach={vi.fn()}
        onTakeoverToggle={vi.fn()}
        onVoiceCall={vi.fn()}
        onUndoOptOut={vi.fn()}
        onReminder={vi.fn()}
        onHumanReply={vi.fn()}
        onOpenCustomerChat={vi.fn()}
      />
    );
    expect(screen.getByText(/closed due to customer abuse/i)).toBeTruthy();
    expect((screen.getByRole("button", { name: /Voice Preview/i }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("clears stale evalReport on { available: false }, shows delivered N/A, and renders zero inline styles (AUD-36, AUD-44, AUD-45)", async () => {
    vi.spyOn(api, "getMetrics").mockResolvedValue({
      ...sampleMetrics,
      resolved: 4,
      rescued: 3,
      rescued_booked: 3,
      rto: 1,
      escalated: 1,
      rescued_pct: 75,
      rescue_rate_incl_escalated_pct: 60,
    });
    const evalSpy = vi
      .spyOn(api, "getEvalReport")
      .mockResolvedValueOnce({ total_conversations: 300, passed: 300, accuracy_pct: 100 })
      .mockResolvedValueOnce({ available: false });

    const { container } = render(<AnalyticsView onBackToOps={vi.fn()} />);
    await screen.findByText(/100% Accuracy \(300 \/ 300\)/i);
    expect(screen.getByText("60%")).toBeTruthy();
    expect(screen.getByText(/Delivered: N\/A \(mock TMS\)/i)).toBeTruthy();
    expect(container.querySelector("[style]")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Refresh/i }));
    await waitFor(() => expect(evalSpy).toHaveBeenCalledTimes(2));
    await screen.findByText(/Run eval\/run_eval\.py/i);
  });

  it("emits hardened CSP with object-src 'none' and boundary-safe matcher in src/proxy.ts (AUD-36)", () => {
    const req = new NextRequest("https://dellivery.example.com/");
    const res = proxy(req);
    const csp = res.headers.get("Content-Security-Policy") || "";
    expect(csp).toContain("default-src 'self'");
    expect(csp).toContain("object-src 'none'");
    expect(csp).toContain("frame-ancestors 'none'");

    const matcherSource = proxyConfig.matcher[0].source;
    expect(matcherSource).toContain("api(?:/|$)");
    expect(matcherSource).toContain("health(?:/|$)");
  });
});
