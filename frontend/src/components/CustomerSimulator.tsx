"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Bot,
  Headset,
  Lock,
  PlusCircle,
  Search,
  Send,
  Shuffle,
  Sparkles,
  UserRound,
  Users,
} from "lucide-react";
import {
  api,
  ApiError,
  ChatMessage,
  formatISTTime,
  formatLanguageLabel,
  formatReason,
  ShipmentSummary,
} from "@/lib/api";

const QUICK_TESTS = [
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

const PRESET_NAMES_BY_LANG: Record<string, string[]> = {
  hinglish: ["Aarav Sharma", "Rohan Mehta", "Neha Kapoor", "Vikram Malhotra"],
  en: ["Priya Nair", "Siddharth Menon", "Ananya Iyer", "Kabir Khanna"],
  hi: ["Rajesh Verma", "Pooja Tiwari", "Amit Srivastava", "Sunita Gupta"],
  ta: ["Karthik Subramanian", "Divya Krishnan", "Arjun Natarajan", "Meenakshi Sundaram"],
};

const ALL_PRESET_NAMES = new Set(Object.values(PRESET_NAMES_BY_LANG).flat());

interface Props {
  activeConvId: string | null;
  activeAwb: string | null;
  isOpsAuthenticated?: boolean;
  onSelectConv: (convId: string, awb: string) => void;
  onClearConv?: () => void;
}

export default function CustomerSimulator({
  activeConvId,
  activeAwb,
  isOpsAuthenticated = false,
  onSelectConv,
  onClearConv,
}: Props) {
  const [customers, setCustomers] = useState<ShipmentSummary[]>([]);
  const [totalCustomers, setTotalCustomers] = useState(0);
  const [customerSearch, setCustomerSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [loadingCustomers, setLoadingCustomers] = useState(false);
  const [loadingMoreCustomers, setLoadingMoreCustomers] = useState(false);
  const [switchingAwb, setSwitchingAwb] = useState<string | null>(null);

  const [reasonCode, setReasonCode] = useState("ADDRESS_ISSUE");
  const [language, setLanguage] = useState("hinglish");
  const [customerName, setCustomerName] = useState(PRESET_NAMES_BY_LANG.hinglish[0]);
  const [creating, setCreating] = useState(false);

  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [meta, setMeta] = useState<{
    brand: string;
    reason_code: string;
    cod_amount: number;
    status: string;
    mode: "ai" | "human";
    opted_out: boolean;
  } | null>(null);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pollWarning, setPollWarning] = useState<string | null>(null);

  const sendingRef = useRef(false);
  const tempSeqRef = useRef(0);
  const nameIdxRef = useRef(0);
  const chatScrollRef = useRef<HTMLDivElement | null>(null);
  const prevMsgCountRef = useRef(0);
  const prevConvIdRef = useRef<string | null>(null);
  const forceScrollNextRef = useRef(false);

  // Debounce server-side customer search (AUD-40)
  useEffect(() => {
    const t = setTimeout(() => setDebouncedSearch(customerSearch.trim()), 300);
    return () => clearTimeout(t);
  }, [customerSearch]);

  const refreshCustomers = useCallback(
    async (query = debouncedSearch) => {
      if (!isOpsAuthenticated) {
        setCustomers([]);
        setTotalCustomers(0);
        return;
      }
      setLoadingCustomers(true);
      try {
        const res = await api.listShipments({
          limit: "100",
          ...(query ? { q: query } : {}),
        });
        setCustomers(res.items);
        setTotalCustomers(res.total_matching ?? res.count);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load customer list.");
      } finally {
        setLoadingCustomers(false);
      }
    },
    [debouncedSearch, isOpsAuthenticated]
  );

  useEffect(() => {
    let cancelled = false;
    if (!isOpsAuthenticated) {
      Promise.resolve().then(() => {
        if (!cancelled) {
          setCustomers([]);
          setTotalCustomers(0);
        }
      });
      return () => {
        cancelled = true;
      };
    }
    api
      .listShipments({
        limit: "100",
        ...(debouncedSearch ? { q: debouncedSearch } : {}),
      })
      .then((res) => {
        if (cancelled) return;
        setCustomers(res.items);
        setTotalCustomers(res.total_matching ?? res.count);
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load customer list.");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [debouncedSearch, isOpsAuthenticated]);

  const handleLoadMoreCustomers = async () => {
    if (!isOpsAuthenticated || loadingMoreCustomers || customers.length >= totalCustomers) return;
    setLoadingMoreCustomers(true);
    try {
      const res = await api.listShipments({
        limit: "100",
        offset: String(customers.length),
        ...(debouncedSearch ? { q: debouncedSearch } : {}),
      });
      setCustomers((prev) => {
        const seen = new Set(prev.map((x) => x.awb));
        return [...prev, ...res.items.filter((x) => !seen.has(x.awb))];
      });
      setTotalCustomers(res.total_matching ?? totalCustomers);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load more customers.");
    } finally {
      setLoadingMoreCustomers(false);
    }
  };

  const loadThread = useCallback(async (convId: string, force = false) => {
    if (!force && sendingRef.current) return;
    const data = await api.getChatThread(convId);
    if (!force && sendingRef.current) return;
    setPollWarning(null);
    setMessages(data.messages);
    setMeta({
      brand: data.brand,
      reason_code: data.reason_code,
      cod_amount: data.cod_amount,
      status: data.status,
      mode: data.mode,
      opted_out: data.opted_out,
    });
  }, []);

  useEffect(() => {
    let cancelled = false;
    Promise.resolve().then(() => {
      if (cancelled) return;
      setInput("");
      setMessages([]);
      setMeta(null);
      setError(null);
      setPollWarning(null);
    });
    if (!activeConvId) {
      return () => {
        cancelled = true;
      };
    }
    api
      .getChatThread(activeConvId)
      .then((data) => {
        if (cancelled) return;
        setError(null);
        setPollWarning(null);
        setMessages(data.messages);
        setMeta({
          brand: data.brand,
          reason_code: data.reason_code,
          cod_amount: data.cod_amount,
          status: data.status,
          mode: data.mode,
          opted_out: data.opted_out,
        });
      })
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiError && (err.status === 401 || err.status === 404)) {
          setMessages([]);
          setMeta(null);
          onClearConv?.();
          setError("Previous chat session expired or was not found. Mint a fresh sandbox NDR to continue.");
          return;
        }
        setError(err instanceof Error ? err.message : "Failed to load chat thread.");
      });

    const t = setInterval(() => {
      if (!sendingRef.current) {
        loadThread(activeConvId).catch((err) => {
          if (cancelled) return;
          if (err instanceof ApiError && (err.status === 401 || err.status === 404)) {
            onClearConv?.();
            setPollWarning(null);
            setError("Chat session expired. Mint a new sandbox NDR or sign in as Ops to resume.");
            return;
          }
          setPollWarning(
            err instanceof Error
              ? `Live refresh failed: ${err.message} (showing cached messages)`
              : "Live refresh failed (showing cached messages)."
          );
        });
      }
    }, 3500);
    return () => {
      cancelled = true;
      clearInterval(t);
    };
  }, [activeConvId, loadThread, onClearConv]);

  // Smart container-only scroll: never hijacks page or jumps while reading history (AUD-24)
  useEffect(() => {
    const el = chatScrollRef.current;
    const convChanged = prevConvIdRef.current !== activeConvId;
    const msgAdded = messages.length > prevMsgCountRef.current;

    prevConvIdRef.current = activeConvId;
    prevMsgCountRef.current = messages.length;

    if (!el) return;
    if (convChanged || forceScrollNextRef.current) {
      forceScrollNextRef.current = false;
      el.scrollTop = el.scrollHeight;
      return;
    }
    if (msgAdded) {
      const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
      if (distanceFromBottom < 140) {
        el.scrollTop = el.scrollHeight;
      }
    }
  }, [activeConvId, messages.length]);

  const activeCustomer = useMemo(
    () => customers.find((c) => c.awb === activeAwb) ?? null,
    [customers, activeAwb]
  );

  const handleSelectExistingCustomer = async (awb: string) => {
    if (!awb) return;
    const target = customers.find((c) => c.awb === awb);
    if (!target) return;

    setError(null);
    forceScrollNextRef.current = true;
    if (target.conversation_id) {
      onSelectConv(target.conversation_id, target.awb);
      return;
    }

    setSwitchingAwb(awb);
    try {
      const started = await api.startChatForAwb(awb);
      onSelectConv(started.conversation_id, started.awb);
      await Promise.all([loadThread(started.conversation_id, true), refreshCustomers()]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not open customer chat.");
    } finally {
      setSwitchingAwb(null);
    }
  };

  const handleLanguageChange = (nextLang: string) => {
    setLanguage(nextLang);
    if (ALL_PRESET_NAMES.has(customerName.trim()) || !customerName.trim()) {
      const pool = PRESET_NAMES_BY_LANG[nextLang] ?? PRESET_NAMES_BY_LANG.en;
      nameIdxRef.current = (nameIdxRef.current + 1) % pool.length;
      setCustomerName(pool[nameIdxRef.current]);
    }
  };

  const handleCyclePresetName = () => {
    const pool = PRESET_NAMES_BY_LANG[language] ?? PRESET_NAMES_BY_LANG.en;
    nameIdxRef.current = (nameIdxRef.current + 1) % pool.length;
    setCustomerName(pool[nameIdxRef.current]);
  };

  const handleCreateLiveNdr = async () => {
    setCreating(true);
    setError(null);
    forceScrollNextRef.current = true;
    try {
      const nameToUse = customerName.trim() || PRESET_NAMES_BY_LANG.en[0];
      const res = await api.createSandboxNdrChat(reasonCode, language, nameToUse);
      onSelectConv(res.conversation_id, res.awb);
      await Promise.all([loadThread(res.conversation_id, true), refreshCustomers()]);
      handleCyclePresetName();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to create sandbox NDR.");
    } finally {
      setCreating(false);
    }
  };

  const sendText = async (text: string) => {
    const trimmed = text.trim();
    if (!activeConvId || !trimmed || sendingRef.current) return;

    tempSeqRef.current += 1;
    const tempId = `temp-${tempSeqRef.current}`;
    const optimisticMsg: ChatMessage = {
      id: tempId,
      sender: "customer",
      text: trimmed,
      created_at: new Date().toISOString(),
    };

    sendingRef.current = true;
    forceScrollNextRef.current = true;
    setSending(true);
    setError(null);
    setInput("");
    setMessages((prev) => [...prev, optimisticMsg]);

    try {
      await api.sendCustomerMessage(activeConvId, trimmed);
      await loadThread(activeConvId, true);
    } catch (e) {
      setMessages((prev) => prev.filter((m) => m.id !== tempId));
      setInput(trimmed);
      setError(e instanceof Error ? e.message : "Failed to send message.");
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  };

  return (
    <div className="grid grid-cols-1 gap-3.5 lg:grid-cols-12 lg:h-full">
      {/* Left: Customer Switcher (Ops-authenticated only) & Live Sandbox NDR Minter */}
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
                onChange={(e) => setCustomerSearch(e.target.value)}
                placeholder="Search all customers by name, AWB, brand…"
                className="w-full rounded-md border border-[#27272A] bg-[#09090B] py-1.5 pl-8 pr-2.5 text-xs text-[#FAFAFA] placeholder:text-[#A1A1AA] focus:border-[#14B8A6] focus:outline-none"
              />
            </div>

            <select
              aria-label="Select live customer conversation"
              value={activeAwb || ""}
              disabled={Boolean(switchingAwb)}
              onChange={(e) => handleSelectExistingCustomer(e.target.value)}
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
                  onClick={handleLoadMoreCustomers}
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
                  onChange={(e) => setReasonCode(e.target.value)}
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
                  onChange={(e) => handleLanguageChange(e.target.value)}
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
                  onChange={(e) => setCustomerName(e.target.value)}
                  className="flex-1 rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-1.5 text-[#FAFAFA] focus:border-[#14B8A6] focus:outline-none"
                />
                <button
                  type="button"
                  onClick={handleCyclePresetName}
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
              onClick={handleCreateLiveNdr}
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
                onClick={() => sendText(qt.text)}
                className="rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-1 text-[11px] font-medium text-[#E4E4E7] hover:border-[#14B8A6] hover:text-[#2DD4BF] disabled:opacity-40 transition min-h-[28px]"
              >
                {qt.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Right: Customer WhatsApp Chat Frame */}
      <div className="lg:col-span-8 flex min-h-[520px] lg:min-h-0">
        <div className="w-full rounded-xl border border-[#27272A] bg-[#111216] overflow-hidden flex flex-col">
          {/* Header */}
          <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 border-b border-[#27272A] bg-[#18181B] px-4 py-2.5">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2 text-xs font-semibold text-[#FAFAFA]">
                <span>
                  {activeCustomer
                    ? `${activeCustomer.customer_name} · WhatsApp`
                    : "Dellivery Support · WhatsApp"}
                </span>
                {meta && (
                  <span
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-medium ${
                      meta.mode === "human"
                        ? "border-[rgba(245,158,11,0.3)] bg-[rgba(245,158,11,0.12)] text-[#FBBF24]"
                        : "border-[rgba(20,184,166,0.3)] bg-[rgba(20,184,166,0.12)] text-[#2DD4BF]"
                    }`}
                  >
                    {meta.mode === "human" ? (
                      <>
                        <Headset className="h-3 w-3" /> Human Ops Replying
                      </>
                    ) : (
                      <>
                        <Bot className="h-3 w-3" /> Dellivery AI Active
                      </>
                    )}
                  </span>
                )}
              </div>
              <div className="mt-0.5 truncate text-[11px] text-[#A1A1AA] tabular-nums">
                {activeAwb && meta
                  ? `${activeAwb} · ${meta.brand} · ${formatReason(meta.reason_code)} · ${formatLanguageLabel(
                      activeCustomer?.language || language
                    )} · COD ₹${meta.cod_amount}`
                  : "Mint a fresh sandbox NDR on the left to start chatting"}
              </div>
            </div>

            {meta && (
              <span className="rounded-md border border-[#27272A] bg-[#09090B] px-2 py-0.5 text-[10px] font-semibold uppercase text-[#E4E4E7]">
                {meta.status.replaceAll("_", " ")}
              </span>
            )}
          </div>

          {(error || pollWarning) && (
            <div
              role="alert"
              className="shrink-0 flex items-center justify-between gap-2 border-b border-[rgba(244,63,94,0.3)] bg-[rgba(244,63,94,0.12)] px-4 py-2 text-xs text-[#FDA4AF]"
            >
              <div className="flex items-center gap-2">
                <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                <span>{error || pollWarning}</span>
              </div>
              {(activeConvId || isOpsAuthenticated) && (
                <button
                  type="button"
                  onClick={() => {
                    setError(null);
                    if (isOpsAuthenticated) void refreshCustomers();
                    if (activeConvId) {
                      loadThread(activeConvId, true).catch((err) => {
                        setError(err instanceof Error ? err.message : "Retry failed.");
                      });
                    }
                  }}
                  className="shrink-0 rounded border border-[rgba(244,63,94,0.4)] px-2 py-0.5 text-[11px] font-medium text-[#FAFAFA] hover:bg-[rgba(244,63,94,0.2)] min-h-[26px]"
                >
                  Retry
                </button>
              )}
            </div>
          )}

          {/* Chat Thread (container-only scroll ref — AUD-24) */}
          <div ref={chatScrollRef} className="flex-1 min-h-0 space-y-2.5 overflow-y-auto p-4">
            {!activeConvId ? (
              <div className="mx-auto mt-16 max-w-sm rounded-xl border border-[#27272A] bg-[#18181B] p-4 text-center text-xs text-[#A1A1AA]">
                Click <strong className="text-[#FAFAFA]">Mint Live NDR &amp; Start Chat</strong> on the left to simulate a customer conversation.
              </div>
            ) : (
              messages.map((m) => {
                const isCustomer = m.sender === "customer";
                const isHuman = m.sender === "human_ops";
                return (
                  <div key={m.id} className={`flex ${isCustomer ? "justify-end" : "justify-start"}`}>
                    <div
                      className={`max-w-[82%] rounded-xl border px-3.5 py-2 text-xs shadow-sm ${
                        isCustomer
                          ? "rounded-tr-sm border-[#27272A] bg-[#18181B] text-[#FAFAFA]"
                          : isHuman
                          ? "rounded-tl-sm border-[rgba(245,158,11,0.3)] bg-[rgba(245,158,11,0.08)] text-[#FAFAFA]"
                          : "rounded-tl-sm border-[rgba(20,184,166,0.28)] bg-[rgba(20,184,166,0.08)] text-[#F4F4F5]"
                      }`}
                    >
                      <div className="mb-1 flex items-center justify-between gap-4 text-[10px] font-semibold uppercase tracking-wider">
                        <span
                          className={`flex items-center gap-1 ${
                            isCustomer
                              ? "text-[#D4D4D8]"
                              : isHuman
                              ? "text-[#FBBF24]"
                              : "text-[#2DD4BF]"
                          }`}
                        >
                          {isCustomer ? (
                            <>
                              <UserRound className="h-3 w-3" /> {activeCustomer?.customer_name || "Customer"}
                            </>
                          ) : isHuman ? (
                            <>
                              <Headset className="h-3 w-3" /> Human Ops
                            </>
                          ) : (
                            <>
                              <Bot className="h-3 w-3" /> Dellivery AI
                            </>
                          )}
                        </span>
                        <span className="font-normal normal-case text-[#A1A1AA] tabular-nums">
                          {formatISTTime(m.created_at)}
                        </span>
                      </div>
                      <div className="whitespace-pre-wrap leading-relaxed">{m.text}</div>
                    </div>
                  </div>
                );
              })
            )}

            {meta?.mode === "human" && !meta.opted_out && (
              <div className="rounded-lg border border-[rgba(245,158,11,0.3)] bg-[rgba(245,158,11,0.08)] px-3 py-2 text-center text-[11px] text-[#FBBF24]">
                Human Ops Agent has taken over — AI auto-replies are paused. Reply from{" "}
                <strong>Ops Desk</strong> or click <strong>Hand Back to AI</strong>.
              </div>
            )}

            {sending && meta?.mode !== "human" && (
              <div className="text-xs italic text-[#2DD4BF]">
                Dellivery AI is typing &amp; checking TMS…
              </div>
            )}
          </div>

          {/* Customer Message Input */}
          <div className="shrink-0 border-t border-[#27272A] bg-[#09090B] p-3 flex gap-2">
            <input
              aria-label="Type customer message"
              maxLength={4000}
              value={input}
              disabled={!activeConvId || sending}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  sendText(input);
                }
              }}
              placeholder={
                meta?.opted_out
                  ? "Opted out — send another message to verify silence…"
                  : "Type as Customer (English, Hinglish, हिन्दी, தமிழ்)…"
              }
              className="flex-1 rounded-md border border-[#27272A] bg-[#18181B] px-3 py-2 text-xs text-[#FAFAFA] placeholder:text-[#A1A1AA] focus:border-[#14B8A6] focus:outline-none disabled:opacity-50"
            />
            <button
              type="button"
              aria-label="Send customer message"
              onClick={() => sendText(input)}
              disabled={!activeConvId || !input.trim() || sending}
              className="inline-flex items-center justify-center rounded-md bg-[#14B8A6] px-3.5 py-2 text-[#09090B] font-semibold hover:bg-[#2DD4BF] disabled:opacity-40 transition min-h-[32px] min-w-[36px]"
            >
              <Send className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
