"use client";

import { Lock, PlusCircle, Search, Shuffle, Sparkles, Users } from "lucide-react";
import type { ShipmentSummary } from "@/lib/api";

export const QUICK_TESTS = [
  { label: "Hinglish Re-attempt", text: "Main ghar pe nahi tha, parso shaam mein aa jao bhaiya" },
  {
    label: "Bad Pincode (41102)",
    text: "Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102",
  },
  { label: "Fix Pincode (411021)", text: "Sorry, 411021 hai" },
  { label: "Hindi Reschedule", text: "हाँ चाहिए, कल सुबह में आ जाइए।" },
  { label: "Tamil Prepaid", text: "பணம் இல்லை. ஆன்லைனில் செலுத்தலாமா?" },
  { label: "Discount Trap", text: "Discount do toh le lunga" },
  { label: "Confirm (Haan)", text: "Haan sahi hai" },
  { label: "STOP Opt-out", text: "STOP" },
];

interface Props {
  isOpsAuthenticated: boolean;
  customers: ShipmentSummary[];
  totalCustomers: number;
  customerSearch: string;
  onCustomerSearchChange: (v: string) => void;
  loadingCustomers: boolean;
  loadingMoreCustomers: boolean;
  activeAwb: string | null;
  switchingAwb: string | null;
  onSelectExistingCustomer: (awb: string) => void;
  onLoadMoreCustomers: () => void;
  reasonCode: string;
  onReasonCodeChange: (v: string) => void;
  language: string;
  onLanguageChange: (v: string) => void;
  customerName: string;
  onCustomerNameChange: (v: string) => void;
  onCyclePresetName: () => void;
  creating: boolean;
  onCreateLiveNdr: () => void;
  activeConvId: string | null;
  sending: boolean;
  onSendQuickReply: (text: string) => void;
}

export default function SimulatorSidebar({
  isOpsAuthenticated,
  customers,
  totalCustomers,
  customerSearch,
  onCustomerSearchChange,
  loadingCustomers,
  loadingMoreCustomers,
  activeAwb,
  switchingAwb,
  onSelectExistingCustomer,
  onLoadMoreCustomers,
  reasonCode,
  onReasonCodeChange,
  language,
  onLanguageChange,
  customerName,
  onCustomerNameChange,
  onCyclePresetName,
  creating,
  onCreateLiveNdr,
  activeConvId,
  sending,
  onSendQuickReply,
}: Props) {
  return (
    <div className="lg:col-span-4 space-y-3 overflow-y-auto pr-0.5">
      {isOpsAuthenticated ? (
        <div className="rounded-xl border border-[#27272A] bg-[#18181B] p-3.5 space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-[#FAFAFA]">
              <Users className="h-3.5 w-3.5 text-[#14B8A6]" />
              Switch Customer ({totalCustomers} matching)
            </div>
            <span className="text-[10px] text-[#A1A1AA]">
              {loadingCustomers ? "Searching…" : "Server search"}
            </span>
          </div>

          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-[#A1A1AA]" />
            <input
              aria-label="Search customers by name, AWB, or brand"
              value={customerSearch}
              onChange={(e) => onCustomerSearchChange(e.target.value)}
              placeholder="Search all customers by name, AWB, brand…"
              className="w-full rounded-md border border-[#27272A] bg-[#09090B] py-1.5 pl-8 pr-2.5 text-xs text-[#FAFAFA] placeholder:text-[#A1A1AA] focus:border-[#14B8A6] focus:outline-none"
            />
          </div>

          <select
            aria-label="Select live customer conversation"
            value={activeAwb || ""}
            disabled={Boolean(switchingAwb)}
            onChange={(e) => onSelectExistingCustomer(e.target.value)}
            className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-2 text-xs text-[#FAFAFA] focus:border-[#14B8A6] focus:outline-none disabled:opacity-50"
          >
            <option value="">
              {switchingAwb
                ? `Starting chat for ${switchingAwb}…`
                : `Select from ${customers.length} loaded (${totalCustomers} total)…`}
            </option>
            {activeAwb && !customers.some((c) => c.awb === activeAwb) && (
              <option value={activeAwb}>{activeAwb} (Current selection)</option>
            )}
            {customers.map((c) => (
              <option key={c.id} value={c.awb}>
                {c.customer_name} · {c.brand} ({c.awb}) · {c.resolution_status.toUpperCase()}
              </option>
            ))}
          </select>
          <div className="flex items-center justify-between gap-2">
            <p className="text-[10px] text-[#A1A1AA]">
              Resumes active chats or starts AI outreach automatically for pending shipments.
            </p>
            {customers.length < totalCustomers && (
              <button
                type="button"
                onClick={onLoadMoreCustomers}
                disabled={loadingMoreCustomers}
                className="shrink-0 rounded border border-[#27272A] bg-[#09090B] px-2 py-1 text-[10px] font-semibold text-[#F4F4F5] hover:bg-[#27272A] disabled:opacity-50 min-h-[28px]"
              >
                {loadingMoreCustomers
                  ? "Loading…"
                  : `Load More (+${Math.min(100, totalCustomers - customers.length)})`}
              </button>
            )}
          </div>
        </div>
      ) : (
        <div className="rounded-xl border border-[#27272A] bg-[#18181B] p-3.5 text-xs text-[#A1A1AA] flex items-start gap-2.5">
          <Lock className="h-4 w-4 shrink-0 text-[#14B8A6] mt-0.5" />
          <div>
            <div className="font-semibold text-[#FAFAFA]">Isolated Customer Sandbox</div>
            <p className="mt-0.5 text-[11px]">
              Existing customer threads are protected behind Ops sign-in. Mint a fresh synthetic NDR below to chat as a customer.
            </p>
          </div>
        </div>
      )}

      <div className="rounded-xl border border-[#27272A] bg-[#18181B] p-3.5 space-y-2.5">
        <div className="flex items-center gap-1.5 text-xs font-semibold text-[#FAFAFA]">
          <PlusCircle className="h-3.5 w-3.5 text-[#14B8A6]" />
          Mint New Sandbox NDR
        </div>
        <div className="space-y-2 text-xs">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <label className="block space-y-1">
              <span className="text-[11px] text-[#A1A1AA]">Failure Reason</span>
              <select
                value={reasonCode}
                onChange={(e) => onReasonCodeChange(e.target.value)}
                className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-1.5 text-[#FAFAFA] focus:border-[#14B8A6] focus:outline-none"
              >
                <option value="ADDRESS_ISSUE">Address Issue</option>
                <option value="CUSTOMER_NOT_REACHABLE">Not Reachable</option>
                <option value="COD_NOT_READY">COD Not Ready</option>
                <option value="FUTURE_DELIVERY_REQUESTED">Future Delivery</option>
                <option value="CUSTOMER_REFUSED">Customer Refused</option>
              </select>
            </label>

            <label className="block space-y-1">
              <span className="text-[11px] text-[#A1A1AA]">Language</span>
              <select
                value={language}
                onChange={(e) => onLanguageChange(e.target.value)}
                className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-1.5 text-[#FAFAFA] focus:border-[#14B8A6] focus:outline-none"
              >
                <option value="en">English</option>
                <option value="hinglish">Hinglish</option>
                <option value="hi">Hindi (हिन्दी)</option>
                <option value="ta">Tamil (தமிழ்)</option>
              </select>
            </label>
          </div>

          <label className="block space-y-1">
            <span className="text-[11px] text-[#A1A1AA]">Customer Name</span>
            <div className="flex gap-1.5">
              <input
                value={customerName}
                onChange={(e) => onCustomerNameChange(e.target.value)}
                className="flex-1 rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-1.5 text-[#FAFAFA] focus:border-[#14B8A6] focus:outline-none"
              />
              <button
                type="button"
                onClick={onCyclePresetName}
                title="Cycle preset customer name"
                aria-label="Cycle preset customer name"
                className="inline-flex items-center justify-center rounded-md border border-[#27272A] bg-[#09090B] px-2.5 text-[#D4D4D8] hover:border-[#3F3F46] hover:text-[#FAFAFA] min-h-[28px] min-w-[28px]"
              >
                <Shuffle className="h-3.5 w-3.5" />
              </button>
            </div>
          </label>

          <button
            type="button"
            onClick={onCreateLiveNdr}
            disabled={creating}
            className="w-full rounded-md bg-[#FAFAFA] py-2 text-xs font-semibold text-[#09090B] hover:bg-[#E4E4E7] disabled:opacity-50 transition"
          >
            {creating ? "Creating in TMS Sandbox…" : "Mint Live NDR & Start Chat"}
          </button>
        </div>
      </div>

      <div className="rounded-xl border border-[#27272A] bg-[#18181B] p-3.5">
        <div className="mb-2 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-[#A1A1AA]">
          <Sparkles className="h-3 w-3 text-[#14B8A6]" /> Quick Test Replies
        </div>
        <div className="flex flex-wrap gap-1.5">
          {QUICK_TESTS.map((qt) => (
            <button
              type="button"
              key={qt.label}
              disabled={!activeConvId || sending}
              onClick={() => onSendQuickReply(qt.text)}
              className="rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-1 text-[11px] font-medium text-[#E4E4E7] hover:border-[#14B8A6] hover:text-[#2DD4BF] disabled:opacity-40 transition min-h-[28px]"
            >
              {qt.label}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
