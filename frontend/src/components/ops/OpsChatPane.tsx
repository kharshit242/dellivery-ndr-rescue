"use client";

import { useState, type RefObject } from "react";
import {
  ArrowUpRight,
  Bell,
  Bot,
  ChevronDown,
  ChevronUp,
  Cpu,
  Headset,
  MoreHorizontal,
  PhoneCall,
  Send,
  UserCheck,
  UserRound,
  Volume2,
  X,
} from "lucide-react";
import {
  formatISTTime,
  formatLanguageLabel,
  formatReason,
  ShipmentDetail,
  VoiceCallResponse,
} from "@/lib/api";
import type { ChatFeedItem } from "./useOpsConsole";

interface Props {
  detail: ShipmentDetail | null;
  showDetailSkeleton: boolean;
  chatStatusBadge: { label: string; cls: string; dot: string } | null;
  pendingStateBanner: { amber: boolean; text: string } | null;
  voiceCall: VoiceCallResponse | null;
  onDismissVoiceCall: () => void;
  chatFeed: ChatFeedItem[];
  chatScrollRef: RefObject<HTMLDivElement | null>;
  isAdmin?: boolean;
  isEscalated: boolean;
  isOptedOut: boolean;
  isClosedAbuse?: boolean;
  isResolved?: boolean;
  isTerminalChat: boolean;
  reminderAlreadySent: boolean;
  voiceRecommended: boolean;
  moreMenuOpen: boolean;
  onToggleMoreMenu: () => void;
  onCloseMoreMenu: () => void;
  moreMenuRef: RefObject<HTMLDivElement | null>;
  chatInput: string;
  onChatInputChange: (v: string) => void;
  sendingReply: boolean;
  undoOptOutOpen?: boolean;
  undoOptOutReason?: string;
  undoOptOutError?: string | null;
  undoOptOutSubmitting?: boolean;
  onUndoOptOutReasonChange?: (v: string) => void;
  onCloseUndoOptOut?: () => void;
  onSubmitUndoOptOut?: () => void;
  onStartOutreach: (awb: string) => void;
  onTakeoverToggle: () => void;
  onVoiceCall: () => void;
  onUndoOptOut: () => void;
  onReminder: () => void;
  onHumanReply: () => void;
  onOpenCustomerChat: (convId: string, awb: string) => void;
}

export default function OpsChatPane({
  detail,
  showDetailSkeleton,
  chatStatusBadge,
  pendingStateBanner,
  voiceCall,
  onDismissVoiceCall,
  chatFeed,
  chatScrollRef,
  isAdmin = true,
  isEscalated,
  isOptedOut,
  isClosedAbuse = false,
  isResolved = false,
  isTerminalChat,
  reminderAlreadySent,
  voiceRecommended,
  moreMenuOpen,
  onToggleMoreMenu,
  onCloseMoreMenu,
  moreMenuRef,
  chatInput,
  onChatInputChange,
  sendingReply,
  undoOptOutOpen = false,
  undoOptOutReason = "",
  undoOptOutError = null,
  undoOptOutSubmitting = false,
  onUndoOptOutReasonChange,
  onCloseUndoOptOut,
  onSubmitUndoOptOut,
  onStartOutreach,
  onTakeoverToggle,
  onVoiceCall,
  onUndoOptOut,
  onReminder,
  onHumanReply,
  onOpenCustomerChat,
}: Props) {
  const [expandedGroundingIds, setExpandedGroundingIds] = useState<Set<string>>(() => new Set());

  const toggleGrounding = (msgId: string) => {
    setExpandedGroundingIds((prev) => {
      const next = new Set(prev);
      if (next.has(msgId)) {
        next.delete(msgId);
      } else {
        next.add(msgId);
      }
      return next;
    });
  };

  return (
    <section className="flex flex-1 min-w-0 flex-col bg-[#111216] min-h-[480px] lg:min-h-0">
      {!detail ? (
        showDetailSkeleton ? (
          <div aria-busy="true" aria-label="Loading conversation" className="flex flex-1 flex-col animate-pulse">
            <div className="shrink-0 flex items-center justify-between border-b border-[#27272A] px-4 py-3">
              <div className="space-y-2">
                <div className="h-3.5 w-44 rounded bg-[#27272A]" />
                <div className="h-2.5 w-60 rounded bg-[#18181B]" />
              </div>
              <div className="h-7 w-28 rounded-md bg-[#18181B]" />
            </div>
            <div className="flex-1 p-4 space-y-4">
              <div className="ml-auto h-16 w-2/3 rounded-xl bg-[#18181B]" />
              <div className="mr-auto h-12 w-1/2 rounded-xl bg-[#141418]" />
              <div className="ml-auto h-14 w-3/5 rounded-xl bg-[#18181B]" />
            </div>
            <div className="shrink-0 border-t border-[#27272A] p-3">
              <div className="h-9 w-full rounded-lg bg-[#18181B]" />
            </div>
          </div>
        ) : (
          <div className="flex flex-1 items-center justify-center p-8 text-xs text-[#A1A1AA]">
            Select a shipment from the queue to inspect conversation and take action.
          </div>
        )
      ) : (
        <>
          {/* Single Merged Top Bar */}
          <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 border-b border-[#27272A] bg-[#111216] px-4 py-2.5">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-xs font-bold text-[#FAFAFA] tabular-nums">
                  {detail.shipment.awb}
                </span>
                <span className="text-[#52525B]">·</span>
                <span className="text-xs font-semibold text-[#A1A1AA]">
                  {detail.shipment.brand}
                </span>
                {chatStatusBadge && (
                  <span
                    className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${chatStatusBadge.cls}`}
                  >
                    <span className={`h-1.5 w-1.5 rounded-full ${chatStatusBadge.dot}`} />
                    {chatStatusBadge.label}
                  </span>
                )}
              </div>
              <div className="mt-0.5 text-[11px] text-[#A1A1AA] tabular-nums">
                {formatReason(detail.shipment.reason_code)} ·{" "}
                {formatLanguageLabel(detail.conversation?.detected_language || "en")} · Attempt #
                {detail.shipment.attempt_no} · {detail.shipment.payment_mode} ₹
                {detail.shipment.cod_amount}
              </div>
            </div>

            {/* Right Controls */}
            <div className="flex flex-wrap items-center gap-1.5">
              {!detail.conversation ? (
                <button
                  type="button"
                  onClick={() => onStartOutreach(detail.shipment.awb)}
                  className="rounded-md bg-[#FAFAFA] px-3 py-1.5 text-xs font-semibold text-[#09090B] hover:bg-[#E4E4E7] transition"
                >
                  Start AI Outreach
                </button>
              ) : (
                <>
                  {!isTerminalChat && (
                    <button
                      type="button"
                      onClick={onTakeoverToggle}
                      className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-semibold transition ${
                        detail.conversation.mode === "human"
                          ? "border border-[#3F3F46] bg-[#18181B] text-[#FAFAFA] hover:bg-[#27272A]"
                          : "bg-[#FAFAFA] text-[#09090B] hover:bg-[#E4E4E7]"
                      }`}
                    >
                      {detail.conversation.mode === "human" ? (
                        <>
                          <Bot className="h-3.5 w-3.5 text-[#14B8A6]" /> Hand Back to AI
                        </>
                      ) : (
                        <>
                          <UserCheck className="h-3.5 w-3.5" /> Pause AI &amp; Take Over
                        </>
                      )}
                    </button>
                  )}

                  <button
                    type="button"
                    onClick={onVoiceCall}
                    disabled={isOptedOut || isClosedAbuse || isResolved}
                    title="Preview simulated outbound voice script via browser TTS (no real phone call is placed)"
                    className="inline-flex items-center gap-1.5 rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1.5 text-xs font-medium text-[#F4F4F5] hover:border-[#3F3F46] hover:bg-[#27272A] disabled:opacity-40 transition min-h-[28px]"
                  >
                    <PhoneCall
                      className={`h-3.5 w-3.5 ${voiceRecommended ? "text-[#14B8A6]" : "text-[#A1A1AA]"}`}
                    />{" "}
                    Voice Preview
                  </button>

                  <div className="relative" ref={moreMenuRef}>
                    <button
                      type="button"
                      onClick={onToggleMoreMenu}
                      aria-label="More conversation actions"
                      aria-expanded={moreMenuOpen}
                      aria-haspopup="menu"
                      className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-[#27272A] bg-[#18181B] text-[#F4F4F5] hover:border-[#3F3F46] hover:bg-[#27272A] transition"
                    >
                      <MoreHorizontal className="h-4 w-4" />
                    </button>

                    {moreMenuOpen && (
                      <div className="absolute right-0 top-9 z-40 w-52 rounded-lg border border-[#27272A] bg-[#18181B] p-1 shadow-2xl text-xs">
                        {isOptedOut && (
                          <button
                            type="button"
                            disabled={!isAdmin}
                            title={!isAdmin ? "Requires ops_admin role" : undefined}
                            onClick={onUndoOptOut}
                            className="flex w-full items-center justify-between rounded-md px-2.5 py-2 text-left text-[#FBBF24] hover:bg-[#27272A] disabled:cursor-not-allowed disabled:opacity-40"
                          >
                            <span>{isAdmin ? "Reverse Opt-Out (Audited)" : "Reverse Opt-Out (Admin Only)"}</span>
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={onReminder}
                          disabled={isEscalated || isTerminalChat}
                          className="flex w-full items-center justify-between rounded-md px-2.5 py-2 text-left text-[#F4F4F5] hover:bg-[#27272A] disabled:cursor-not-allowed disabled:text-[#A1A1AA] disabled:hover:bg-transparent"
                        >
                          <span className="inline-flex items-center gap-2">
                            <Bell className="h-3.5 w-3.5 text-[#A1A1AA]" />
                            {isEscalated
                              ? "Escalated (1/1)"
                              : reminderAlreadySent
                              ? "Escalate (1/1)"
                              : "Remind (0/1)"}
                          </span>
                        </button>

                        <button
                          type="button"
                          onClick={() => {
                            onCloseMoreMenu();
                            onOpenCustomerChat(detail.conversation!.id, detail.shipment.awb);
                          }}
                          className="flex w-full items-center justify-between rounded-md px-2.5 py-2 text-left text-[#F4F4F5] hover:bg-[#27272A]"
                        >
                          <span>Test in Simulator</span>
                          <ArrowUpRight className="h-3.5 w-3.5 text-[#14B8A6]" />
                        </button>
                      </div>
                    )}
                  </div>
                </>
              )}
            </div>
          </div>

          {/* Pending Action Strip */}
          {pendingStateBanner && (
            <div
              className={`shrink-0 flex items-center gap-2 border-b border-[#27272A] bg-[#18181B] px-4 py-1.5 text-[11px] font-medium ${
                pendingStateBanner.amber ? "text-[#FBBF24]" : "text-[#A1A1AA]"
              }`}
            >
              <Cpu
                className={`h-3.5 w-3.5 shrink-0 ${
                  pendingStateBanner.amber ? "text-[#F59E0B]" : "text-[#14B8A6]"
                }`}
              />
              <span className="truncate">{pendingStateBanner.text}</span>
            </div>
          )}

          {/* Inline Audited Opt-Out Reversal Dialog (AUD-15) */}
          {undoOptOutOpen && (
            <div
              role="dialog"
              aria-label="Reverse customer opt-out"
              className="shrink-0 border-b border-[rgba(245,158,11,0.3)] bg-[#18181B] px-4 py-3 text-xs space-y-2"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-[#FBBF24]">Reverse STOP Opt-Out (Audit Logged)</span>
                <button
                  type="button"
                  aria-label="Cancel opt-out reversal"
                  onClick={onCloseUndoOptOut}
                  className="inline-flex h-7 w-7 items-center justify-center rounded text-[#A1A1AA] hover:bg-[#27272A] hover:text-[#FAFAFA]"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
              <input
                aria-label="Customer re-consent justification"
                maxLength={300}
                value={undoOptOutReason}
                onChange={(e) => onUndoOptOutReasonChange?.(e.target.value)}
                placeholder="Enter how the customer explicitly re-consented (min 3 chars)…"
                className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-1.5 text-xs text-[#FAFAFA] placeholder:text-[#A1A1AA] focus:border-[#14B8A6] focus:outline-none"
              />
              {undoOptOutError && (
                <div role="alert" className="text-[11px] text-[#FDA4AF]">{undoOptOutError}</div>
              )}
              <div className="flex items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={onCloseUndoOptOut}
                  className="rounded-md border border-[#27272A] px-2.5 py-1 text-[11px] text-[#D4D4D8] hover:bg-[#27272A] min-h-[28px]"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  disabled={undoOptOutSubmitting}
                  onClick={onSubmitUndoOptOut}
                  className="rounded-md bg-[#FAFAFA] px-3 py-1 text-[11px] font-semibold text-[#09090B] hover:bg-[#E4E4E7] disabled:opacity-50 min-h-[28px]"
                >
                  {undoOptOutSubmitting ? "Saving…" : "Confirm Reversal"}
                </button>
              </div>
            </div>
          )}

          {/* Voice Call Playback Banner */}
          {voiceCall && (
            <div role="status" aria-live="polite" className="shrink-0 border-b border-[#27272A] bg-[#18181B] px-4 py-2 text-xs text-[#F4F4F5]">
              <div className="flex items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 font-semibold text-[#FAFAFA] tabular-nums">
                  <Volume2 className="h-3.5 w-3.5 text-[#14B8A6]" />
                  Simulated Voice Script (Browser TTS) ({voiceCall.voice_locale}) → {voiceCall.customer_phone_masked}
                </span>
                <button
                  type="button"
                  aria-label="Dismiss voice script preview"
                  onClick={onDismissVoiceCall}
                  className="inline-flex h-7 w-7 items-center justify-center rounded text-[#A1A1AA] hover:bg-[#27272A] hover:text-[#FAFAFA]"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
              <p className="mt-1 italic text-[#A1A1AA] leading-[1.65]">“{voiceCall.script}”</p>
            </div>
          )}

          {/* Scrollable Transcript */}
          <div ref={chatScrollRef} className="flex-1 min-h-0 overflow-y-auto px-4 py-4 space-y-3">
            {chatFeed.length === 0 && (
              <div className="mx-auto mt-12 max-w-sm rounded-lg border border-[#27272A] bg-[#18181B] p-4 text-center text-xs text-[#A1A1AA]">
                No chat messages yet. Click <strong className="text-[#FAFAFA]">Start AI Outreach</strong> above to initiate contact.
              </div>
            )}

            {chatFeed.map((item) => {
              if (item.kind === "divider") {
                const dotColor =
                  item.tone === "rose"
                    ? "bg-[#F43F5E]"
                    : item.tone === "teal"
                    ? "bg-[#14B8A6]"
                    : "bg-[#F59E0B]";
                return (
                  <div key={item.id} className="flex justify-center py-1">
                    <span className="inline-flex items-center gap-1.5 rounded-full border border-[#27272A] bg-[#18181B] px-3 py-1 text-[10px] font-medium text-[#A1A1AA] tabular-nums">
                      <span className={`h-1.5 w-1.5 rounded-full ${dotColor}`} />
                      {item.label}
                    </span>
                  </div>
                );
              }

              const m = item.msg;
              const isCust = m.sender === "customer";
              const isHuman = m.sender === "human_ops";

              return (
                <div key={m.id} className={`flex ${isCust ? "justify-start" : "justify-end"}`}>
                  <div
                    className={`max-w-[78%] rounded-xl border px-3.5 py-2.5 text-[13px] ${
                      isCust
                        ? "rounded-tl-sm border-[#27272A] bg-[#141418] text-[#E4E4E7]"
                        : isHuman
                        ? "rounded-tr-sm border-[#3F3F46] bg-[#27272A] text-[#FAFAFA]"
                        : "rounded-tr-sm border-[#27272A] border-l-[3px] border-l-[#14B8A6] bg-[#18181B] text-[#F4F4F5]"
                    }`}
                  >
                    <div className="mb-1.5 flex items-center justify-between gap-4 text-[10px] font-semibold uppercase tracking-wider">
                      <span className="inline-flex items-center gap-1.5 text-[#A1A1AA]">
                        {isCust ? (
                          <>
                            <UserRound className="h-3 w-3 text-[#A1A1AA]" /> Customer
                          </>
                        ) : isHuman ? (
                          <>
                            <Headset className="h-3 w-3 text-[#FAFAFA]" /> Human Ops
                          </>
                        ) : (
                          <>
                            <Bot className="h-3 w-3 text-[#14B8A6]" /> Dellivery AI (Auto)
                          </>
                        )}
                      </span>
                      <span className="font-normal normal-case tabular-nums text-[#A1A1AA]">
                        {formatISTTime(m.created_at)}
                      </span>
                    </div>
                    <div className="whitespace-pre-wrap leading-[1.65]">{m.text}</div>
                    {!isCust &&
                      !isHuman &&
                      m.sender === "agent" &&
                      m.metadata &&
                      (() => {
                        const meta = m.metadata;
                        const stageUsed = typeof meta.stage_used === "string" ? meta.stage_used : null;
                        const outcomeCode = typeof meta.outcome_code === "string" ? meta.outcome_code : null;
                        const validationReason =
                          typeof meta.validation_reason === "string" ? meta.validation_reason : null;
                        const fallbackReason =
                          typeof meta.verbalizer_fallback_reason === "string"
                            ? meta.verbalizer_fallback_reason
                            : null;
                        const groundingRefs = Array.isArray(meta.grounding_refs)
                          ? meta.grounding_refs.filter((r): r is string => typeof r === "string" && r.length > 0)
                          : [];
                        const hasProvenance = Boolean(
                          stageUsed || outcomeCode || validationReason || fallbackReason || groundingRefs.length > 0
                        );
                        if (!hasProvenance) return null;
                        const isExpanded = expandedGroundingIds.has(m.id);
                        const stageLabel =
                          stageUsed === "stage1_extract+stage2_verbalize"
                            ? "2-Stage"
                            : stageUsed === "stage0_fast_path"
                            ? "Fast Path"
                            : stageUsed === "stage1_extract+deterministic_fallback"
                            ? "Fallback"
                            : stageUsed === "stage1_extract+deterministic_template" ||
                              stageUsed === "deterministic_template"
                            ? "Template"
                            : stageUsed === "stage1_outage"
                            ? "Outage"
                            : stageUsed;
                        return (
                          <div className="mt-2 border-t border-[#27272A] pt-2">
                            <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                              {stageLabel && (
                                <span className="rounded border border-[rgba(20,184,166,0.3)] bg-[rgba(20,184,166,0.1)] px-1.5 py-0.5 font-mono text-[#2DD4BF]">
                                  {stageLabel}
                                </span>
                              )}
                              {outcomeCode && (
                                <span className="rounded border border-[#27272A] bg-[#09090B] px-1.5 py-0.5 font-mono text-[#D4D4D8]">
                                  {outcomeCode}
                                </span>
                              )}
                              {validationReason && (
                                <span className="rounded border border-[rgba(245,158,11,0.3)] bg-[rgba(245,158,11,0.1)] px-1.5 py-0.5 font-mono text-[#FBBF24]">
                                  {validationReason}
                                </span>
                              )}
                              {fallbackReason && (
                                <span className="rounded border border-[rgba(245,158,11,0.3)] bg-[rgba(245,158,11,0.1)] px-1.5 py-0.5 font-mono text-[#FBBF24]">
                                  fallback:{fallbackReason}
                                </span>
                              )}
                              <button
                                type="button"
                                aria-expanded={isExpanded}
                                onClick={() => toggleGrounding(m.id)}
                                className="ml-auto inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-medium text-[#A1A1AA] hover:bg-[#27272A] hover:text-[#FAFAFA] transition"
                              >
                                {isExpanded ? "Hide grounding details" : "Show grounding details"}
                                {isExpanded ? (
                                  <ChevronUp className="h-3 w-3" />
                                ) : (
                                  <ChevronDown className="h-3 w-3" />
                                )}
                              </button>
                            </div>
                            {isExpanded && (
                              <div className="mt-1.5 rounded-md border border-[#27272A] bg-[#09090B] p-2 text-[10px] text-[#A1A1AA] space-y-1 font-mono">
                                {stageUsed && <div>stage: {stageUsed}</div>}
                                {outcomeCode && <div>outcome: {outcomeCode}</div>}
                                {validationReason && <div>validation: {validationReason}</div>}
                                {fallbackReason && <div>fallback_reason: {fallbackReason}</div>}
                                {groundingRefs.length > 0 && (
                                  <div className="flex flex-wrap gap-1 pt-0.5">
                                    {groundingRefs.map((ref) => (
                                      <span
                                        key={ref}
                                        className="rounded border border-[#27272A] bg-[#18181B] px-1.5 py-0.5 text-[#D4D4D8]"
                                      >
                                        {ref}
                                      </span>
                                    ))}
                                  </div>
                                )}
                              </div>
                            )}
                          </div>
                        );
                      })()}
                  </div>
                </div>
              );
            })}

            {sendingReply && (
              <div className="text-[11px] italic text-[#A1A1AA]">Sending Human Ops reply…</div>
            )}
          </div>

          {/* Sticky Bottom Human Ops Composer */}
          {detail.conversation && (
            <div className="shrink-0 border-t border-[#27272A] bg-[#111216] px-3 py-2.5">
              {isOptedOut ? (
                <div className="rounded-md border border-[#27272A] bg-[#18181B] px-3 py-1.5 text-center text-xs text-[#A1A1AA]">
                  Customer opted out via STOP. Outbound messaging is locked unless reversed by an Ops Admin.
                </div>
              ) : isClosedAbuse ? (
                <div className="rounded-md border border-[#27272A] bg-[#18181B] px-3 py-1.5 text-center text-xs text-[#A1A1AA]">
                  Conversation closed due to customer abuse. Outbound messaging is disabled.
                </div>
              ) : (
                <div className="flex items-center gap-2">
                  <input
                    maxLength={1000}
                    value={chatInput}
                    disabled={sendingReply}
                    onChange={(e) => onChatInputChange(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && !e.shiftKey) {
                        e.preventDefault();
                        onHumanReply();
                      }
                    }}
                    title="Sending a manual reply pauses AI auto-replies automatically"
                    aria-label="Type reply as Human Ops"
                    placeholder="Type reply as Human Ops (sending pauses AI automatically)…"
                    className="flex-1 rounded-lg border border-[#27272A] bg-[#18181B] px-3.5 py-2 text-xs text-[#FAFAFA] placeholder:text-[#A1A1AA] focus:border-[#3F3F46] focus:outline-none"
                  />
                  <button
                    type="button"
                    onClick={onHumanReply}
                    disabled={sendingReply || !chatInput.trim()}
                    className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-2 text-xs font-semibold transition ${
                      sendingReply || !chatInput.trim()
                        ? "cursor-not-allowed border border-[#27272A] bg-[#18181B] text-[#A1A1AA]"
                        : "bg-[#FAFAFA] text-[#09090B] hover:bg-[#E4E4E7]"
                    }`}
                  >
                    <Send className="h-3.5 w-3.5" /> Send
                  </button>
                </div>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
