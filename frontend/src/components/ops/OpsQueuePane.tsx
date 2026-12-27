"use client";

import { useRef, type RefObject } from "react";
import { Filter, RefreshCw, Search, X } from "lucide-react";
import {
  formatISTTime,
  formatLanguageLabel,
  formatReason,
  formatRelativeTime,
  OpsMetrics,
  ShipmentSummary,
} from "@/lib/api";
import { LOAD_MORE_STEP } from "./useOpsConsole";

const STATUS_PILL: Record<string, string> = {
  rescued: "bg-[rgba(16,185,129,0.12)] text-[#34D399] border-[rgba(16,185,129,0.25)]",
  rto: "bg-[rgba(244,63,94,0.12)] text-[#FB7185] border-[rgba(244,63,94,0.25)]",
  escalated: "bg-[rgba(245,158,11,0.12)] text-[#FBBF24] border-[rgba(245,158,11,0.25)]",
  opted_out: "bg-[#18181B] text-[#A1A1AA] border-[#27272A]",
  active: "bg-[rgba(20,184,166,0.12)] text-[#2DD4BF] border-[rgba(20,184,166,0.28)]",
  pending: "bg-[rgba(56,189,248,0.12)] text-[#38BDF8] border-[rgba(56,189,248,0.25)]",
};

interface Props {
  metrics: OpsMetrics | null;
  uncontactedCount: number;
  shipments: ShipmentSummary[];
  totalMatching: number;
  initialLoading: boolean;
  loadingMore: boolean;
  queueError: string | null;
  selectedAwb: string | null;
  search: string;
  onSearchChange: (v: string) => void;
  filterOpen: boolean;
  onToggleFilterOpen: () => void;
  onCloseFilter: () => void;
  filterPopoverRef: RefObject<HTMLDivElement | null>;
  activeFilterCount: number;
  contactFilter: string;
  onContactFilterChange: (v: string) => void;
  statusFilter: string;
  onStatusFilterChange: (v: string) => void;
  reasonFilter: string;
  onReasonFilterChange: (v: string) => void;
  langFilter: string;
  onLangFilterChange: (v: string) => void;
  isAdmin?: boolean;
  evalHooksEnabled?: boolean;
  includeEval?: boolean;
  onIncludeEvalChange?: (v: boolean) => void;
  onResetFilters: () => void;
  syncing: boolean;
  lastSyncedAt: string | null;
  onSyncNow: () => void;
  onSelectShipment: (awb: string) => void;
  onLoadMore: () => void;
}

export default function OpsQueuePane({
  metrics,
  uncontactedCount,
  shipments,
  totalMatching,
  initialLoading,
  loadingMore,
  queueError,
  selectedAwb,
  search,
  onSearchChange,
  filterOpen,
  onToggleFilterOpen,
  onCloseFilter,
  filterPopoverRef,
  activeFilterCount,
  contactFilter,
  onContactFilterChange,
  statusFilter,
  onStatusFilterChange,
  reasonFilter,
  onReasonFilterChange,
  langFilter,
  onLangFilterChange,
  isAdmin = false,
  evalHooksEnabled = false,
  includeEval = false,
  onIncludeEvalChange,
  onResetFilters,
  syncing,
  lastSyncedAt,
  onSyncNow,
  onSelectShipment,
  onLoadMore,
}: Props) {
  const filterBtnRef = useRef<HTMLButtonElement | null>(null);
  return (
    <aside className="flex flex-col border-b border-[#27272A] lg:w-[264px] lg:shrink-0 lg:border-b-0 lg:border-r lg:border-[#27272A] bg-[#09090B] min-h-[340px] lg:min-h-0">
      {/* Sidebar Search + Filter Popover + Sync Icon */}
      <div className="relative shrink-0 border-b border-[#27272A] p-2.5" ref={filterPopoverRef}>
        <div className="flex items-center gap-1.5">
          <div className="relative flex-1 min-w-0">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-[#A1A1AA]" />
            <input
              value={search}
              onChange={(e) => onSearchChange(e.target.value)}
              aria-label="Search shipments by AWB, brand, or customer"
              placeholder="Search AWB, brand…"
              className="w-full rounded-md border border-[#27272A] bg-[#18181B] py-1.5 pl-8 pr-2.5 text-xs text-[#FAFAFA] placeholder:text-[#A1A1AA] focus:border-[#14B8A6] focus:outline-none"
            />
          </div>

          <button
            ref={filterBtnRef}
            type="button"
            onClick={onToggleFilterOpen}
            aria-label="Filter shipment queue"
            aria-expanded={filterOpen}
            title="Filter queue"
            className={`relative inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md border transition ${
              filterOpen || activeFilterCount > 0
                ? "border-[rgba(20,184,166,0.28)] bg-[rgba(20,184,166,0.12)] text-[#2DD4BF]"
                : "border-[#27272A] bg-[#18181B] text-[#A1A1AA] hover:bg-[#27272A] hover:text-[#FAFAFA]"
            }`}
          >
            <Filter className="h-3.5 w-3.5" />
            {activeFilterCount > 0 && (
              <span className="absolute -right-1 -top-1 flex h-3.5 min-w-[14px] items-center justify-center rounded-full bg-[#14B8A6] px-1 text-[9px] font-bold text-[#09090B] tabular-nums">
                {activeFilterCount}
              </span>
            )}
          </button>

          <button
            type="button"
            onClick={onSyncNow}
            disabled={syncing}
            aria-label="Sync latest NDRs from TMS"
            title={
              lastSyncedAt
                ? `Pull Latest 50 from TMS (last synced ${formatISTTime(lastSyncedAt)})`
                : "Pull Latest 50 from TMS"
            }
            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-[#27272A] bg-[#18181B] text-[#A1A1AA] hover:bg-[#27272A] hover:text-[#FAFAFA] disabled:opacity-40 transition"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${syncing ? "animate-spin text-[#14B8A6]" : ""}`} />
          </button>
        </div>

        {/* Clean Filter Popover */}
        {filterOpen && (
          <div
            role="dialog"
            aria-label="Filter shipment queue"
            className="absolute left-2.5 right-2.5 top-12 z-40 rounded-lg border border-[#27272A] bg-[#18181B] p-3 shadow-2xl space-y-2.5 text-xs"
          >
            <div className="flex items-center justify-between">
              <span className="font-semibold text-[#FAFAFA]">Filter Queue</span>
              <div className="flex items-center gap-2">
                {activeFilterCount > 0 && (
                  <button
                    type="button"
                    onClick={onResetFilters}
                    className="inline-flex min-h-[28px] items-center rounded px-2 text-[11px] font-medium text-[#14B8A6] hover:bg-[#27272A] hover:text-[#2DD4BF]"
                  >
                    Reset
                  </button>
                )}
                <button
                  type="button"
                  aria-label="Close filter popover"
                  onClick={() => {
                    onCloseFilter();
                    filterBtnRef.current?.focus();
                  }}
                  className="inline-flex h-7 w-7 items-center justify-center rounded text-[#A1A1AA] hover:bg-[#27272A] hover:text-[#FAFAFA]"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>

            <label className="block space-y-1">
              <span className="text-[11px] text-[#A1A1AA]">Outreach</span>
              <select
                value={contactFilter}
                onChange={(e) => onContactFilterChange(e.target.value)}
                className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2 py-1.5 text-xs text-[#F4F4F5] focus:border-[#14B8A6] focus:outline-none"
              >
                <option value="all">All ({metrics?.total_shipments ?? 0})</option>
                <option value="contacted">Contacted ({metrics?.contacted ?? 0})</option>
                <option value="uncontacted">Uncontacted ({uncontactedCount})</option>
              </select>
            </label>

            <label className="block space-y-1">
              <span className="text-[11px] text-[#A1A1AA]">Status</span>
              <select
                value={statusFilter}
                onChange={(e) => onStatusFilterChange(e.target.value)}
                className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2 py-1.5 text-xs text-[#F4F4F5] focus:border-[#14B8A6] focus:outline-none"
              >
                <option value="all">All Statuses</option>
                <option value="active">Active</option>
                <option value="rescued">Rescued</option>
                <option value="rto">RTO</option>
                <option value="escalated">Escalated</option>
                <option value="opted_out">Opted Out</option>
                <option value="resolved">All Resolved</option>
              </select>
            </label>

            <label className="block space-y-1">
              <span className="text-[11px] text-[#A1A1AA]">Reason</span>
              <select
                value={reasonFilter}
                onChange={(e) => onReasonFilterChange(e.target.value)}
                className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2 py-1.5 text-xs text-[#F4F4F5] focus:border-[#14B8A6] focus:outline-none"
              >
                <option value="all">All Reasons</option>
                <option value="CUSTOMER_NOT_REACHABLE">Not Reachable</option>
                <option value="ADDRESS_ISSUE">Address Issue</option>
                <option value="COD_NOT_READY">COD Not Ready</option>
                <option value="FUTURE_DELIVERY_REQUESTED">Future Delivery</option>
                <option value="CUSTOMER_REFUSED">Customer Refused</option>
              </select>
            </label>

            <label className="block space-y-1">
              <span className="text-[11px] text-[#A1A1AA]">Language</span>
              <select
                value={langFilter}
                onChange={(e) => onLangFilterChange(e.target.value)}
                className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2 py-1.5 text-xs text-[#F4F4F5] focus:border-[#14B8A6] focus:outline-none"
              >
                <option value="all">All Languages</option>
                <option value="en">English</option>
                <option value="hinglish">Hinglish</option>
                <option value="hi">Hindi (हिन्दी)</option>
                <option value="ta">Tamil (தமிழ்)</option>
              </select>
            </label>

            {isAdmin && evalHooksEnabled && onIncludeEvalChange && (
              <label className="flex items-center gap-2 pt-1 text-[11px] text-[#D4D4D8]">
                <input
                  type="checkbox"
                  checked={includeEval}
                  onChange={(e) => onIncludeEvalChange(e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-[#3F3F46] bg-[#09090B] accent-[#14B8A6]"
                />
                <span>Include eval tenants</span>
              </label>
            )}
          </div>
        )}
      </div>

      {/* Queue Cards (with reserved-height loading skeletons — AUD-29) */}
      <div className="flex-1 min-h-0 overflow-y-auto divide-y divide-[#1F1F23]">
        {initialLoading && shipments.length === 0 && (
          <div aria-busy="true" aria-label="Loading shipment queue" className="divide-y divide-[#1F1F23]">
            {[1, 2, 3, 4, 5, 6, 7, 8].map((n) => (
              <div key={n} className="px-3 py-3 space-y-2 animate-pulse">
                <div className="flex items-center justify-between gap-2">
                  <div className="h-3 w-24 rounded bg-[#27272A]" />
                  <div className="h-4 w-14 rounded bg-[#18181B]" />
                </div>
                <div className="flex items-center justify-between gap-2">
                  <div className="h-2.5 w-20 rounded bg-[#18181B]" />
                  <div className="h-2.5 w-16 rounded bg-[#18181B]" />
                </div>
                <div className="h-2 w-28 rounded bg-[#18181B]" />
              </div>
            ))}
          </div>
        )}

        {!initialLoading && shipments.length === 0 && (
          <div className="p-5 text-center text-xs text-[#A1A1AA]">
            {queueError
              ? "Unable to load shipments. Click Retry above."
              : "No shipments match. Click the Sync icon above or clear filters."}
          </div>
        )}

        {shipments.map((s) => {
          const selected = selectedAwb === s.awb;
          const contacted = s.is_contacted ?? Boolean(s.conversation_id);
          const badgeKey =
            !contacted && s.resolution_status === "active"
              ? "pending"
              : s.resolution_status;
          const badgeLabel =
            badgeKey === "pending"
              ? "PENDING"
              : badgeKey.replaceAll("_", " ").toUpperCase();
          const secondaryMeta = [
            formatReason(s.reason_code),
            contacted && s.conversation_mode === "human" && s.resolution_status === "active"
              ? "Human"
              : null,
            s.escalation_reason ? s.escalation_reason.replace(/[()]/g, "") : null,
          ]
            .filter(Boolean)
            .join(" · ");

          return (
            <button
              type="button"
              key={s.id}
              aria-current={selected ? "true" : undefined}
              onClick={() => onSelectShipment(s.awb)}
              className={`w-full text-left px-3 py-2.5 transition border-l-[3px] ${
                selected
                  ? "bg-[#18181B] border-l-[#14B8A6]"
                  : "border-l-transparent hover:bg-[#18181B]/60"
              }`}
            >
              <div className="flex items-center justify-between gap-1.5">
                <div className="flex items-center gap-1.5 min-w-0">
                  {s.waiting_for_reply && (
                    <span
                      title="Customer replied — awaiting response"
                      className="h-2 w-2 shrink-0 rounded-full bg-[#F59E0B]"
                    />
                  )}
                  <span className="truncate font-mono text-[11px] font-semibold text-[#FAFAFA] tabular-nums">
                    {s.awb}
                  </span>
                </div>
                <span
                  className={`shrink-0 rounded border px-1.5 py-0.5 text-[9px] font-semibold tracking-wide ${
                    STATUS_PILL[badgeKey] || STATUS_PILL.pending
                  }`}
                >
                  {badgeLabel}
                </span>
              </div>

              <div className="mt-1 flex items-center justify-between text-[11px] text-[#A1A1AA]">
                <span className="font-medium truncate">{s.brand}</span>
                <span className="shrink-0 text-[#A1A1AA] tabular-nums">
                  ₹{s.cod_amount} · {formatLanguageLabel(s.language)}
                </span>
              </div>

              <div className="mt-1 flex items-center justify-between gap-1.5 text-[10px]">
                <span className="truncate text-[#A1A1AA] tabular-nums">{secondaryMeta}</span>
                {s.last_message_at && (
                  <span className="shrink-0 text-[#A1A1AA] tabular-nums">
                    {formatRelativeTime(s.last_message_at)}
                  </span>
                )}
              </div>
            </button>
          );
        })}
      </div>

      {/* Queue Footer */}
      <div className="shrink-0 flex items-center justify-between border-t border-[#27272A] bg-[#09090B] px-3 py-2 text-[10px] font-medium text-[#A1A1AA] tabular-nums">
        <span>
          SHOWING {shipments.length} OF {totalMatching}
        </span>
        {shipments.length < totalMatching && (
          <button
            type="button"
            onClick={onLoadMore}
            disabled={loadingMore}
            className="rounded border border-[#27272A] bg-[#18181B] px-2.5 py-1 text-[10px] font-semibold text-[#F4F4F5] hover:bg-[#27272A] disabled:opacity-50 transition min-h-[28px]"
          >
            {loadingMore ? "Loading…" : `Load More (+${Math.min(LOAD_MORE_STEP, totalMatching - shipments.length)})`}
          </button>
        )}
      </div>
    </aside>
  );
}
