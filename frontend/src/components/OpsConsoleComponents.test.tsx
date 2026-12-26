// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import OpsLoginGate from "./OpsLoginGate";
import OpsQueuePane from "./ops/OpsQueuePane";
import OpsDetailPanel from "./ops/OpsDetailPanel";
import type { ShipmentDetail } from "@/lib/api";

afterEach(() => {
  cleanup();
});

const sampleDetail: ShipmentDetail = {
  shipment: {
    id: "s1",
    awb: "DLV-UI-1",
    ndr_id: "NDR-1",
    brand: "Wakefit",
    reason_code: "COD_NOT_READY",
    courier_remark: "Cash not ready",
    attempt_no: 1,
    attempted_at: "2026-12-26T08:00:00Z",
    payment_mode: "COD",
    cod_amount: 599,
    customer_name: "Asha",
    customer_phone: "******3210",
    phone_masked: true,
    address: { line1: "12 MG Road", city: "Pune", pincode: "411021" },
    items: [{ name: "Pillow" }],
    resolution_status: "opted_out",
    final_action: "opt_out",
  },
  brand_config: {
    tone: "warm_friendly",
    allowed_actions: ["reattempt", "address_update", "prepaid", "rto"],
    supported_languages: ["en", "hinglish"],
    support_contact: "support@wakefit.co",
    auto_outreach_enabled: false,
  },
  conversation: {
    id: "c1",
    status: "opted_out",
    mode: "ai",
    detected_language: "en",
    opted_out: true,
    reminder_sent_at: null,
    pending_action: null,
    resolved_at: null,
  },
  messages: [],
  timeline: [],
  tms_outbox: [
    {
      idempotency_key: "key-superseded",
      action_type: "reattempt",
      endpoint: "/v1/shipments/DLV-UI-1/reattempt",
      status: "superseded",
      attempts: 1,
      last_http_status: 503,
      created_at: "2026-12-26T08:10:00Z",
    },
    {
      idempotency_key: "key-rejected",
      action_type: "address_update",
      endpoint: "/v1/shipments/DLV-UI-1/address",
      status: "rejected",
      attempts: 1,
      last_http_status: 409,
      created_at: "2026-12-26T08:12:00Z",
    },
  ],
};

describe("Ops UI component regression suite", () => {
  it("renders OpsLoginGate without demo credential autofill (AUD-01)", () => {
    const onOpenSim = vi.fn();
    render(<OpsLoginGate onSuccess={vi.fn()} onOpenSimulator={onOpenSim} />);
    expect(screen.queryByText(/demo/i)).toBeNull();
    expect(screen.getByRole("button", { name: /Sign In to Ops Console/i })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Customer Simulator/i }));
    expect(onOpenSim).toHaveBeenCalledTimes(1);
  });

  it("renders queue loading skeletons and accessible toolbar labels (AUD-29, AUD-34)", () => {
    render(
      <OpsQueuePane
        metrics={null}
        uncontactedCount={0}
        shipments={[]}
        totalMatching={0}
        initialLoading={true}
        loadingMore={false}
        queueError={null}
        selectedAwb={null}
        search=""
        onSearchChange={vi.fn()}
        filterOpen={false}
        onToggleFilterOpen={vi.fn()}
        onCloseFilter={vi.fn()}
        filterPopoverRef={{ current: null }}
        activeFilterCount={0}
        contactFilter="all"
        onContactFilterChange={vi.fn()}
        statusFilter="all"
        onStatusFilterChange={vi.fn()}
        reasonFilter="all"
        onReasonFilterChange={vi.fn()}
        langFilter="all"
        onLangFilterChange={vi.fn()}
        onResetFilters={vi.fn()}
        syncing={false}
        lastSyncedAt={null}
        onSyncNow={vi.fn()}
        onSelectShipment={vi.fn()}
        onLoadMore={vi.fn()}
      />
    );
    expect(screen.getByLabelText("Loading shipment queue")).toBeTruthy();
    expect(screen.getByLabelText("Filter shipment queue")).toBeTruthy();
    expect(screen.getByLabelText("Sync latest NDRs from TMS")).toBeTruthy();
  });

  it("locks delivery actions when opted out and renders superseded/rejected outbox pills (AUD-15, AUD-37)", () => {
    const { rerender } = render(
      <OpsDetailPanel
        detail={sampleDetail}
        showDetailSkeleton={false}
        rightTab="action"
        onChangeRightTab={vi.fn()}
        revealedPhones={{}}
        revealingPhone={false}
        onRevealPhone={vi.fn()}
        onHidePhone={vi.fn()}
        isOptedOut={true}
        manualAction="reattempt"
        onSelectManualAction={vi.fn()}
        manualDate="2026-12-28"
        onManualDateChange={vi.fn()}
        manualSlot="evening"
        onManualSlotChange={vi.fn()}
        manualLine1=""
        onManualLine1Change={vi.fn()}
        manualLandmark=""
        onManualLandmarkChange={vi.fn()}
        manualPincode=""
        onManualPincodeChange={vi.fn()}
        manualError={null}
        confirmRtoArmed={false}
        manualSubmitting={false}
        dateBounds={{ min: "2026-12-26", max: "2026-12-29" }}
        availableSlotsForManualDate={["evening"]}
        onSubmitManualAction={vi.fn()}
      />
    );
    const reattemptBtn = screen.getAllByRole("button", { name: "Schedule Re-attempt" })[0] as HTMLButtonElement;
    const rtoBtn = screen.getByRole("button", { name: "Confirm Return (RTO)" }) as HTMLButtonElement;
    expect(reattemptBtn.disabled).toBe(true);
    expect(rtoBtn.disabled).toBe(false);

    rerender(
      <OpsDetailPanel
        detail={sampleDetail}
        showDetailSkeleton={false}
        rightTab="outbox"
        onChangeRightTab={vi.fn()}
        revealedPhones={{}}
        revealingPhone={false}
        onRevealPhone={vi.fn()}
        onHidePhone={vi.fn()}
        isOptedOut={true}
        manualAction="reattempt"
        onSelectManualAction={vi.fn()}
        manualDate="2026-12-28"
        onManualDateChange={vi.fn()}
        manualSlot="evening"
        onManualSlotChange={vi.fn()}
        manualLine1=""
        onManualLine1Change={vi.fn()}
        manualLandmark=""
        onManualLandmarkChange={vi.fn()}
        manualPincode=""
        onManualPincodeChange={vi.fn()}
        manualError={null}
        confirmRtoArmed={false}
        manualSubmitting={false}
        dateBounds={{ min: "2026-12-26", max: "2026-12-29" }}
        availableSlotsForManualDate={["evening"]}
        onSubmitManualAction={vi.fn()}
      />
    );
    expect(screen.getByText(/superseded\s*·\s*1\s*try/i)).toBeTruthy();
    expect(screen.getByText(/rejected\s*·\s*1\s*try/i)).toBeTruthy();
  });
});
