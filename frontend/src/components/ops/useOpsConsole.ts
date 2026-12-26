"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  ChatMessage,
  DeliverySlot,
  formatActionLabel,
  formatISODateShort,
  formatISTTime,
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

export const PAGE_SIZE = 50;
export const LOAD_MORE_STEP = 100;
const PHONE_REVEAL_TTL_MS = 60_000;

export type ManualActionType = "reattempt" | "address_update" | "prepaid" | "rto";
export type RightPanelTab = "timeline" | "details" | "action" | "outbox";

export type ChatFeedItem =
  | { kind: "msg"; id: string; at: number; msg: ChatMessage }
  | { kind: "divider"; id: string; at: number; label: string; tone: "amber" | "teal" | "rose" };

export function useOpsConsole() {
  const [metrics, setMetrics] = useState<OpsMetrics | null>(null);
  const [shipments, setShipments] = useState<ShipmentSummary[]>([]);
  const [totalMatching, setTotalMatching] = useState(0);
  const [initialLoading, setInitialLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);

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
  const [rightTab, setRightTab] = useState<RightPanelTab>("timeline");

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

  const [revealedPhones, setRevealedPhones] = useState<Record<string, string>>({});
  const revealTimersRef = useRef<Record<string, ReturnType<typeof setTimeout>>>({});
  const tempSeqRef = useRef(0);
  const [revealingPhone, setRevealingPhone] = useState(false);

  const [voiceCall, setVoiceCall] = useState<VoiceCallResponse | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [mutationError, setMutationError] = useState<string | null>(null);
  const [undoOptOutOpen, setUndoOptOutOpen] = useState(false);
  const [undoOptOutReason, setUndoOptOutReason] = useState("");
  const [undoOptOutError, setUndoOptOutError] = useState<string | null>(null);
  const [undoOptOutSubmitting, setUndoOptOutSubmitting] = useState(false);
  const toastTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const selectedAwbRef = useRef<string | null>(selectedAwb);
  const detailReqSeqRef = useRef(0);
  const shipmentIdByAwbRef = useRef<Record<string, string>>({});

  const [manualAction, setManualAction] = useState<ManualActionType>("reattempt");
  const [manualDate, setManualDate] = useState<string>(getDefaultIstReattemptDate);
  const [manualSlot, setManualSlot] = useState<DeliverySlot>("evening");
  const [manualLine1, setManualLine1] = useState("");
  const [manualLandmark, setManualLandmark] = useState("");
  const [manualPincode, setManualPincode] = useState("");
  const [manualError, setManualError] = useState<string | null>(null);
  const [confirmRtoArmed, setConfirmRtoArmed] = useState(false);
  const [manualSubmitting, setManualSubmitting] = useState(false);

  const flash = useCallback((msg: string) => {
    setToast(msg);
    if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
    toastTimerRef.current = setTimeout(() => setToast(null), 4000);
  }, []);

  const resolveShipmentRef = useCallback((awb: string) => {
    return shipmentIdByAwbRef.current[awb] || awb;
  }, []);

  const stopVoiceSpeech = useCallback(() => {
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch {}
    }
  }, []);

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
        for (const item of list.items) {
          shipmentIdByAwbRef.current[item.awb] = item.id;
        }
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

  const loadDetail = useCallback(
    async (awb: string, force = false) => {
      if (!force && sendingRef.current) return;
      const reqSeq = ++detailReqSeqRef.current;
      try {
        const d = await api.getShipmentDetail(resolveShipmentRef(awb));
        if (selectedAwbRef.current !== awb || reqSeq !== detailReqSeqRef.current) return;
        if (!force && sendingRef.current) return;
        shipmentIdByAwbRef.current[d.shipment.awb] = d.shipment.id;
        setDetail(d);
        setDetailError(null);
        setDetailStale(false);
      } catch (err) {
        if (selectedAwbRef.current !== awb || reqSeq !== detailReqSeqRef.current) return;
        setDetailStale(true);
        setDetailError(err instanceof Error ? err.message : `Failed to load shipment ${awb}.`);
      }
    },
    [resolveShipmentRef]
  );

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
        for (const item of list.items) {
          shipmentIdByAwbRef.current[item.awb] = item.id;
        }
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
    selectedAwbRef.current = selectedAwb;
    let cancelled = false;
    if (!selectedAwb) {
      Promise.resolve().then(() => {
        if (!cancelled) {
          setDetail(null);
          setDetailError(null);
          setDetailStale(false);
        }
      });
      return () => {
        cancelled = true;
      };
    }
    const reqSeq = ++detailReqSeqRef.current;
    api
      .getShipmentDetail(resolveShipmentRef(selectedAwb))
      .then((d) => {
        if (!cancelled && reqSeq === detailReqSeqRef.current && selectedAwbRef.current === selectedAwb) {
          shipmentIdByAwbRef.current[d.shipment.awb] = d.shipment.id;
          setDetail(d);
          setDetailError(null);
          setDetailStale(false);
        }
      })
      .catch((err) => {
        if (!cancelled && reqSeq === detailReqSeqRef.current && selectedAwbRef.current === selectedAwb) {
          setDetailStale(true);
          setDetailError(err instanceof Error ? err.message : `Failed to load shipment ${selectedAwb}.`);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [selectedAwb, resolveShipmentRef]);

  useEffect(() => {
    const timers = revealTimersRef.current;
    return () => {
      Object.values(timers).forEach((t) => clearTimeout(t));
      if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
      stopVoiceSpeech();
    };
  }, [stopVoiceSpeech]);

  useEffect(() => {
    const t = setInterval(() => {
      loadListAndMetrics();
      if (selectedAwb && !sendingRef.current) {
        loadDetail(selectedAwb, false);
      }
    }, 6000);
    return () => clearInterval(t);
  }, [loadListAndMetrics, loadDetail, selectedAwb]);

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
    const handlePopState = () => {
      const nextAwb = new URLSearchParams(window.location.search).get("awb");
      selectedAwbRef.current = nextAwb;
      setSelectedAwb(nextAwb);
      setDetail(null);
      setDetailError(null);
      setDetailStale(false);
      setMutationError(null);
      setChatInput("");
      setManualLine1("");
      setManualLandmark("");
      setManualPincode("");
      setManualError(null);
      setManualAction("reattempt");
      setManualDate(getDefaultIstReattemptDate());
      setManualSlot("evening");
      setVoiceCall(null);
      stopVoiceSpeech();
      setConfirmRtoArmed(false);
      setUndoOptOutOpen(false);
      setUndoOptOutReason("");
      setUndoOptOutError(null);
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
  }, [stopVoiceSpeech]);

  // Derived conversation state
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

  const handleSelectShipment = (awb: string) => {
    const changed = awb !== selectedAwb;
    if (changed) {
      selectedAwbRef.current = awb;
      setDetail(null);
      setDetailError(null);
      setDetailStale(false);
      setMutationError(null);
      setChatInput("");
      setManualLine1("");
      setManualLandmark("");
      setManualPincode("");
      setManualError(null);
      setManualAction("reattempt");
      setManualDate(getDefaultIstReattemptDate());
      setManualSlot("evening");
      setUndoOptOutOpen(false);
      setUndoOptOutReason("");
      setUndoOptOutError(null);
    }
    setSelectedAwb(awb);
    setVoiceCall(null);
    stopVoiceSpeech();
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
      const res = await api.revealPhone(resolveShipmentRef(awb));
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
      setMutationError(e instanceof Error ? e.message : "Could not reveal phone number.");
    } finally {
      setRevealingPhone(false);
    }
  };

  const handleHidePhone = (awb: string) => {
    if (revealTimersRef.current[awb]) {
      clearTimeout(revealTimersRef.current[awb]);
      delete revealTimersRef.current[awb];
    }
    setRevealedPhones((prev) => {
      const next = { ...prev };
      delete next[awb];
      return next;
    });
  };

  const handleSyncNow = async () => {
    setSyncing(true);
    try {
      const res = await api.syncNow(2, false);
      setLastSyncedAt(new Date().toISOString());
      flash(`Pulled ${res.ingested} latest NDRs from TMS sandbox`);
      await loadListAndMetrics();
    } catch (e) {
      setMutationError(e instanceof Error ? e.message : "Sync failed");
    } finally {
      setSyncing(false);
    }
  };

  const handleStartOutreach = async (awb: string) => {
    try {
      await api.startChatForAwb(resolveShipmentRef(awb));
      flash(`AI WhatsApp outreach started for ${awb}`);
      await loadListAndMetrics();
      await loadDetail(awb, true);
    } catch (e) {
      setMutationError(e instanceof Error ? e.message : "Could not start outreach");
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
      setMutationError(e instanceof Error ? e.message : "Could not change takeover mode.");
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
      setMutationError(e instanceof Error ? e.message : "Reply failed");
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
      setMutationError(e instanceof Error ? e.message : "Failed to send reminder.");
    }
  };

  const handleOpenUndoOptOut = () => {
    setMoreMenuOpen(false);
    setUndoOptOutReason("");
    setUndoOptOutError(null);
    setUndoOptOutOpen(true);
  };

  const handleSubmitUndoOptOut = async () => {
    if (!detail?.conversation) return;
    const trimmed = undoOptOutReason.trim();
    if (trimmed.length < 3) {
      setUndoOptOutError("Please enter an explicit customer re-consent reason (at least 3 characters).");
      return;
    }
    setUndoOptOutSubmitting(true);
    setUndoOptOutError(null);
    try {
      await api.undoOptOut(detail.conversation.id, trimmed);
      setUndoOptOutOpen(false);
      setUndoOptOutReason("");
      flash("Opt-out reversed (audit logged)");
      await loadDetail(detail.shipment.awb, true);
      await loadListAndMetrics();
    } catch (e) {
      setUndoOptOutError(e instanceof Error ? e.message : "Could not reverse opt-out.");
    } finally {
      setUndoOptOutSubmitting(false);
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
      setMutationError(e instanceof Error ? e.message : "Voice preview blocked");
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
      const res = await api.manualTmsAction(detail.shipment.id || detail.shipment.awb, payload);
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

  const chatFeed = useMemo<ChatFeedItem[]>(() => {
    if (!detail) return [];
    const items: ChatFeedItem[] = detail.messages.map((m) => ({
      kind: "msg",
      id: m.id,
      at: m.created_at ? new Date(m.created_at).getTime() : 0,
      msg: m,
    }));

    const dividerEvents = new Set([
      "human_takeover",
      "ai_resumed",
      "voice_call_simulated",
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
  }, [detail]);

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
      return { label: "Opted Out", cls: "border-[#27272A] bg-[#18181B] text-[#A1A1AA]", dot: "bg-[#71717A]" };
    }
    if (isClosedAbuse) {
      return { label: "Closed", cls: "border-[#27272A] bg-[#18181B] text-[#A1A1AA]", dot: "bg-[#71717A]" };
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
      return { amber: isEscalated, text: `${prefix}: Address missing ${missing.join(", ")}` };
    }
    if (action === "prepaid") {
      return { amber: isEscalated, text: `${prefix}: Switch COD → Prepaid UPI link` };
    }
    if (action === "rto") {
      return { amber: isEscalated, text: `${prefix}: Confirm Return (RTO)` };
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

  const retryAll = () => {
    void loadListAndMetrics();
    if (selectedAwb) void loadDetail(selectedAwb, true);
  };

  return {
    metrics,
    shipments,
    totalMatching,
    initialLoading,
    loadingMore,
    queueError,
    combinedErrors,
    anyStale,
    selectedAwb,
    detail,
    rightTab,
    setRightTab,
    statusFilter,
    setStatusFilter,
    contactFilter,
    setContactFilter,
    reasonFilter,
    setReasonFilter,
    langFilter,
    setLangFilter,
    search,
    setSearch,
    filterOpen,
    setFilterOpen,
    syncing,
    lastSyncedAt,
    moreMenuOpen,
    setMoreMenuOpen,
    chatInput,
    setChatInput,
    sendingReply,
    chatScrollRef,
    filterPopoverRef,
    moreMenuRef,
    revealedPhones,
    revealingPhone,
    voiceCall,
    dismissVoiceCall: () => {
      stopVoiceSpeech();
      setVoiceCall(null);
    },
    toast,
    mutationError,
    dismissMutationError: () => setMutationError(null),
    undoOptOutOpen,
    setUndoOptOutOpen,
    undoOptOutReason,
    setUndoOptOutReason,
    undoOptOutError,
    undoOptOutSubmitting,
    manualAction,
    setManualAction,
    manualDate,
    setManualDate,
    manualSlot,
    setManualSlot,
    manualLine1,
    setManualLine1,
    manualLandmark,
    setManualLandmark,
    manualPincode,
    setManualPincode,
    manualError,
    setManualError,
    confirmRtoArmed,
    setConfirmRtoArmed,
    manualSubmitting,
    chatFeed,
    isEscalated,
    isOptedOut,
    isClosedAbuse: Boolean(isClosedAbuse),
    isResolved,
    isTerminalChat,
    chatStatusBadge,
    pendingStateBanner,
    reminderAlreadySent,
    voiceRecommended,
    activeFilterCount,
    lowSample,
    uncontactedCount,
    dateBounds,
    availableSlotsForManualDate,
    showDetailSkeleton,
    retryAll,
    handleSelectShipment,
    handleLoadMore,
    handleRevealPhone,
    handleHidePhone,
    handleSyncNow,
    handleStartOutreach,
    handleTakeoverToggle,
    handleHumanReply,
    handleReminder,
    handleOpenUndoOptOut,
    handleSubmitUndoOptOut,
    handleVoiceCall,
    handleManualAction,
  };
}
