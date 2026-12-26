"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  Bell,
  Bot,
  Cpu,
  Eye,
  Filter,
  Headset,
  Lock,
  MoreHorizontal,
  PhoneCall,
  RefreshCw,
  Search,
  Send,
  ShieldCheck,
  UserCheck,
  UserRound,
  Volume2,
  X,
} from "lucide-react";
import {
  api,
  ChatMessage,
  DeliverySlot,
  formatActionLabel,
  formatDuration,
  formatISODateShort,
  formatISTTime,
  formatLanguageLabel,
  formatReason,
  formatRelativeTime,
  formatTone,
  getAvailableIstSlotsForDate,
  getDefaultIstReattemptDate,
  getIstReattemptBounds,
  humanizeTimelineEvent,
  OpsMetrics,
  ShipmentDetail,
  ShipmentSummary,
  validateIstReattemptInput,
  VoiceCallResponse,
} from "@/lib/api";

const STATUS_PILL: Record<string, string> = {
  rescued: "bg-[rgba(16,185,129,0.12)] text-[#34D399] border-[rgba(16,185,129,0.25)]",
  rto: "bg-[rgba(244,63,94,0.12)] text-[#FB7185] border-[rgba(244,63,94,0.25)]",
  escalated: "bg-[rgba(245,158,11,0.12)] text-[#FBBF24] border-[rgba(245,158,11,0.25)]",
  opted_out: "bg-[#18181B] text-[#A1A1AA] border-[#27272A]",
  active: "bg-[rgba(20,184,166,0.12)] text-[#2DD4BF] border-[rgba(20,184,166,0.28)]",
  pending: "bg-[rgba(56,189,248,0.12)] text-[#38BDF8] border-[rgba(56,189,248,0.25)]",
};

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
  if (eventType === "outbound_sent" || eventType === "ai_resumed" || eventType === "voice_call_initiated") {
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

const PAGE_SIZE = 50;
const LOAD_MORE_STEP = 100;
const PHONE_REVEAL_TTL_MS = 60_000;

interface Props {
  onOpenCustomerChat: (convId: string, awb: string) => void;
}

export default function OpsConsole({ onOpenCustomerChat }: Props) {
  const [metrics, setMetrics] = useState<OpsMetrics | null>(null);
  const [shipments, setShipments] = useState<ShipmentSummary[]>([]);
  const [totalMatching, setTotalMatching] = useState(0);
  const [initialLoading, setInitialLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  // Split error/stale states per data source so one succeeding never masks another's failure (AUD-16)
  const [metricsError, setMetricsError] = useState<string | null>(null);
  const [queueError, setQueueError] = useState<string | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [metricsStale, setMetricsStale] = useState(false);
  const [queueStale, setQueueStale] = useState(false);
  const [detailStale, setDetailStale] = useState(false);

  const [selectedAwb, setSelectedAwb] = useState<string | null>(() => {
    if (typeof window === "undefined") return null;
    return new URLSearchParams(window.location.search).get("awb");
  });
  const [detail, setDetail] = useState<ShipmentDetail | null>(null);
  const [rightTab, setRightTab] = useState<"timeline" | "details" | "action" | "outbox">("timeline");

  const [statusFilter, setStatusFilter] = useState("all");
  const [contactFilter, setContactFilter] = useState("all");
  const [reasonFilter, setReasonFilter] = useState("all");
  const [langFilter, setLangFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [filterOpen, setFilterOpen] = useState(false);

  const [syncing, setSyncing] = useState(false);
  const [lastSyncedAt, setLastSyncedAt] = useState<string | null>(null);

  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  const [chatInput, setChatInput] = useState("");
  const [sendingReply, setSendingReply] = useState(false);
  const sendingRef = useRef(false);
  const chatScrollRef = useRef<HTMLDivElement | null>(null);
  const prevMsgCountRef = useRef(0);
  const prevDetailAwbRef = useRef<string | null>(null);
  const forceScrollNextRef = useRef(false);
  const loadedCountRef = useRef(PAGE_SIZE);
  const filterPopoverRef = useRef<HTMLDivElement | null>(null);
  const moreMenuRef = useRef<HTMLDivElement | null>(null);

  // Sticky per-shipment phone reveal (60s TTL across 6s polls — AUD-25)
  const [revealedPhones, setRevealedPhones] = useState<Record<string, string>>({});
  const revealTimersRef = useRef<Record<string, ReturnType<typeof setTimeout>>>({});
  const tempSeqRef = useRef(0);
  const [revealingPhone, setRevealingPhone] = useState(false);

  const [voiceCall, setVoiceCall] = useState<VoiceCallResponse | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  // Manual TMS override state (IST-safe default date — AUD-32)
  const [manualAction, setManualAction] = useState<"reattempt" | "address_update" | "prepaid" | "rto">("reattempt");
  const [manualDate, setManualDate] = useState<string>(getDefaultIstReattemptDate);
  const [manualSlot, setManualSlot] = useState<"morning" | "afternoon" | "evening">("evening");
  const [manualLine1, setManualLine1] = useState("");
  const [manualLandmark, setManualLandmark] = useState("");
  const [manualPincode, setManualPincode] = useState("");
  const [manualError, setManualError] = useState<string | null>(null);
  const [confirmRtoArmed, setConfirmRtoArmed] = useState(false);
  const [manualSubmitting, setManualSubmitting] = useState(false);

  const flash = useCallback((msg: string) => {
    setToast(msg);
    setTimeout(() => setToast(null), 4000);
  }, []);

  // Debounce search by 300ms so typing doesn't spam API calls (AUD-30)
  useEffect(() => {
    const t = setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => clearTimeout(t);
  }, [search]);

  const loadMetrics = useCallback(async () => {
    try {
      const m = await api.getMetrics();
      setMetrics(m);
      setMetricsError(null);
      setMetricsStale(false);
    } catch (err) {
      setMetricsStale(true);
      setMetricsError(err instanceof Error ? err.message : "Failed to load KPI metrics.");
    }
  }, []);

  const loadQueue = useCallback(
    async (opts?: { silent?: boolean }) => {
      const limitToFetch = Math.min(Math.max(PAGE_SIZE, loadedCountRef.current), 500);
      try {
        const list = await api.listShipments({
          status: statusFilter,
          contact_state: contactFilter,
          reason_code: reasonFilter,
          language: langFilter,
          q: debouncedSearch,
          limit: String(limitToFetch),
          offset: "0",
        });
        setShipments((prev) => {
          if (opts?.silent && prev.length > limitToFetch) {
            const refreshedByAwb = new Map(list.items.map((x) => [x.awb, x]));
            const tail = prev.slice(limitToFetch).filter((x) => !refreshedByAwb.has(x.awb));
            return [...list.items, ...tail];
          }
          return list.items;
        });
        setTotalMatching(list.total_matching ?? list.count);
        setSelectedAwb((prev) => prev ?? (list.items.length > 0 ? list.items[0].awb : null));
        setQueueError(null);
        setQueueStale(false);
      } catch (err) {
        setQueueStale(true);
        setQueueError(err instanceof Error ? err.message : "Failed to load shipment queue.");
      } finally {
        setInitialLoading(false);
      }
    },
    [statusFilter, contactFilter, reasonFilter, langFilter, debouncedSearch]
  );

  const loadListAndMetrics = useCallback(async () => {
    await Promise.all([loadMetrics(), loadQueue({ silent: true })]);
  }, [loadMetrics, loadQueue]);

  const loadDetail = useCallback(async (awb: string, force = false) => {
    if (!force && sendingRef.current) return;
    try {
      const d = await api.getShipmentDetail(awb);
      if (!force && sendingRef.current) return;
      setDetail(d);
      setDetailError(null);
      setDetailStale(false);
    } catch (err) {
      setDetailStale(true);
      setDetailError(err instanceof Error ? err.message : `Failed to load shipment ${awb}.`);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    api
      .getMetrics()
      .then((m) => {
        if (!cancelled) {
          setMetrics(m);
          setMetricsError(null);
          setMetricsStale(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setMetricsStale(true);
          setMetricsError(err instanceof Error ? err.message : "Failed to load KPI metrics.");
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    loadedCountRef.current = PAGE_SIZE;
    let cancelled = false;
    api
      .listShipments({
        status: statusFilter,
        contact_state: contactFilter,
        reason_code: reasonFilter,
        language: langFilter,
        q: debouncedSearch,
        limit: String(PAGE_SIZE),
        offset: "0",
      })
      .then((list) => {
        if (cancelled) return;
        setShipments(list.items);
        setTotalMatching(list.total_matching ?? list.count);
        setSelectedAwb((prev) => prev ?? (list.items.length > 0 ? list.items[0].awb : null));
        setQueueError(null);
        setQueueStale(false);
      })
      .catch((err) => {
        if (cancelled) return;
        setQueueStale(true);
        setQueueError(err instanceof Error ? err.message : "Failed to load shipment queue.");
      })
      .finally(() => {
        if (!cancelled) setInitialLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [statusFilter, contactFilter, reasonFilter, langFilter, debouncedSearch]);

  useEffect(() => {
    if (!selectedAwb) return;
    let cancelled = false;
    api
      .getShipmentDetail(selectedAwb)
      .then((d) => {
        if (!cancelled) {
          setDetail(d);
          setDetailError(null);
          setDetailStale(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setDetailStale(true);
          setDetailError(err instanceof Error ? err.message : `Failed to load shipment ${selectedAwb}.`);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [selectedAwb]);

  // Clear pending phone-reveal TTL timers on unmount (AUD-25)
  useEffect(() => {
    const timers = revealTimersRef.current;
    return () => {
      Object.values(timers).forEach((t) => clearTimeout(t));
    };
  }, []);

  useEffect(() => {
    const t = setInterval(() => {
      loadListAndMetrics();
      if (selectedAwb && !sendingRef.current) {
        loadDetail(selectedAwb, false);
      }
    }, 6000);
    return () => clearInterval(t);
  }, [loadListAndMetrics, loadDetail, selectedAwb]);

  // Smart container-only scroll (never hijacks mobile viewport — AUD-24)
  useEffect(() => {
    const el = chatScrollRef.current;
    const awb = detail?.shipment.awb ?? null;
    const msgCount = detail?.messages.length ?? 0;
    const awbChanged = prevDetailAwbRef.current !== awb;
    const msgAdded = msgCount > prevMsgCountRef.current;

    prevDetailAwbRef.current = awb;
    prevMsgCountRef.current = msgCount;

    if (!el) return;
    if (awbChanged || forceScrollNextRef.current) {
      forceScrollNextRef.current = false;
      el.scrollTop = el.scrollHeight;
      return;
    }
    if (msgAdded) {
      const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
      if (dist < 140) {
        el.scrollTop = el.scrollHeight;
      }
    }
  }, [detail?.shipment.awb, detail?.messages.length]);

  // Close popovers on outside click or Escape key (AUD-34)
  useEffect(() => {
    const handleClick = (e: MouseEvent) => {
      const target = e.target as Node;
      if (filterPopoverRef.current && !filterPopoverRef.current.contains(target)) {
        setFilterOpen(false);
      }
      if (moreMenuRef.current && !moreMenuRef.current.contains(target)) {
        setMoreMenuOpen(false);
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setFilterOpen(false);
        setMoreMenuOpen(false);
      }
    };
    // Sync selected shipment & reset drafts on browser Back/Forward (AUD-31)
    const handlePopState = () => {
      const nextAwb = new URLSearchParams(window.location.search).get("awb");
      setSelectedAwb(nextAwb);
      setChatInput("");
      setManualLine1("");
      setManualLandmark("");
      setManualPincode("");
      setManualError(null);
      setManualAction("reattempt");
      setManualDate(getDefaultIstReattemptDate());
      setVoiceCall(null);
      setConfirmRtoArmed(false);
      setMoreMenuOpen(false);
    };
    document.addEventListener("mousedown", handleClick);
    document.addEventListener("keydown", handleKeyDown);
    window.addEventListener("popstate", handlePopState);
    return () => {
      document.removeEventListener("mousedown", handleClick);
      document.removeEventListener("keydown", handleKeyDown);
      window.removeEventListener("popstate", handlePopState);
    };
  }, []);

  // Reset all per-shipment drafts on selection to prevent wrong-customer actions (AUD-12, AUD-31)
  const handleSelectShipment = (awb: string) => {
    const changed = awb !== selectedAwb;
    if (changed) {
      setChatInput("");
      setManualLine1("");
      setManualLandmark("");
      setManualPincode("");
      setManualError(null);
      setManualAction("reattempt");
      setManualDate(getDefaultIstReattemptDate());
    }
    setSelectedAwb(awb);
    setVoiceCall(null);
    setConfirmRtoArmed(false);
    setMoreMenuOpen(false);
    if (typeof window !== "undefined") {
      const params = new URLSearchParams(window.location.search);
      const prevUrlAwb = params.get("awb");
      params.set("tab", "ops");
      params.set("awb", awb);
      const nextUrl = `${window.location.pathname}?${params.toString()}`;
      if (prevUrlAwb && prevUrlAwb !== awb) {
        window.history.pushState({ tab: "ops", awb }, "", nextUrl);
      } else {
        window.history.replaceState({ tab: "ops", awb }, "", nextUrl);
      }
    }
  };

  // Offset-based pagination so queues past 500 shipments load cleanly (AUD-17)
  const handleLoadMore = async () => {
    if (loadingMore || shipments.length >= totalMatching) return;
    setLoadingMore(true);
    setQueueError(null);
    try {
      const list = await api.listShipments({
        status: statusFilter,
        contact_state: contactFilter,
        reason_code: reasonFilter,
        language: langFilter,
        q: debouncedSearch,
        limit: String(LOAD_MORE_STEP),
        offset: String(shipments.length),
      });
      setShipments((prev) => {
        const seen = new Set(prev.map((x) => x.awb));
        const merged = [...prev, ...list.items.filter((x) => !seen.has(x.awb))];
        loadedCountRef.current = merged.length;
        return merged;
      });
      setTotalMatching(list.total_matching ?? totalMatching);
    } catch (err) {
      setQueueError(err instanceof Error ? err.message : "Failed to load more shipments.");
    } finally {
      setLoadingMore(false);
    }
  };

  const handleRevealPhone = async (awb: string) => {
    if (revealingPhone) return;
    setRevealingPhone(true);
    try {
      const res = await api.revealPhone(awb);
      if (revealTimersRef.current[awb]) {
        clearTimeout(revealTimersRef.current[awb]);
      }
      setRevealedPhones((prev) => ({ ...prev, [awb]: res.customer_phone }));
      revealTimersRef.current[awb] = setTimeout(() => {
        setRevealedPhones((prev) => {
          if (!(awb in prev)) return prev;
          const next = { ...prev };
          delete next[awb];
          return next;
        });
        delete revealTimersRef.current[awb];
      }, PHONE_REVEAL_TTL_MS);
      flash("Phone revealed for 60s (audit logged)");
      await loadDetail(awb, true);
    } catch (e) {
      flash(e instanceof Error ? e.message : "Could not reveal phone number.");
    } finally {
      setRevealingPhone(false);
    }
  };

  const handleSyncNow = async () => {
    setSyncing(true);
    try {
      const res = await api.syncNow(2, false);
      setLastSyncedAt(new Date().toISOString());
      flash(`Pulled ${res.ingested} latest NDRs from TMS sandbox`);
      await loadListAndMetrics();
    } catch (e) {
      flash(e instanceof Error ? e.message : "Sync failed");
    } finally {
      setSyncing(false);
    }
  };

  const handleStartOutreach = async (awb: string) => {
    try {
      await api.startChatForAwb(awb);
      flash(`AI WhatsApp outreach started for ${awb}`);
      await loadListAndMetrics();
      await loadDetail(awb, true);
    } catch (e) {
      flash(e instanceof Error ? e.message : "Could not start outreach");
    }
  };

  const handleTakeoverToggle = async () => {
    if (!detail?.conversation) return;
    const nextMode = detail.conversation.mode === "ai" ? "human" : "ai";
    try {
      await api.toggleTakeover(detail.conversation.id, nextMode);
      flash(
        nextMode === "human"
          ? "Human Ops took over · AI auto-replies paused"
          : "Handed back to Dellivery AI · auto-replies resumed"
      );
      await loadDetail(detail.shipment.awb, true);
      await loadListAndMetrics();
    } catch (e) {
      flash(e instanceof Error ? e.message : "Could not change takeover mode.");
    }
  };

  const handleHumanReply = async () => {
    const trimmed = chatInput.trim();
    if (!detail?.conversation || !trimmed || sendingRef.current) return;

    const convId = detail.conversation.id;
    const awb = detail.shipment.awb;
    tempSeqRef.current += 1;
    const tempId = `temp-${tempSeqRef.current}`;
    const optimistic: ChatMessage = {
      id: tempId,
      sender: "human_ops",
      text: trimmed,
      created_at: new Date().toISOString(),
    };

    sendingRef.current = true;
    forceScrollNextRef.current = true;
    setSendingReply(true);
    setChatInput("");
    setDetail((prev) => (prev ? { ...prev, messages: [...prev.messages, optimistic] } : prev));

    try {
      await api.sendHumanReply(convId, trimmed);
      await loadDetail(awb, true);
      await loadListAndMetrics();
    } catch (e) {
      setDetail((prev) =>
        prev ? { ...prev, messages: prev.messages.filter((m) => m.id !== tempId) } : prev
      );
      setChatInput(trimmed);
      flash(e instanceof Error ? e.message : "Reply failed");
    } finally {
      sendingRef.current = false;
      setSendingReply(false);
    }
  };

  const handleReminder = async () => {
    if (!detail?.conversation) return;
    setMoreMenuOpen(false);
    try {
      const res = await api.sendReminder(detail.conversation.id);
      flash(
        res.sent
          ? "Sent 1 polite reminder (1/1 cap used)"
          : "Reminder cap (1/1) reached · escalated to Ops desk"
      );
      await loadDetail(detail.shipment.awb, true);
      await loadListAndMetrics();
    } catch (e) {
      flash(e instanceof Error ? e.message : "Failed to send reminder.");
    }
  };

  const handleUndoOptOut = async () => {
    if (!detail?.conversation) return;
    setMoreMenuOpen(false);
    const reason = window.prompt(
      "Enter audited reason for reversing STOP opt-out (customer must have explicitly re-consented):",
      "Customer confirmed re-consent on support call"
    );
    if (!reason || reason.trim().length < 3) return;
    try {
      await api.undoOptOut(detail.conversation.id, reason.trim());
      flash("Opt-out reversed (audit logged)");
      await loadDetail(detail.shipment.awb, true);
      await loadListAndMetrics();
    } catch (e) {
      flash(e instanceof Error ? e.message : "Could not reverse opt-out.");
    }
  };

  const handleVoiceCall = async () => {
    if (!detail?.conversation) return;
    try {
      const res = await api.triggerVoiceCall(detail.conversation.id);
      setVoiceCall(res);
      flash(`Playing simulated voice script (${res.voice_locale} · browser TTS only, no call placed)`);
      if (typeof window !== "undefined" && "speechSynthesis" in window) {
        window.speechSynthesis.cancel();
        const utter = new SpeechSynthesisUtterance(res.script);
        utter.lang = res.voice_locale;
        utter.rate = 0.96;
        window.speechSynthesis.speak(utter);
      }
      await loadDetail(detail.shipment.awb, true);
    } catch (e) {
      flash(e instanceof Error ? e.message : "Voice preview blocked");
    }
  };

  const handleManualAction = async () => {
    if (!detail) return;
    setManualError(null);

    if (isOptedOut && manualAction !== "rto") {
      setManualError("Customer opted out (STOP). Reverse opt-out before scheduling delivery actions.");
      return;
    }

    if (manualAction === "reattempt") {
      const dateErr = validateIstReattemptInput(manualDate, manualSlot);
      if (dateErr) {
        setManualError(dateErr);
        return;
      }
    } else if (manualAction === "address_update") {
      if (!manualLine1.trim() || !manualLandmark.trim() || !/^[1-9]\d{5}$/.test(manualPincode.trim())) {
        setManualError("Please enter house/street address, nearby landmark, and a valid 6-digit pincode.");
        return;
      }
    } else if (manualAction === "rto" && !confirmRtoArmed) {
      setConfirmRtoArmed(true);
      return;
    }

    setManualSubmitting(true);
    try {
      const payload: Record<string, unknown> = { action: manualAction };
      if (manualAction === "reattempt") {
        payload.date = manualDate;
        payload.slot = manualSlot;
      } else if (manualAction === "address_update") {
        payload.line1 = manualLine1.trim();
        payload.landmark = manualLandmark.trim();
        payload.pincode = manualPincode.trim();
        payload.city = detail.shipment.address.city;
      } else if (manualAction === "rto") {
        payload.reason = "Confirmed by NDR ops agent";
      }
      const res = await api.manualTmsAction(detail.shipment.awb, payload);
      setConfirmRtoArmed(false);
      setManualError(null);
      if (manualAction === "address_update") {
        setManualLine1("");
        setManualLandmark("");
        setManualPincode("");
      }
      flash(`TMS ${formatActionLabel(res.action)} saved (Key: ${res.idempotency_key.slice(0, 12)}…)`);
      await loadDetail(detail.shipment.awb, true);
      await loadListAndMetrics();
    } catch (e) {
      const msg = e instanceof Error ? e.message : "Manual TMS action failed.";
      setManualError(msg);
      flash(msg);
    } finally {
      setManualSubmitting(false);
    }
  };

  // Merge key lifecycle dividers into the message feed
  const chatFeed = useMemo(() => {
    if (!detail) return [];
    const items: Array<
      | { kind: "msg"; id: string; at: number; msg: ChatMessage }
      | { kind: "divider"; id: string; at: number; label: string; tone: "amber" | "teal" | "rose" }
    > = detail.messages.map((m) => ({
      kind: "msg",
      id: m.id,
      at: m.created_at ? new Date(m.created_at).getTime() : 0,
      msg: m,
    }));

    const dividerEvents = new Set([
      "human_takeover",
      "ai_resumed",
      "voice_call_initiated",
      "escalated_no_reply",
      "escalated_abuse",
      "opted_out",
    ]);
    for (const ev of detail.timeline) {
      if (!dividerEvents.has(ev.event_type)) continue;
      const h = humanizeTimelineEvent(ev);
      const tone: "amber" | "teal" | "rose" =
        ev.event_type === "opted_out" || ev.event_type === "escalated_abuse"
          ? "rose"
          : ev.event_type === "ai_resumed" || ev.event_type === "voice_call_initiated"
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
  }, [detail]);

  // Derived conversation state (zero contradictions!)
  const isEscalated = Boolean(
    detail &&
      (detail.shipment.resolution_status === "escalated" ||
        detail.conversation?.status === "escalated")
  );
  const isOptedOut = Boolean(
    detail && (detail.conversation?.opted_out || detail.shipment.resolution_status === "opted_out")
  );
  const isClosedAbuse = detail?.conversation?.status === "closed_abuse";
  const isResolved = Boolean(
    detail &&
      (detail.shipment.resolution_status === "rescued" ||
        detail.shipment.resolution_status === "rto" ||
        detail.conversation?.status === "resolved")
  );
  const isTerminalChat = isOptedOut || isClosedAbuse || isResolved;

  // Dynamic single status badge for merged chat top bar
  const chatStatusBadge = useMemo(() => {
    if (!detail) return null;
    if (!detail.conversation) {
      return {
        label: "Pending",
        cls: "border-[rgba(56,189,248,0.25)] bg-[rgba(56,189,248,0.12)] text-[#38BDF8]",
        dot: "bg-[#38BDF8]",
      };
    }
    if (isOptedOut) {
      return {
        label: "Opted Out",
        cls: "border-[#27272A] bg-[#18181B] text-[#A1A1AA]",
        dot: "bg-[#71717A]",
      };
    }
    if (isClosedAbuse) {
      return {
        label: "Closed",
        cls: "border-[#27272A] bg-[#18181B] text-[#A1A1AA]",
        dot: "bg-[#71717A]",
      };
    }
    if (detail.shipment.resolution_status === "rto") {
      return {
        label: "RTO",
        cls: "border-[rgba(244,63,94,0.25)] bg-[rgba(244,63,94,0.12)] text-[#FB7185]",
        dot: "bg-[#F43F5E]",
      };
    }
    if (isResolved) {
      return {
        label: "Resolved",
        cls: "border-[rgba(16,185,129,0.25)] bg-[rgba(16,185,129,0.12)] text-[#34D399]",
        dot: "bg-[#10B981]",
      };
    }
    if (isEscalated) {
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
  }, [detail, isOptedOut, isClosedAbuse, isResolved, isEscalated]);

  // Conditional readable extracted-state banner
  const pendingStateBanner = useMemo(() => {
    const p = detail?.conversation?.pending_action;
    if (!p || typeof p !== "object" || isTerminalChat) return null;
    const action = String(p.action || "");
    const ready = Boolean(p.ready_to_write);
    const prefix = isEscalated
      ? "Pending action (awaiting ops / expired)"
      : ready
      ? "Ready for TMS Write"
      : "Collecting details";

    if (action === "reattempt") {
      const dateStr = formatISODateShort(String(p.date || ""));
      const slotRaw = String(p.slot || "");
      const slotStr = slotRaw ? slotRaw[0].toUpperCase() + slotRaw.slice(1) : "";
      return {
        amber: isEscalated,
        text: ready
          ? `${prefix}: Re-attempt ${dateStr}${slotStr ? `, ${slotStr}` : ""}${isEscalated ? "" : " — awaiting customer confirmation"}`
          : `${prefix}: Re-attempt date & slot`,
      };
    }
    if (action === "address_update") {
      if (ready) {
        return {
          amber: isEscalated,
          text: `${prefix}: ${String(p.line1 || "")}, ${String(p.pincode || "")}${isEscalated ? "" : " — awaiting confirmation"}`,
        };
      }
      const missing: string[] = [];
      if (!p.line1) missing.push("house/flat");
      if (!p.landmark) missing.push("landmark");
      if (!p.pincode) missing.push("6-digit pincode");
      return {
        amber: isEscalated,
        text: `${prefix}: Address missing ${missing.join(", ")}`,
      };
    }
    if (action === "prepaid") {
      return {
        amber: isEscalated,
        text: `${prefix}: Switch COD → Prepaid UPI link`,
      };
    }
    if (action === "rto") {
      return {
        amber: isEscalated,
        text: `${prefix}: Confirm Return (RTO)`,
      };
    }
    return null;
  }, [detail?.conversation?.pending_action, isEscalated, isTerminalChat]);

  const reminderAlreadySent = Boolean(detail?.conversation?.reminder_sent_at);
  const voiceRecommended = Boolean(
    detail &&
      (isEscalated ||
        reminderAlreadySent ||
        detail.messages.every((m) => m.sender !== "customer"))
  );

  const activeFilterCount = [
    contactFilter !== "all",
    statusFilter !== "all",
    reasonFilter !== "all",
    langFilter !== "all",
  ].filter(Boolean).length;

  const lowSample = (metrics?.resolved ?? 0) < 5;
  const uncontactedCount =
    metrics?.uncontacted ?? Math.max(0, (metrics?.total_shipments ?? 0) - (metrics?.contacted ?? 0));
  const combinedErrors = Array.from(
    new Set([metricsError, queueError, detailError].filter((e): e is string => Boolean(e)))
  );
  const anyStale = metricsStale || queueStale || detailStale;
  const dateBounds = getIstReattemptBounds();
  const availableSlotsForManualDate = getAvailableIstSlotsForDate(manualDate);
  const showDetailSkeleton = !detail && (initialLoading || Boolean(selectedAwb));

  const manualCtaText: Record<typeof manualAction, string> = {
    reattempt: "Schedule Re-attempt",
    address_update: "Update Address",
    prepaid: "Switch to Prepaid",
    rto: confirmRtoArmed ? "Click Again to Confirm RTO" : "Confirm Return (RTO)",
  };

  return (
    <div className="flex-1 min-h-0 flex flex-col">
      {toast && (
        <div className="fixed bottom-4 right-4 z-50 rounded-lg border border-[#3F3F46] bg-[#18181B] px-3.5 py-2 text-xs font-medium text-[#FAFAFA] shadow-2xl">
          {toast}
        </div>
      )}

      {/* Slim 1-Line KPI Metrics Ribbon (~36px, reserved height prevents CLS — AUD-29, AUD-44) */}
      <div className="shrink-0 min-h-[36px] border-b border-[#27272A] bg-[#09090B] px-4 py-1.5">
        <div className="mx-auto flex max-w-[1600px] flex-wrap items-center justify-between gap-x-4 gap-y-1 text-xs">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
            <RibbonMetric
              label="Contacted"
              value={String(metrics?.contacted ?? 0)}
              title={`${uncontactedCount} uncontacted · ${metrics?.total_shipments ?? 0} total ingested`}
              active={contactFilter === "contacted"}
              onClick={() => {
                setStatusFilter("all");
                setContactFilter(contactFilter === "contacted" ? "all" : "contacted");
              }}
            />
            <span className="text-[#27272A]">·</span>
            <RibbonMetric
              label="Resolved"
              value={String(metrics?.resolved ?? 0)}
              title={`${metrics?.rescued ?? 0} rescued · ${metrics?.rto ?? 0} RTO · ${metrics?.escalated ?? 0} escalated`}
              active={statusFilter === "resolved"}
              onClick={() => {
                setContactFilter("all");
                setStatusFilter(statusFilter === "resolved" ? "all" : "resolved");
              }}
            />
            <span className="text-[#27272A]">·</span>
            <RibbonMetric
              label="Booked Rescue"
              value={(metrics?.resolved ?? 0) > 0 ? `${metrics?.rescued_pct ?? 0}%` : "—"}
              badge={lowSample ? "low n" : undefined}
              valueClass="text-[#34D399]"
              title={`${metrics?.rescued_booked ?? metrics?.rescued ?? 0} booked of ${metrics?.resolved ?? 0} resolved (${metrics?.rescue_rate_incl_escalated_pct ?? 0}% incl. ${metrics?.escalated ?? 0} escalated)`}
              active={statusFilter === "rescued"}
              onClick={() => {
                setContactFilter("all");
                setStatusFilter(statusFilter === "rescued" ? "all" : "rescued");
              }}
            />
            <span className="text-[#27272A]">·</span>
            <RibbonMetric
              label="Median Resolve"
              value={formatDuration(
                metrics?.median_time_to_resolve_mins ?? 0,
                metrics?.median_time_to_resolve_secs
              )}
              title="Median time from outreach to resolution (Target <2h)"
            />
            <span className="text-[#27272A]">·</span>
            <RibbonMetric
              label="₹/Booked"
              value={`₹${(metrics?.cost_per_rescued_inr ?? 0).toFixed(2)}`}
              title={`LLM ₹${(metrics?.llm_cost_per_rescued_inr ?? 0).toFixed(3)} + WhatsApp est. ₹0.12/conv per booked rescue · Cap ₹10`}
            />
            <span className="text-[#27272A]">·</span>
            <RibbonMetric
              label="Est. RTO Saved"
              value={`₹${(metrics?.estimated_rto_savings_inr ?? 0).toLocaleString("en-IN")}`}
              valueClass="text-[#34D399]"
              title="Estimated return freight saved at ₹175 avg per booked rescue"
            />
          </div>
        </div>
      </div>

      {/* 3-Pane Full-Height Workspace */}
      {combinedErrors.length > 0 && (
        <div
          role="alert"
          className="shrink-0 flex flex-wrap items-center justify-between gap-2 border-b border-[rgba(244,63,94,0.35)] bg-[rgba(244,63,94,0.12)] px-4 py-2 text-xs text-[#FDA4AF]"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            <span>
              {combinedErrors.join(" · ")}
              {anyStale && (shipments.length > 0 || metrics !== null || detail !== null)
                ? " (Showing cached data)"
                : ""}
            </span>
          </div>
          <button
            type="button"
            onClick={() => {
              void loadListAndMetrics();
              if (selectedAwb) void loadDetail(selectedAwb, true);
            }}
            className="rounded border border-[rgba(244,63,94,0.4)] px-2.5 py-0.5 text-[11px] font-semibold text-[#FAFAFA] hover:bg-[rgba(244,63,94,0.2)] min-h-[28px]"
          >
            Retry
          </button>
        </div>
      )}

      <div className="mx-auto flex w-full max-w-[1600px] flex-1 min-h-0 flex-col lg:flex-row">
        {/* LEFT PANE: Compact Queue Sidebar (w-[264px]) */}
        <aside className="flex flex-col border-b border-[#27272A] lg:w-[264px] lg:shrink-0 lg:border-b-0 lg:border-r lg:border-[#27272A] bg-[#09090B] min-h-[340px] lg:min-h-0">
          {/* Sidebar Search + Filter Popover + Sync Icon */}
          <div className="relative shrink-0 border-b border-[#27272A] p-2.5" ref={filterPopoverRef}>
            <div className="flex items-center gap-1.5">
              <div className="relative flex-1 min-w-0">
                <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-[#A1A1AA]" />
                <input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  aria-label="Search shipments by AWB, brand, or customer" placeholder="Search AWB, brand…"
                  className="w-full rounded-md border border-[#27272A] bg-[#18181B] py-1.5 pl-8 pr-2.5 text-xs text-[#FAFAFA] placeholder:text-[#A1A1AA] focus:border-[#14B8A6] focus:outline-none"
                />
              </div>

              <button
                type="button"
                onClick={() => setFilterOpen((o) => !o)}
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
                onClick={handleSyncNow}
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
              <div className="absolute left-2.5 right-2.5 top-12 z-40 rounded-lg border border-[#27272A] bg-[#18181B] p-3 shadow-2xl space-y-2.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-[#FAFAFA]">Filter Queue</span>
                  <div className="flex items-center gap-2">
                    {activeFilterCount > 0 && (
                      <button
                        type="button"
                        onClick={() => {
                          setContactFilter("all");
                          setStatusFilter("all");
                          setReasonFilter("all");
                          setLangFilter("all");
                        }}
                        className="inline-flex min-h-[28px] items-center rounded px-2 text-[11px] font-medium text-[#14B8A6] hover:bg-[#27272A] hover:text-[#2DD4BF]"
                      >
                        Reset
                      </button>
                    )}
                    <button
                      type="button"
                      aria-label="Close filter popover"
                      onClick={() => setFilterOpen(false)}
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
                    onChange={(e) => setContactFilter(e.target.value)}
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
                    onChange={(e) => setStatusFilter(e.target.value)}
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
                    onChange={(e) => setReasonFilter(e.target.value)}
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
                    onChange={(e) => setLangFilter(e.target.value)}
                    className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2 py-1.5 text-xs text-[#F4F4F5] focus:border-[#14B8A6] focus:outline-none"
                  >
                    <option value="all">All Languages</option>
                    <option value="en">English</option>
                    <option value="hinglish">Hinglish</option>
                    <option value="hi">Hindi (हिन्दी)</option>
                    <option value="ta">Tamil (தமிழ்)</option>
                  </select>
                </label>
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
                  onClick={() => handleSelectShipment(s.awb)}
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
                onClick={handleLoadMore}
                disabled={loadingMore}
                className="rounded border border-[#27272A] bg-[#18181B] px-2.5 py-1 text-[10px] font-semibold text-[#F4F4F5] hover:bg-[#27272A] disabled:opacity-50 transition min-h-[28px]"
              >
                {loadingMore ? "Loading…" : `Load More (+${Math.min(LOAD_MORE_STEP, totalMatching - shipments.length)})`}
              </button>
            )}
          </div>
        </aside>

        {/* CENTER PANE: Conversation Stream (flex-1 min-w-0) */}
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

                {/* Right Controls: Single Primary CTA + Voice + Overflow Menu */}
                <div className="flex items-center gap-1.5">
                  {!detail.conversation ? (
                    <button
                      type="button"
                      onClick={() => handleStartOutreach(detail.shipment.awb)}
                      className="rounded-md bg-[#FAFAFA] px-3 py-1.5 text-xs font-semibold text-[#09090B] hover:bg-[#E4E4E7] transition"
                    >
                      Start AI Outreach
                    </button>
                  ) : (
                    <>
                      {!isTerminalChat && (
                        <button
                          type="button"
                          onClick={handleTakeoverToggle}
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
                        onClick={handleVoiceCall}
                        disabled={isOptedOut}
                        title="Preview simulated outbound voice script via browser TTS (no real phone call is placed)"
                        className="inline-flex items-center gap-1.5 rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1.5 text-xs font-medium text-[#F4F4F5] hover:border-[#3F3F46] hover:bg-[#27272A] disabled:opacity-40 transition min-h-[28px]"
                      >
                        <PhoneCall
                          className={`h-3.5 w-3.5 ${voiceRecommended ? "text-[#14B8A6]" : "text-[#A1A1AA]"}`}
                        />{" "}
                        Voice Preview
                      </button>

                      {/* Overflow Menu (Remind/Escalate + Test in Simulator) */}
                      <div className="relative" ref={moreMenuRef}>
                        <button
                          type="button"
                          onClick={() => setMoreMenuOpen((o) => !o)}
                          aria-label="More conversation actions"
                          className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-[#27272A] bg-[#18181B] text-[#F4F4F5] hover:border-[#3F3F46] hover:bg-[#27272A] transition"
                        >
                          <MoreHorizontal className="h-4 w-4" />
                        </button>

                        {moreMenuOpen && (
                          <div className="absolute right-0 top-9 z-40 w-52 rounded-lg border border-[#27272A] bg-[#18181B] p-1 shadow-2xl text-xs">
                            {isOptedOut && (
                              <button
                                type="button"
                                onClick={handleUndoOptOut}
                                className="flex w-full items-center justify-between rounded-md px-2.5 py-2 text-left text-[#FBBF24] hover:bg-[#27272A]"
                              >
                                <span>Reverse Opt-Out (Audited)</span>
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={handleReminder}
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
                                setMoreMenuOpen(false);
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

              {/* Conditional Pending Action Strip (Readable IST Date) */}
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

              {/* Voice Call Playback Banner */}
              {voiceCall && (
                <div className="shrink-0 border-b border-[#27272A] bg-[#18181B] px-4 py-2 text-xs text-[#F4F4F5]">
                  <div className="flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 font-semibold text-[#FAFAFA] tabular-nums">
                      <Volume2 className="h-3.5 w-3.5 text-[#14B8A6]" />
                      Simulated Voice Script (Browser TTS) ({voiceCall.voice_locale}) → {voiceCall.customer_phone_masked}
                    </span>
                    <button
                      type="button"
                      aria-label="Dismiss voice script preview"
                      onClick={() => setVoiceCall(null)}
                      className="inline-flex h-7 w-7 items-center justify-center rounded text-[#A1A1AA] hover:bg-[#27272A] hover:text-[#FAFAFA]"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                  <p className="mt-1 italic text-[#A1A1AA] leading-[1.65]">“{voiceCall.script}”</p>
                </div>
              )}

              {/* Scrollable Transcript (Maximized Breathing Room) */}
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
                          <span
                            className={`font-normal normal-case tabular-nums ${
                              isHuman ? "text-[#A1A1AA]" : "text-[#A1A1AA]"
                            }`}
                          >
                            {formatISTTime(m.created_at)}
                          </span>
                        </div>
                        <div className="whitespace-pre-wrap leading-[1.65]">{m.text}</div>
                      </div>
                    </div>
                  );
                })}

                {sendingReply && (
                  <div className="text-[11px] italic text-[#A1A1AA]">Sending Human Ops reply…</div>
                )}
                
              </div>

              {/* Single-Row Sticky Bottom Human Ops Composer */}
              {detail.conversation && (
                <div className="shrink-0 border-t border-[#27272A] bg-[#111216] px-3 py-2.5">
                  {isOptedOut ? (
                    <div className="rounded-md border border-[#27272A] bg-[#18181B] px-3 py-1.5 text-center text-xs text-[#A1A1AA]">
                      Customer opted out via STOP. Outbound messaging is permanently locked.
                    </div>
                  ) : (
                    <div className="flex items-center gap-2">
                      <input
                        value={chatInput}
                        disabled={sendingReply}
                        onChange={(e) => setChatInput(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && !e.shiftKey) {
                            e.preventDefault();
                            handleHumanReply();
                          }
                        }}
                        title="Sending a manual reply pauses AI auto-replies automatically"
                        aria-label="Type reply as Human Ops" placeholder="Type reply as Human Ops (sending pauses AI automatically)…"
                        className="flex-1 rounded-lg border border-[#27272A] bg-[#18181B] px-3.5 py-2 text-xs text-[#FAFAFA] placeholder:text-[#A1A1AA] focus:border-[#3F3F46] focus:outline-none"
                      />
                      <button
                        type="button"
                        onClick={handleHumanReply}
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

        {/* RIGHT PANE: Full-Height 4-Tab Panel (w-[320px]) */}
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
              {/* 4 Short Single-Line Tabs */}
              <div className="shrink-0 grid grid-cols-4 border-b border-[#27272A] bg-[#09090B] px-1">
                <RightTabButton
                  active={rightTab === "timeline"}
                  onClick={() => setRightTab("timeline")}
                  label="Timeline"
                  count={detail.timeline.length}
                />
                <RightTabButton
                  active={rightTab === "details"}
                  onClick={() => setRightTab("details")}
                  label="Details"
                />
                <RightTabButton
                  active={rightTab === "action"}
                  onClick={() => setRightTab("action")}
                  label="Action"
                />
                <RightTabButton
                  active={rightTab === "outbox"}
                  onClick={() => setRightTab("outbox")}
                  label="Outbox"
                  count={detail.tms_outbox.length}
                />
              </div>

              {/* TAB 1: Timeline (Newest First + Color-Coded Dots + IST) */}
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

              {/* TAB 2: Details (Full Shipment & PII Audit Card) */}
              {rightTab === "details" && (
                <div className="flex-1 min-h-0 overflow-y-auto p-3.5 text-xs space-y-3.5">
                  <div className="flex items-center justify-between gap-2">
                    <span
                      title="Ops sees full details here; LLM prompts & logs replace phone, name, and address units with tokens like [REDACTED_PHONE] and [UNIT_1]."
                      className="inline-flex items-center gap-1 rounded-full border border-[rgba(16,185,129,0.25)] bg-[rgba(16,185,129,0.12)] px-2 py-0.5 text-[10px] font-medium text-[#34D399] cursor-help"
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
                                  onClick={() => handleRevealPhone(detail.shipment.awb)}
                                  className="inline-flex items-center gap-1 rounded border border-[#27272A] bg-[#27272A] px-2 py-1 font-sans text-[10px] font-medium text-[#F4F4F5] hover:bg-[#3F3F46] disabled:opacity-50 transition min-h-[26px]"
                                >
                                  <Eye className="h-3 w-3" /> {revealingPhone ? "…" : "Reveal"}
                                </button>
                              ) : (
                                <button
                                  type="button"
                                  onClick={() => {
                                    const awb = detail.shipment.awb;
                                    if (revealTimersRef.current[awb]) {
                                      clearTimeout(revealTimersRef.current[awb]);
                                      delete revealTimersRef.current[awb];
                                    }
                                    setRevealedPhones((prev) => {
                                      const next = { ...prev };
                                      delete next[awb];
                                      return next;
                                    });
                                  }}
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

                    <DetailRow
                      label="Item"
                      value={detail.shipment.items?.[0]?.name || "Order item"}
                    />
                    <DetailRow
                      label="Attempt"
                      value={`#${detail.shipment.attempt_no}`}
                      valueClass="text-[#FAFAFA] font-semibold tabular-nums"
                    />
                    <DetailRow
                      label="Reason"
                      value={formatReason(detail.shipment.reason_code)}
                    />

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

              {/* TAB 3: Manual TMS Action */}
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
                          onClick={() => {
                            setManualAction(act);
                            setManualError(null);
                            setConfirmRtoArmed(false);
                          }}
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

                  {manualAction === "reattempt" && (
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
                            setManualDate(nextDate);
                            setManualError(null);
                            const open = getAvailableIstSlotsForDate(nextDate);
                            if (open.length > 0 && !open.includes(manualSlot)) {
                              setManualSlot(open[0]);
                            }
                          }}
                          className="flex-1 rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1.5 text-[#FAFAFA] tabular-nums focus:border-[#14B8A6] focus:outline-none"
                        />
                        <select
                          aria-label="Re-attempt delivery time slot"
                          value={manualSlot}
                          onChange={(e) => {
                            setManualSlot(e.target.value as DeliverySlot);
                            setManualError(null);
                          }}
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
                      <p className="text-[11px] text-[#A1A1AA]">
                        Today to +3 days IST, Mon–Sat only (Sundays &amp; passed same-day slots are blocked).
                      </p>
                    </div>
                  )}

                  {manualAction === "address_update" && (
                    <div className="space-y-2">
                      <input
                        value={manualLine1}
                        onChange={(e) => setManualLine1(e.target.value)}
                        aria-label="House number and street address" placeholder="Flat / House No., Building, Street…"
                        className="w-full rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1.5 text-[#FAFAFA] placeholder:text-[#A1A1AA] focus:border-[#14B8A6] focus:outline-none"
                      />
                      <div className="flex gap-2">
                        <input
                          value={manualLandmark}
                          onChange={(e) => setManualLandmark(e.target.value)}
                          aria-label="Nearby landmark" placeholder="Nearby landmark"
                          className="flex-1 rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1.5 text-[#FAFAFA] placeholder:text-[#A1A1AA] focus:border-[#14B8A6] focus:outline-none"
                        />
                        <input
                          value={manualPincode}
                          onChange={(e) => setManualPincode(e.target.value)}
                          aria-label="6-digit pincode" maxLength={6} placeholder="6-digit pin"
                          className="w-24 rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1.5 text-[#FAFAFA] placeholder:text-[#A1A1AA] tabular-nums focus:border-[#14B8A6] focus:outline-none"
                        />
                      </div>
                      <p className="text-[11px] text-[#A1A1AA]">
                        Verified against live TMS pincode serviceability before saving.
                      </p>
                    </div>
                  )}

                  {manualAction === "prepaid" && (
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
                    onClick={handleManualAction}
                    disabled={manualSubmitting || (isOptedOut && manualAction !== "rto")}
                    className={`w-full rounded-md py-2 font-semibold transition disabled:opacity-50 ${
                      manualAction === "rto"
                        ? "bg-[#E11D48] text-[#FAFAFA] hover:bg-[#F43F5E]"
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

              {/* TAB 4: Outbox */}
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
      className={`rounded-md px-1.5 py-0.5 transition ${
        active
          ? "bg-[rgba(20,184,166,0.12)] ring-1 ring-[rgba(20,184,166,0.28)]"
          : "hover:bg-[#18181B]"
      }`}
    >
      {inner}
    </button>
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