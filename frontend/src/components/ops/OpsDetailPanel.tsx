"use client";

import { AlertTriangle, Eye, Lock, ShieldCheck } from "lucide-react";
import {
  DeliverySlot,
  formatActionLabel,
  formatISTTime,
  formatReason,
  formatTone,
  getAvailableIstSlotsForDate,
  humanizeTimelineEvent,
  ShipmentDetail,
} from "@/lib/api";
import type { ManualActionType, RightPanelTab } from "./useOpsConsole";

const DOT_COLORS = {
  emerald: "bg-[#10B981]",
  amber: "bg-[#F59E0B]",
  rose: "bg-[#F43F5E]",
  sky: "bg-[#38BDF8]",
  violet: "bg-[#14B8A6]",
};

function getTimelineDotColor(
  eventType: string,
  tone: keyof typeof DOT_COLORS
): string {
  if (eventType === "outbound_sent" || eventType === "ai_resumed" || eventType === "voice_call_simulated" || eventType === "voice_call_initiated") {
    return "bg-[#14B8A6]";
  }
  if (eventType === "ndr_ingested") {
    return "bg-[#38BDF8]";
  }
  if (eventType === "escalated_no_reply" || eventType === "reminder_sent") {
    return "bg-[#F59E0B]";
  }
  return DOT_COLORS[tone];
}

interface Props {
  detail: ShipmentDetail | null;
  showDetailSkeleton: boolean;
  rightTab: RightPanelTab;
  onChangeRightTab: (tab: RightPanelTab) => void;
  revealedPhones: Record<string, string>;
  revealingPhone: boolean;
  onRevealPhone: (awb: string) => void;
  onHidePhone: (awb: string) => void;
  isOptedOut: boolean;
  manualAction: ManualActionType;
  onSelectManualAction: (act: ManualActionType) => void;
  manualDate: string;
  onManualDateChange: (v: string) => void;
  manualSlot: DeliverySlot;
  onManualSlotChange: (v: DeliverySlot) => void;
  manualLine1: string;
  onManualLine1Change: (v: string) => void;
  manualLandmark: string;
  onManualLandmarkChange: (v: string) => void;
  manualPincode: string;
  onManualPincodeChange: (v: string) => void;
  manualError: string | null;
  confirmRtoArmed: boolean;
  manualSubmitting: boolean;
  dateBounds: { min: string; max: string };
  availableSlotsForManualDate: DeliverySlot[];
  onSubmitManualAction: () => void;
}

export default function OpsDetailPanel({
  detail,
  showDetailSkeleton,
  rightTab,
  onChangeRightTab,
  revealedPhones,
  revealingPhone,
  onRevealPhone,
  onHidePhone,
  isOptedOut,
  manualAction,
  onSelectManualAction,
  manualDate,
  onManualDateChange,
  manualSlot,
  onManualSlotChange,
  manualLine1,
  onManualLine1Change,
  manualLandmark,
  onManualLandmarkChange,
  manualPincode,
  onManualPincodeChange,
  manualError,
  confirmRtoArmed,
  manualSubmitting,
  dateBounds,
  availableSlotsForManualDate,
  onSubmitManualAction,
}: Props) {
  const manualCtaText: Record<ManualActionType, string> = {
    reattempt: "Schedule Re-attempt",
    address_update: "Update Address",
    prepaid: "Switch to Prepaid",
    rto: confirmRtoArmed ? "Click Again to Confirm RTO" : "Confirm Return (RTO)",
  };

  return (
    <aside className="flex flex-col border-t border-[#27272A] lg:w-[320px] lg:shrink-0 lg:border-t-0 lg:border-l lg:border-[#27272A] bg-[#09090B] min-h-[380px] lg:min-h-0">
      {!detail ? (
        showDetailSkeleton ? (
          <div aria-busy="true" aria-label="Loading shipment details" className="flex flex-1 flex-col animate-pulse">
            <div className="grid grid-cols-4 gap-2 border-b border-[#27272A] p-2.5">
              {[1, 2, 3, 4].map((n) => (
                <div key={n} className="h-4 rounded bg-[#18181B]" />
              ))}
            </div>
            <div className="flex-1 p-3.5 space-y-3.5">
              {[1, 2, 3, 4].map((n) => (
                <div key={n} className="space-y-1.5">
                  <div className="h-3 w-32 rounded bg-[#27272A]" />
                  <div className="h-2.5 w-full rounded bg-[#18181B]" />
                </div>
              ))}
            </div>
          </div>
        ) : (
          <div className="flex flex-1 items-center justify-center p-6 text-xs text-[#A1A1AA]">
            Select a shipment to inspect details.
          </div>
        )
      ) : (
        <>
          <div role="tablist" aria-label="Shipment inspection panels" className="shrink-0 grid grid-cols-4 border-b border-[#27272A] bg-[#09090B] px-1">
            <RightTabButton
              active={rightTab === "timeline"}
              onClick={() => onChangeRightTab("timeline")}
              label="Timeline"
              count={detail.timeline.length}
            />
            <RightTabButton
              active={rightTab === "details"}
              onClick={() => onChangeRightTab("details")}
              label="Details"
            />
            <RightTabButton
              active={rightTab === "action"}
              onClick={() => onChangeRightTab("action")}
              label="Action"
            />
            <RightTabButton
              active={rightTab === "outbox"}
              onClick={() => onChangeRightTab("outbox")}
              label="Outbox"
              count={detail.tms_outbox.length}
            />
          </div>

          {rightTab === "timeline" && (
            <div className="flex-1 min-h-0 overflow-y-auto p-3.5 text-xs">
              <ol className="relative ml-2 border-l border-[#27272A] space-y-3.5">
                {[...detail.timeline].reverse().map((ev) => {
                  const h = humanizeTimelineEvent(ev);
                  return (
                    <li key={ev.id} className="ml-4">
                      <span
                        className={`absolute -left-1.5 mt-1 h-2.5 w-2.5 rounded-full ring-2 ring-[#09090B] ${getTimelineDotColor(
                          ev.event_type,
                          h.tone
                        )}`}
                      />
                      <div className="flex items-baseline justify-between gap-2">
                        <span className="font-semibold text-[#FAFAFA]">{h.title}</span>
                        <span className="shrink-0 text-[10px] text-[#A1A1AA] tabular-nums">
                          {formatISTTime(ev.created_at)}
                        </span>
                      </div>
                      <p className="mt-0.5 text-[11px] leading-snug text-[#A1A1AA]">
                        {h.summary}
                      </p>
                    </li>
                  );
                })}
              </ol>
            </div>
          )}

          {rightTab === "details" && (
            <div className="flex-1 min-h-0 overflow-y-auto p-3.5 text-xs space-y-3.5">
              <div className="flex items-center justify-between gap-2">
                <span
                  tabIndex={0}
                  aria-label="Masked before LLM: prompts and logs replace phone, name, and address units with redacted tokens"
                  title="Ops sees full details here; LLM prompts & logs replace phone, name, and address units with tokens like [REDACTED_PHONE] and [UNIT_1]."
                  className="inline-flex items-center gap-1 rounded-full border border-[rgba(16,185,129,0.25)] bg-[rgba(16,185,129,0.12)] px-2 py-0.5 text-[10px] font-medium text-[#34D399] cursor-help focus:outline-none focus:ring-1 focus:ring-[#14B8A6]"
                >
                  <Lock className="h-2.5 w-2.5" /> Masked before LLM
                </span>
                <span className="rounded-full border border-[#27272A] bg-[#18181B] px-2 py-0.5 font-mono text-[11px] font-semibold text-[#FAFAFA] tabular-nums">
                  {detail.shipment.payment_mode} ₹{detail.shipment.cod_amount}
                </span>
              </div>

              <dl className="space-y-2.5 rounded-lg border border-[#27272A] bg-[#18181B] p-3 text-[11px]">
                <DetailRow label="Customer" value={detail.shipment.customer_name} />

                <div className="flex items-center justify-between gap-2">
                  <dt className="text-[#A1A1AA]">Phone</dt>
                  <dd className="flex items-center gap-1.5 font-mono text-[#F4F4F5] tabular-nums">
                    {(() => {
                      const rev = revealedPhones[detail.shipment.awb];
                      const isRevealed = Boolean(rev);
                      return (
                        <>
                          <span>{isRevealed ? rev : detail.shipment.customer_phone}</span>
                          {!isRevealed ? (
                            <button
                              type="button"
                              disabled={revealingPhone}
                              onClick={() => onRevealPhone(detail.shipment.awb)}
                              className="inline-flex items-center gap-1 rounded border border-[#27272A] bg-[#27272A] px-2 py-1 font-sans text-[10px] font-medium text-[#F4F4F5] hover:bg-[#3F3F46] disabled:opacity-50 transition min-h-[26px]"
                            >
                              <Eye className="h-3 w-3" /> {revealingPhone ? "…" : "Reveal"}
                            </button>
                          ) : (
                            <button
                              type="button"
                              onClick={() => onHidePhone(detail.shipment.awb)}
                              className="inline-flex items-center rounded border border-[#27272A] bg-[#18181B] px-2 py-1 font-sans text-[10px] font-medium text-[#A1A1AA] hover:text-[#FAFAFA] transition min-h-[26px]"
                            >
                              Hide
                            </button>
                          )}
                        </>
                      );
                    })()}
                  </dd>
                </div>

                <DetailRow label="Item" value={detail.shipment.items?.[0]?.name || "Order item"} />
                <DetailRow
                  label="Attempt"
                  value={`#${detail.shipment.attempt_no}`}
                  valueClass="text-[#FAFAFA] font-semibold tabular-nums"
                />
                <DetailRow label="Reason" value={formatReason(detail.shipment.reason_code)} />

                <div className="border-t border-[#1F1F23] pt-2">
                  <dt className="text-[#A1A1AA] mb-0.5">Courier Remark</dt>
                  <dd className="text-[#F4F4F5] leading-relaxed">
                    {detail.shipment.courier_remark || "—"}
                  </dd>
                </div>

                <div className="border-t border-[#1F1F23] pt-2">
                  <dt className="text-[#A1A1AA] mb-0.5">Address</dt>
                  <dd className="text-[#F4F4F5] leading-relaxed">
                    {detail.shipment.address.line1}, {detail.shipment.address.city} -{" "}
                    <span className="tabular-nums">{detail.shipment.address.pincode}</span>
                  </dd>
                </div>
              </dl>

              {detail.brand_config && (
                <div className="rounded-lg border border-[#27272A] bg-[#18181B] p-3 space-y-2">
                  <div className="text-[11px] text-[#A1A1AA]">
                    Brand Tone:{" "}
                    <strong className="font-semibold text-[#FAFAFA]">
                      {formatTone(detail.brand_config.tone)}
                    </strong>
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    {detail.brand_config.allowed_actions.map((a) => (
                      <span
                        key={a}
                        className="whitespace-nowrap rounded border border-[#27272A] bg-[#09090B] px-1.5 py-0.5 text-[10px] font-medium text-[#A1A1AA]"
                      >
                        {formatActionLabel(a)}
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}

          {rightTab === "action" && (
            <div className="flex-1 min-h-0 overflow-y-auto p-3.5 text-xs space-y-3">
              {isOptedOut && (
                <div
                  role="note"
                  className="rounded-md border border-[rgba(245,158,11,0.3)] bg-[rgba(245,158,11,0.1)] p-2.5 text-[11px] text-[#FBBF24]"
                >
                  Customer opted out (STOP). Delivery actions are locked — only RTO is permitted unless opt-out is reversed via the menu.
                </div>
              )}

              <div className="grid grid-cols-2 gap-1.5">
                {(
                  [
                    ["reattempt", "Schedule Re-attempt"],
                    ["address_update", "Update Address"],
                    ["prepaid", "Switch to Prepaid"],
                    ["rto", "Confirm Return (RTO)"],
                  ] as const
                ).map(([act, label]) => {
                  const blockedByOptOut = isOptedOut && act !== "rto";
                  return (
                    <button
                      type="button"
                      key={act}
                      disabled={blockedByOptOut}
                      onClick={() => onSelectManualAction(act)}
                      className={`rounded-md border px-2 py-1.5 text-[11px] font-medium transition min-h-[30px] disabled:cursor-not-allowed disabled:opacity-40 ${
                        manualAction === act && !blockedByOptOut
                          ? act === "rto"
                            ? "border-[rgba(244,63,94,0.25)] bg-[rgba(244,63,94,0.12)] text-[#FB7185]"
                            : "border-[rgba(20,184,166,0.28)] bg-[rgba(20,184,166,0.12)] text-[#2DD4BF]"
                          : "border-[#27272A] bg-[#18181B] text-[#A1A1AA] hover:bg-[#27272A] hover:text-[#FAFAFA]"
                      }`}
                    >
                      {label}
                    </button>
                  );
                })}
              </div>

              {!isOptedOut && manualAction === "reattempt" && (
                <div className="space-y-2">
                  <div className="flex gap-2">
                    <input
                      type="date"
                      aria-label="Re-attempt delivery date"
                      min={dateBounds.min}
                      max={dateBounds.max}
                      value={manualDate}
                      onChange={(e) => {
                        const nextDate = e.target.value;
                        onManualDateChange(nextDate);
                        const open = getAvailableIstSlotsForDate(nextDate);
                        if (open.length > 0 && !open.includes(manualSlot)) {
                          onManualSlotChange(open[0]);
                        }
                      }}
                      className="flex-1 rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1.5 text-[#FAFAFA] tabular-nums focus:border-[#14B8A6] focus:outline-none"
                    />
                    <select
                      aria-label="Re-attempt delivery time slot"
                      value={manualSlot}
                      onChange={(e) => onManualSlotChange(e.target.value as DeliverySlot)}
                      className="rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1.5 text-[#FAFAFA] focus:border-[#14B8A6] focus:outline-none"
                    >
                      {(["morning", "afternoon", "evening"] as const).map((slot) => {
                        const passed = !availableSlotsForManualDate.includes(slot);
                        const label = slot[0].toUpperCase() + slot.slice(1);
                        return (
                          <option key={slot} value={slot} disabled={passed}>
                            {passed ? `${label} (Passed)` : label}
                          </option>
                        );
                      })}
                    </select>
                  </div>
                  {availableSlotsForManualDate.length === 0 ? (
                    <p role="note" className="text-[11px] text-[#FBBF24]">
                      All delivery slots for this date have closed. Pick tomorrow or a later Mon–Sat date.
                    </p>
                  ) : (
                    <p className="text-[11px] text-[#A1A1AA]">
                      Today to +3 days IST, Mon–Sat only (Sundays &amp; passed same-day slots are blocked).
                    </p>
                  )}
                </div>
              )}

              {!isOptedOut && manualAction === "address_update" && (
                <div className="space-y-2">
                  <input
                    value={manualLine1}
                    onChange={(e) => onManualLine1Change(e.target.value)}
                    aria-label="House number and street address"
                    placeholder="Flat / House No., Building, Street…"
                    className="w-full rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1.5 text-[#FAFAFA] placeholder:text-[#A1A1AA] focus:border-[#14B8A6] focus:outline-none"
                  />
                  <div className="flex gap-2">
                    <input
                      value={manualLandmark}
                      onChange={(e) => onManualLandmarkChange(e.target.value)}
                      aria-label="Nearby landmark"
                      placeholder="Nearby landmark"
                      className="flex-1 rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1.5 text-[#FAFAFA] placeholder:text-[#A1A1AA] focus:border-[#14B8A6] focus:outline-none"
                    />
                    <input
                      value={manualPincode}
                      onChange={(e) => onManualPincodeChange(e.target.value)}
                      aria-label="6-digit pincode"
                      maxLength={6}
                      placeholder="6-digit pin"
                      className="w-24 rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1.5 text-[#FAFAFA] placeholder:text-[#A1A1AA] tabular-nums focus:border-[#14B8A6] focus:outline-none"
                    />
                  </div>
                  <p className="text-[11px] text-[#A1A1AA]">
                    Verified against live TMS pincode serviceability before saving.
                  </p>
                </div>
              )}

              {!isOptedOut && manualAction === "prepaid" && (
                <p className="rounded-md border border-[#27272A] bg-[#18181B] p-2.5 text-[11px] text-[#A1A1AA]">
                  Converts this ₹{detail.shipment.cod_amount} COD order to Prepaid and triggers an online payment link in TMS.
                </p>
              )}

              {manualAction === "rto" && (
                <div className="flex items-start gap-2 rounded-md border border-[rgba(244,63,94,0.25)] bg-[rgba(244,63,94,0.12)] p-2.5 text-[11px] text-[#FB7185]">
                  <AlertTriangle className="h-4 w-4 shrink-0 text-[#F43F5E] mt-0.5" />
                  <span>
                    Returning to origin cancels delivery and incurs ₹150–₹200 return freight. Click twice to confirm.
                  </span>
                </div>
              )}

              {manualError && (
                <div
                  role="alert"
                  className="rounded-md border border-[rgba(244,63,94,0.35)] bg-[rgba(244,63,94,0.12)] px-2.5 py-2 text-[11px] text-[#FDA4AF]"
                >
                  {manualError}
                </div>
              )}

              <button
                type="button"
                onClick={onSubmitManualAction}
                disabled={
                  manualSubmitting ||
                  (isOptedOut && manualAction !== "rto") ||
                  (manualAction === "reattempt" && availableSlotsForManualDate.length === 0)
                }
                className={`w-full rounded-md py-2 font-semibold transition disabled:opacity-50 ${
                  manualAction === "rto"
                    ? "bg-[#BE123C] text-[#FAFAFA] hover:bg-[#9F1239]"
                    : "bg-[#FAFAFA] text-[#09090B] hover:bg-[#E4E4E7]"
                }`}
              >
                {manualSubmitting ? "Updating TMS…" : manualCtaText[manualAction]}
              </button>

              <div className="flex items-center justify-center gap-1 text-[10px] text-[#A1A1AA]">
                <ShieldCheck className="h-3 w-3 text-[#10B981]" />
                Protected by Idempotency-Key
              </div>
            </div>
          )}

          {rightTab === "outbox" && (
            <div className="flex-1 min-h-0 overflow-y-auto p-3.5 text-xs space-y-2">
              {detail.tms_outbox.length === 0 ? (
                <div className="py-10 text-center text-[#A1A1AA]">
                  No TMS write-backs recorded for this shipment yet.
                </div>
              ) : (
                [...detail.tms_outbox].reverse().map((o) => (
                  <div
                    key={o.idempotency_key}
                    className="rounded-lg border border-[#27272A] bg-[#18181B] p-2.5 space-y-1"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-[#FAFAFA]">
                        {formatActionLabel(o.action_type)}
                      </span>
                      <span
                        className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tabular-nums ${
                          o.status === "succeeded"
                            ? "border-[rgba(16,185,129,0.25)] bg-[rgba(16,185,129,0.12)] text-[#34D399]"
                            : o.status === "pending"
                            ? "border-[rgba(56,189,248,0.25)] bg-[rgba(56,189,248,0.12)] text-[#38BDF8]"
                            : o.status === "superseded"
                            ? "border-[#3F3F46] bg-[#27272A]/60 text-[#A1A1AA]"
                            : o.status === "rejected"
                            ? "border-[rgba(245,158,11,0.3)] bg-[rgba(245,158,11,0.12)] text-[#FBBF24]"
                            : "border-[rgba(244,63,94,0.25)] bg-[rgba(244,63,94,0.12)] text-[#FB7185]"
                        }`}
                      >
                        {o.status} · {o.attempts} try
                      </span>
                    </div>
                    <div className="truncate font-mono text-[10px] text-[#A1A1AA]">
                      {o.idempotency_key}
                    </div>
                    <div className="flex items-center justify-between text-[10px] text-[#A1A1AA] tabular-nums">
                      <span>HTTP {o.last_http_status ?? "—"}</span>
                      <span>{formatISTTime(o.created_at)}</span>
                    </div>
                  </div>
                ))
              )}
            </div>
          )}
        </>
      )}
    </aside>
  );
}

function RightTabButton({
  active,
  onClick,
  label,
  count,
}: {
  active: boolean;
  onClick: () => void;
  label: string;
  count?: number;
}) {
  return (
    <button
      type="button"
      role="tab"
      aria-selected={active}
      onClick={onClick}
      className={`inline-flex items-center justify-center gap-1 border-b-2 px-1.5 py-2.5 text-[11px] font-medium transition whitespace-nowrap ${
        active
          ? "border-[#14B8A6] text-[#FAFAFA]"
          : "border-transparent text-[#A1A1AA] hover:text-[#FAFAFA]"
      }`}
    >
      <span>{label}</span>
      {count !== undefined && (
        <span
          className={`rounded border px-1 text-[9px] tabular-nums ${
            active
              ? "border-[#3F3F46] bg-[#18181B] text-[#FAFAFA]"
              : "border-[#27272A] bg-[#18181B] text-[#A1A1AA]"
          }`}
        >
          {count}
        </span>
      )}
    </button>
  );
}

function DetailRow({
  label,
  value,
  valueClass = "text-[#F4F4F5]",
}: {
  label: string;
  value: string;
  valueClass?: string;
}) {
  return (
    <div className="flex items-center justify-between gap-2">
      <dt className="text-[#A1A1AA]">{label}</dt>
      <dd className={`text-right truncate ${valueClass}`}>{value}</dd>
    </div>
  );
}
