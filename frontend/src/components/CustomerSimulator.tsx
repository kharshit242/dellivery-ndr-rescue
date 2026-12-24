"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Bot,
  Headset,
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
  onSelectConv: (convId: string, awb: string) => void;
}

export default function CustomerSimulator({ activeConvId, activeAwb, onSelectConv }: Props) {
  const [customers, setCustomers] = useState<ShipmentSummary[]>([]);
  const [customerSearch, setCustomerSearch] = useState("");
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

  const sendingRef = useRef(false);
  const tempSeqRef = useRef(0);
  const nameIdxRef = useRef(0);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const refreshCustomers = useCallback(async () => {
    const res = await api.listShipments({ limit: "50" });
    setCustomers(res.items);
  }, []);

  useEffect(() => {
    let cancelled = false;
    api
      .listShipments({ limit: "50" })
      .then((res) => {
        if (!cancelled) setCustomers(res.items);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  const loadThread = useCallback(async (convId: string, force = false) => {
    if (!force && sendingRef.current) return;
    const data = await api.getChatThread(convId);
    if (!force && sendingRef.current) return;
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
    if (!activeConvId) return;
    let cancelled = false;
    api
      .getChatThread(activeConvId)
      .then((data) => {
        if (cancelled) return;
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
      .catch(() => {});

    const t = setInterval(() => {
      if (!sendingRef.current) {
        loadThread(activeConvId).catch(() => {});
      }
    }, 3500);
    return () => {
      cancelled = true;
      clearInterval(t);
    };
  }, [activeConvId, loadThread]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, sending]);

  const filteredCustomers = useMemo(() => {
    const q = customerSearch.trim().toLowerCase();
    if (!q) return customers;
    return customers.filter(
      (c) =>
        c.customer_name.toLowerCase().includes(q) ||
        c.awb.toLowerCase().includes(q) ||
        c.brand.toLowerCase().includes(q)
    );
  }, [customers, customerSearch]);

  const activeCustomer = useMemo(
    () => customers.find((c) => c.awb === activeAwb) ?? null,
    [customers, activeAwb]
  );

  const handleSelectExistingCustomer = async (awb: string) => {
    if (!awb) return;
    const target = customers.find((c) => c.awb === awb);
    if (!target) return;

    setError(null);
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
      setError(e instanceof Error ? e.message : "Could not open customer chat");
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
    try {
      const nameToUse = customerName.trim() || PRESET_NAMES_BY_LANG.en[0];
      const res = await api.createSandboxNdrChat(reasonCode, language, nameToUse);
      onSelectConv(res.conversation_id, res.awb);
      await Promise.all([loadThread(res.conversation_id, true), refreshCustomers()]);
      handleCyclePresetName();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to create sandbox NDR");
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
      setError(e instanceof Error ? e.message : "Failed to send message");
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  };

  return (
    <div className="grid h-full grid-cols-1 gap-4 lg:grid-cols-12 min-h-0">
      {/* Left Column: Existing Customer Switcher + Mint New NDR + Quick Replies */}
      <div className="lg:col-span-4 space-y-3 overflow-y-auto min-h-0 pr-0.5">
        {/* 1. Pick Any Customer From Live Queue */}
        <div className="rounded-xl border border-white/10 bg-white/[0.03] p-3.5 space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-white">
              <Users className="h-3.5 w-3.5 text-indigo-300" />
              Switch Customer ({customers.length} live)
            </div>
            <span className="text-[10px] text-slate-400">From TMS queue</span>
          </div>

          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
            <input
              value={customerSearch}
              onChange={(e) => setCustomerSearch(e.target.value)}
              placeholder="Filter by name, AWB, brand…"
              className="w-full rounded-lg border border-white/10 bg-slate-950 py-1.5 pl-8 pr-2.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-400/50 focus:outline-none"
            />
          </div>

          <select
            value={activeAwb ?? ""}
            disabled={switchingAwb !== null}
            onChange={(e) => handleSelectExistingCustomer(e.target.value)}
            className="w-full rounded-lg border border-white/10 bg-slate-950 px-2.5 py-2 text-xs text-slate-100 focus:border-emerald-400/50 focus:outline-none disabled:opacity-50"
          >
            <option value="">
              {switchingAwb
                ? `Opening ${switchingAwb}…`
                : `Select a customer (${filteredCustomers.length} available)…`}
            </option>
            {filteredCustomers.map((c) => {
              const statusTag =
                !c.conversation_id && c.resolution_status === "active"
                  ? "PENDING"
                  : c.resolution_status.toUpperCase();
              return (
                <option key={c.id} value={c.awb}>
                  {c.customer_name} · {c.brand} ({c.awb}) · {statusTag}
                </option>
              );
            })}
          </select>

          <p className="text-[10px] text-slate-400">
            Resumes active chats or starts AI outreach automatically for pending shipments.
          </p>
        </div>

        {/* 2. Mint Fresh Sandbox NDR */}
        <div className="rounded-xl border border-white/10 bg-white/[0.03] p-3.5 space-y-2.5">
          <div className="flex items-center gap-1.5 text-xs font-semibold text-white">
            <PlusCircle className="h-3.5 w-3.5 text-emerald-400" />
            Mint New Sandbox NDR
          </div>
          <div className="space-y-2 text-xs">
            <div className="grid grid-cols-2 gap-2">
              <label className="block space-y-1">
                <span className="text-[11px] text-slate-400">Failure Reason</span>
                <select
                  value={reasonCode}
                  onChange={(e) => setReasonCode(e.target.value)}
                  className="w-full rounded-lg border border-white/10 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
                >
                  <option value="ADDRESS_ISSUE">Address Issue</option>
                  <option value="CUSTOMER_NOT_REACHABLE">Not Reachable</option>
                  <option value="COD_NOT_READY">COD Not Ready</option>
                  <option value="FUTURE_DELIVERY_REQUESTED">Future Delivery</option>
                  <option value="CUSTOMER_REFUSED">Customer Refused</option>
                </select>
              </label>

              <label className="block space-y-1">
                <span className="text-[11px] text-slate-400">Language</span>
                <select
                  value={language}
                  onChange={(e) => handleLanguageChange(e.target.value)}
                  className="w-full rounded-lg border border-white/10 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
                >
                  <option value="en">English</option>
                  <option value="hinglish">Hinglish</option>
                  <option value="hi">Hindi (हिन्दी)</option>
                  <option value="ta">Tamil (தமிழ்)</option>
                </select>
              </label>
            </div>

            <label className="block space-y-1">
              <span className="text-[11px] text-slate-400">Customer Name</span>
              <div className="flex gap-1.5">
                <input
                  value={customerName}
                  onChange={(e) => setCustomerName(e.target.value)}
                  placeholder="Enter any customer name…"
                  className="flex-1 rounded-lg border border-white/10 bg-slate-950 px-2.5 py-1.5 text-slate-100"
                />
                <button
                  type="button"
                  onClick={handleCyclePresetName}
                  title="Pick another realistic customer name"
                  className="inline-flex items-center justify-center rounded-lg border border-white/10 bg-white/5 px-2.5 text-slate-300 hover:bg-white/10 hover:text-white transition"
                >
                  <Shuffle className="h-3.5 w-3.5" />
                </button>
              </div>
            </label>

            <button
              type="button"
              onClick={handleCreateLiveNdr}
              disabled={creating}
              className="w-full rounded-lg bg-emerald-600 py-2 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50 transition"
            >
              {creating ? "Creating in TMS Sandbox…" : "Mint Live NDR & Start Chat"}
            </button>
          </div>
          {error && (
            <div className="rounded-lg border border-rose-400/30 bg-rose-500/15 p-2 text-xs text-rose-200">
              {error}
            </div>
          )}
        </div>

        {/* 3. Quick Test Replies */}
        <div className="rounded-xl border border-white/10 bg-white/[0.03] p-3.5">
          <div className="mb-2 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            <Sparkles className="h-3.5 w-3.5 text-emerald-400" /> Quick Test Replies
          </div>
          <div className="flex flex-wrap gap-1.5">
            {QUICK_TESTS.map((qt) => (
              <button
                type="button"
                key={qt.label}
                disabled={!activeConvId || sending}
                onClick={() => sendText(qt.text)}
                className="rounded-full border border-white/10 bg-white/[0.03] px-2.5 py-1 text-[11px] font-medium text-slate-300 hover:border-emerald-400/40 hover:bg-emerald-500/15 hover:text-emerald-200 disabled:opacity-40 transition"
              >
                {qt.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Right Column: Customer WhatsApp Frame */}
      <div className="lg:col-span-8 flex justify-center min-h-[520px] lg:min-h-0">
        <div className="w-full max-w-2xl rounded-2xl border border-white/10 bg-slate-950/60 overflow-hidden flex flex-col min-h-0">
          {/* Header */}
          <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 border-b border-white/10 bg-slate-900/80 px-4 py-2.5">
            <div>
              <div className="flex flex-wrap items-center gap-2 text-sm font-semibold text-white">
                <span>
                  {activeCustomer ? `${activeCustomer.customer_name} · WhatsApp` : "Dellivery Support · WhatsApp"}
                </span>
                {meta && (
                  <span
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                      meta.mode === "human"
                        ? "border-amber-400/35 bg-amber-500/15 text-amber-200"
                        : "border-indigo-400/35 bg-indigo-500/15 text-indigo-200"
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
              <div className="mt-0.5 text-[11px] text-slate-400 tabular-nums">
                {activeAwb && meta
                  ? `${activeAwb} · ${meta.brand} · ${formatReason(meta.reason_code)} · ${formatLanguageLabel(
                      activeCustomer?.language || language
                    )} · COD ₹${meta.cod_amount}`
                  : "Pick an existing customer or mint a fresh sandbox NDR on the left"}
              </div>
            </div>

            {meta && (
              <span className="rounded-full border border-white/10 bg-white/5 px-2.5 py-0.5 text-[10px] font-semibold uppercase text-slate-200">
                {meta.status}
              </span>
            )}
          </div>

          {/* Messages */}
          <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-2.5">
            {!activeConvId ? (
              <div className="mx-auto mt-16 max-w-sm rounded-xl border border-white/10 bg-white/[0.03] p-5 text-center text-xs text-slate-400">
                Select any live customer from <strong>Switch Customer</strong> or click{" "}
                <strong>Mint Live NDR &amp; Start Chat</strong> on the left.
              </div>
            ) : (
              messages.map((m) => {
                const isCustomer = m.sender === "customer";
                const isHuman = m.sender === "human_ops";
                return (
                  <div key={m.id} className={`flex ${isCustomer ? "justify-end" : "justify-start"}`}>
                    <div
                      className={`max-w-[82%] rounded-2xl border px-3.5 py-2 text-[13px] ${
                        isCustomer
                          ? "rounded-tr-sm border-emerald-400/25 bg-emerald-500/15 text-emerald-50"
                          : isHuman
                          ? "rounded-tl-sm border-amber-400/30 bg-amber-500/15 text-amber-50"
                          : "rounded-tl-sm border-indigo-400/25 bg-indigo-500/15 text-slate-100"
                      }`}
                    >
                      <div className="mb-1 flex items-center justify-between gap-4 text-[10px] font-semibold uppercase tracking-wider">
                        <span
                          className={`inline-flex items-center gap-1 ${
                            isCustomer
                              ? "text-emerald-300"
                              : isHuman
                              ? "text-amber-300"
                              : "text-indigo-200/80"
                          }`}
                        >
                          {isCustomer ? (
                            <>
                              <UserRound className="h-3 w-3" />{" "}
                              {activeCustomer ? activeCustomer.customer_name : "You (Customer)"}
                            </>
                          ) : isHuman ? (
                            <>
                              <Headset className="h-3 w-3" /> Human Ops Agent
                            </>
                          ) : (
                            <>
                              <Bot className="h-3 w-3" /> Dellivery AI
                            </>
                          )}
                        </span>
                        <span
                          className={`font-normal normal-case tabular-nums ${
                            isCustomer
                              ? "text-emerald-200/70"
                              : isHuman
                              ? "text-amber-200/75"
                              : "text-indigo-200/80"
                          }`}
                        >
                          {formatISTTime(m.created_at)}
                        </span>
                      </div>
                      <div className="whitespace-pre-wrap leading-relaxed">{m.text}</div>
                    </div>
                  </div>
                );
              })
            )}

            {sending && meta?.mode !== "human" && (
              <div className="text-[11px] italic text-indigo-300/80">
                Dellivery AI is typing &amp; checking TMS…
              </div>
            )}
            <div ref={bottomRef} />
          </div>

          {/* Compact Amber Takeover Notice */}
          {meta?.mode === "human" && !meta.opted_out && (
            <div className="shrink-0 border-t border-amber-400/25 bg-amber-500/10 px-3.5 py-1.5 text-center text-[11px] text-amber-200">
              Human Ops Agent has taken over this chat — AI auto-replies are paused. Reply from{" "}
              <strong>Ops Desk</strong> or hand back to AI.
            </div>
          )}

          {/* Input */}
          <div className="shrink-0 border-t border-white/10 bg-slate-950/80 p-3 flex gap-2">
            <input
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
                  ? "Opted out — test sending another message to verify silence…"
                  : "Type as Customer (English, Hinglish, हिन्दी, தமிழ்)…"
              }
              className="flex-1 rounded-xl border border-white/10 bg-white/[0.04] px-3.5 py-2 text-xs text-white placeholder:text-slate-500 focus:border-emerald-400/50 focus:outline-none disabled:opacity-50"
            />
            <button
              type="button"
              onClick={() => sendText(input)}
              disabled={!activeConvId || !input.trim() || sending}
              className={`inline-flex items-center justify-center rounded-xl px-4 py-2 text-xs font-semibold transition ${
                !activeConvId || !input.trim() || sending
                  ? "cursor-not-allowed bg-white/10 text-slate-500"
                  : "bg-emerald-600 text-white hover:bg-emerald-500"
              }`}
            >
              <Send className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
