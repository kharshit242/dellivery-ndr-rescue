"use client";

import { AlertTriangle } from "lucide-react";
import { formatDuration } from "@/lib/api";
import OpsChatPane from "./ops/OpsChatPane";
import OpsDetailPanel from "./ops/OpsDetailPanel";
import OpsQueuePane from "./ops/OpsQueuePane";
import { useOpsConsole } from "./ops/useOpsConsole";

interface Props {
  opsRole?: string;
  evalHooksEnabled?: boolean;
  onOpenCustomerChat: (convId: string, awb: string) => void;
}

export default function OpsConsole({
  opsRole = "ops_admin",
  evalHooksEnabled = false,
  onOpenCustomerChat,
}: Props) {
  const ops = useOpsConsole();

  return (
    <div className="flex-1 min-h-0 flex flex-col">
      {ops.toast && (
        <div
          role="status"
          aria-live="polite"
          className="fixed bottom-4 right-4 z-50 rounded-lg border border-[#3F3F46] bg-[#18181B] px-3.5 py-2 text-xs font-medium text-[#FAFAFA] shadow-2xl"
        >
          {ops.toast}
        </div>
      )}

      {/* Slim 1-Line KPI Metrics Ribbon (~36px, reserved height prevents CLS — AUD-29, AUD-44) */}
      <div className="shrink-0 min-h-[36px] border-b border-[#27272A] bg-[#09090B] px-4 py-1.5">
        <div className="mx-auto flex max-w-[1600px] flex-wrap items-center justify-between gap-x-4 gap-y-1 text-xs">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
            <RibbonMetric
              label="Contacted"
              value={String(ops.metrics?.contacted ?? 0)}
              title={`${ops.uncontactedCount} uncontacted · ${ops.metrics?.total_shipments ?? 0} total ingested`}
              active={ops.contactFilter === "contacted"}
              onClick={() => {
                ops.setStatusFilter("all");
                ops.setContactFilter(ops.contactFilter === "contacted" ? "all" : "contacted");
              }}
            />
            <span className="text-[#27272A]">·</span>
            <RibbonMetric
              label="Resolved"
              value={String(ops.metrics?.resolved ?? 0)}
              title={`${ops.metrics?.rescued ?? 0} rescued · ${ops.metrics?.rto ?? 0} RTO · ${ops.metrics?.escalated ?? 0} escalated`}
              active={ops.statusFilter === "resolved"}
              onClick={() => {
                ops.setContactFilter("all");
                ops.setStatusFilter(ops.statusFilter === "resolved" ? "all" : "resolved");
              }}
            />
            <span className="text-[#27272A]">·</span>
            <RibbonMetric
              label="Booked Rescue"
              value={
                (ops.metrics?.resolved ?? 0) + (ops.metrics?.escalated ?? 0) > 0
                  ? `${ops.metrics?.rescue_rate_incl_escalated_pct ?? ops.metrics?.rescued_pct ?? 0}%`
                  : "—"
              }
              badge={ops.lowSample ? "low n" : undefined}
              valueClass="text-[#34D399]"
              title={`${ops.metrics?.rescued_booked ?? ops.metrics?.rescued ?? 0} booked of ${(ops.metrics?.resolved ?? 0) + (ops.metrics?.escalated ?? 0)} outcomes incl. ${ops.metrics?.escalated ?? 0} escalated (${ops.metrics?.rescued_pct ?? 0}% excl. escalated; delivered N/A in mock TMS)`}
              active={ops.statusFilter === "rescued"}
              onClick={() => {
                ops.setContactFilter("all");
                ops.setStatusFilter(ops.statusFilter === "rescued" ? "all" : "rescued");
              }}
            />
            <span className="text-[#27272A]">·</span>
            <RibbonMetric
              label="Median Resolve"
              value={formatDuration(
                ops.metrics?.median_time_to_resolve_mins ?? 0,
                ops.metrics?.median_time_to_resolve_secs
              )}
              title="Median time from outreach to resolution (Target <2h)"
            />
            <span className="text-[#27272A]">·</span>
            <RibbonMetric
              label="₹/Booked"
              value={`₹${(ops.metrics?.cost_per_rescued_inr ?? 0).toFixed(2)}`}
              title={`LLM ₹${(ops.metrics?.llm_cost_per_rescued_inr ?? 0).toFixed(3)} + WhatsApp est. ₹0.12/conv per booked rescue · Cap ₹10`}
            />
            <span className="text-[#27272A]">·</span>
            <RibbonMetric
              label="Est. RTO Saved"
              value={`₹${(ops.metrics?.estimated_rto_savings_inr ?? 0).toLocaleString("en-IN")}`}
              valueClass="text-[#34D399]"
              title="Estimated return freight saved at ₹175 avg per booked rescue"
            />
          </div>
        </div>
      </div>

      {/* Per-source Error & Stale Data Banner */}
      {ops.combinedErrors.length > 0 && (
        <div
          role="alert"
          className="shrink-0 flex flex-wrap items-center justify-between gap-2 border-b border-[rgba(244,63,94,0.35)] bg-[rgba(244,63,94,0.12)] px-4 py-2 text-xs text-[#FDA4AF]"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            <span>
              {ops.combinedErrors.join(" · ")}
              {ops.anyStale && (ops.shipments.length > 0 || ops.metrics !== null || ops.detail !== null)
                ? " (Showing cached data)"
                : ""}
            </span>
          </div>
          <button
            type="button"
            onClick={ops.retryAll}
            className="rounded border border-[rgba(244,63,94,0.4)] px-2.5 py-0.5 text-[11px] font-semibold text-[#FAFAFA] hover:bg-[rgba(244,63,94,0.2)] min-h-[28px]"
          >
            Retry
          </button>
        </div>
      )}

      {ops.mutationError && (
        <div
          role="alert"
          className="shrink-0 flex items-center justify-between gap-2 border-b border-[rgba(244,63,94,0.35)] bg-[rgba(244,63,94,0.14)] px-4 py-2 text-xs text-[#FDA4AF]"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            <span>{ops.mutationError}</span>
          </div>
          <button
            type="button"
            onClick={ops.dismissMutationError}
            className="rounded border border-[rgba(244,63,94,0.4)] px-2.5 py-0.5 text-[11px] font-semibold text-[#FAFAFA] hover:bg-[rgba(244,63,94,0.2)] min-h-[28px]"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* 3-Pane Full-Height Workspace */}
      <div className="mx-auto flex w-full max-w-[1600px] flex-1 min-h-0 flex-col lg:flex-row">
        <OpsQueuePane
          metrics={ops.metrics}
          uncontactedCount={ops.uncontactedCount}
          shipments={ops.shipments}
          totalMatching={ops.totalMatching}
          initialLoading={ops.initialLoading}
          loadingMore={ops.loadingMore}
          queueError={ops.queueError}
          selectedAwb={ops.selectedAwb}
          search={ops.search}
          onSearchChange={ops.setSearch}
          filterOpen={ops.filterOpen}
          onToggleFilterOpen={() => ops.setFilterOpen((o) => !o)}
          onCloseFilter={() => ops.setFilterOpen(false)}
          filterPopoverRef={ops.filterPopoverRef}
          activeFilterCount={ops.activeFilterCount}
          contactFilter={ops.contactFilter}
          onContactFilterChange={ops.setContactFilter}
          statusFilter={ops.statusFilter}
          onStatusFilterChange={ops.setStatusFilter}
          reasonFilter={ops.reasonFilter}
          onReasonFilterChange={ops.setReasonFilter}
          langFilter={ops.langFilter}
          onLangFilterChange={ops.setLangFilter}
          isAdmin={opsRole === "ops_admin"}
          evalHooksEnabled={evalHooksEnabled}
          includeEval={ops.includeEval}
          onIncludeEvalChange={ops.setIncludeEval}
          onResetFilters={() => {
            ops.setContactFilter("all");
            ops.setStatusFilter("all");
            ops.setReasonFilter("all");
            ops.setLangFilter("all");
            ops.setIncludeEval(false);
          }}
          syncing={ops.syncing}
          lastSyncedAt={ops.lastSyncedAt}
          onSyncNow={ops.handleSyncNow}
          onSelectShipment={ops.handleSelectShipment}
          onLoadMore={ops.handleLoadMore}
        />

        <OpsChatPane
          isAdmin={opsRole === "ops_admin"}
          detail={ops.detail}
          showDetailSkeleton={ops.showDetailSkeleton}
          chatStatusBadge={ops.chatStatusBadge}
          pendingStateBanner={ops.pendingStateBanner}
          voiceCall={ops.voiceCall}
          onDismissVoiceCall={ops.dismissVoiceCall}
          chatFeed={ops.chatFeed}
          chatScrollRef={ops.chatScrollRef}
          isEscalated={ops.isEscalated}
          isOptedOut={ops.isOptedOut}
          isClosedAbuse={ops.isClosedAbuse}
          isResolved={ops.isResolved}
          isTerminalChat={ops.isTerminalChat}
          reminderAlreadySent={ops.reminderAlreadySent}
          voiceRecommended={ops.voiceRecommended}
          moreMenuOpen={ops.moreMenuOpen}
          onToggleMoreMenu={() => ops.setMoreMenuOpen((o) => !o)}
          onCloseMoreMenu={() => ops.setMoreMenuOpen(false)}
          moreMenuRef={ops.moreMenuRef}
          chatInput={ops.chatInput}
          onChatInputChange={ops.setChatInput}
          sendingReply={ops.sendingReply}
          undoOptOutOpen={ops.undoOptOutOpen}
          undoOptOutReason={ops.undoOptOutReason}
          undoOptOutError={ops.undoOptOutError}
          undoOptOutSubmitting={ops.undoOptOutSubmitting}
          onUndoOptOutReasonChange={(v) => ops.setUndoOptOutReason(v)}
          onCloseUndoOptOut={() => ops.setUndoOptOutOpen(false)}
          onSubmitUndoOptOut={ops.handleSubmitUndoOptOut}
          onStartOutreach={ops.handleStartOutreach}
          onTakeoverToggle={ops.handleTakeoverToggle}
          onVoiceCall={ops.handleVoiceCall}
          onUndoOptOut={ops.handleOpenUndoOptOut}
          onReminder={ops.handleReminder}
          onHumanReply={ops.handleHumanReply}
          onOpenCustomerChat={onOpenCustomerChat}
        />

        <OpsDetailPanel
          detail={ops.detail}
          showDetailSkeleton={ops.showDetailSkeleton}
          rightTab={ops.rightTab}
          onChangeRightTab={ops.setRightTab}
          revealedPhones={ops.revealedPhones}
          revealingPhone={ops.revealingPhone}
          onRevealPhone={ops.handleRevealPhone}
          onHidePhone={ops.handleHidePhone}
          isOptedOut={ops.isOptedOut}
          manualAction={ops.manualAction}
          onSelectManualAction={(act) => {
            ops.setManualAction(act);
            ops.setManualError(null);
            ops.setConfirmRtoArmed(false);
          }}
          manualDate={ops.manualDate}
          onManualDateChange={(d) => {
            ops.setManualDate(d);
            ops.setManualError(null);
          }}
          manualSlot={ops.manualSlot}
          onManualSlotChange={(s) => {
            ops.setManualSlot(s);
            ops.setManualError(null);
          }}
          manualLine1={ops.manualLine1}
          onManualLine1Change={(v) => {
            ops.setManualLine1(v);
            ops.setManualError(null);
          }}
          manualLandmark={ops.manualLandmark}
          onManualLandmarkChange={(v) => {
            ops.setManualLandmark(v);
            ops.setManualError(null);
          }}
          manualPincode={ops.manualPincode}
          onManualPincodeChange={(v) => {
            ops.setManualPincode(v);
            ops.setManualError(null);
          }}
          manualError={ops.manualError}
          confirmRtoArmed={ops.confirmRtoArmed}
          manualSubmitting={ops.manualSubmitting}
          dateBounds={ops.dateBounds}
          availableSlotsForManualDate={ops.availableSlotsForManualDate}
          onSubmitManualAction={ops.handleManualAction}
        />
      </div>
    </div>
  );
}

function RibbonMetric({
  label,
  value,
  badge,
  title,
  valueClass = "text-[#FAFAFA]",
  active = false,
  onClick,
}: {
  label: string;
  value: string;
  badge?: string;
  title?: string;
  valueClass?: string;
  active?: boolean;
  onClick?: () => void;
}) {
  const inner = (
    <span className="inline-flex items-center gap-1.5">
      <span className="text-[11px] text-[#A1A1AA]">{label}</span>
      <span className={`font-semibold tabular-nums ${valueClass}`}>{value}</span>
      {badge && (
        <span className="rounded border border-[#27272A] bg-[#18181B] px-1.5 py-0.5 text-[9px] font-medium text-[#A1A1AA]">
          {badge}
        </span>
      )}
    </span>
  );

  if (!onClick) {
    return (
      <div title={title} className="py-0.5">
        {inner}
      </div>
    );
  }

  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      className={`inline-flex min-h-[24px] items-center rounded-md px-1.5 py-0.5 transition ${
        active
          ? "bg-[rgba(20,184,166,0.12)] ring-1 ring-[rgba(20,184,166,0.28)]"
          : "hover:bg-[#18181B]"
      }`}
    >
      {inner}
    </button>
  );
}
