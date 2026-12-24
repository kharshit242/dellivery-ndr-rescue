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
        <div className="rounded-xl border border-[#27272A] bg-[#18181B] p-3.5 space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-[#FAFAFA]">
              <Users className="h-3.5 w-3.5 text-[#14B8A6]" />
              Switch Customer ({customers.length} live)
            </div>
            <span className="text-[10px] text-[#71717A]">From TMS queue</span>
          </div>

          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-[#71717A]" />
            <input
              value={customerSearch}
              onChange={(e) => setCustomerSearch(e.target.value)}
              placeholder="Filter by name, AWB, brand…"
              className="w-full rounded-md border border-[#27272A] bg-[#09090B] py-1.5 pl-8 pr-2.5 text-xs text-[#FAFAFA] placeholder:text-[#71717A] focus:border-[#14B8A6] focus:outline-none"
            />
          </div>

          <select
            value={activeAwb ?? ""}
            disabled={switchingAwb !== null}
            onChange={(e) => handleSelectExistingCustomer(e.target.value)}
            className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-2 text-xs text-[#FAFAFA] focus:border-[#14B8A6] focus:outline-none disabled:opacity-50"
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

          <p className="text-[10px] text-[#71717A]">
            Resumes active chats or starts AI outreach automatically for pending shipments.
          </p>
        </div>

        {/* 2. Mint Fresh Sandbox NDR */}
        <div className="rounded-xl border border-[#27272A] bg-[#18181B] p-3.5 space-y-2.5">
          <div className="flex items-center gap-1.5 text-xs font-semibold text-[#FAFAFA]">
            <PlusCircle className="h-3.5 w-3.5 text-[#14B8A6]" />
            Mint New Sandbox NDR
          </div>
          <div className="space-y-2 text-xs">
            <div className="grid grid-cols-2 gap-2">
              <label className="block space-y-1">
                <span className="text-[11px] text-[#71717A]">Failure Reason</span>
                <select
                  value={reasonCode}
                  onChange={(e) => setReasonCode(e.target.value)}
                  className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2 py-1.5 text-xs text-[#FAFAFA] focus:border-[#14B8A6] focus:outline-none"
                >
                  <option value="ADDRESS_ISSUE">Address Issue</option>
                  <option value="CUSTOMER_NOT_REACHABLE">Not Reachable</option>
                  <option value="COD_NOT_READY">COD Not Ready</option>
                  <option value="FUTURE_DELIVERY_REQUESTED">Future Delivery</option>
                  <option value="CUSTOMER_REFUSED">Customer Refused</option>
                </select>
              </label>

              <label className="block space-y-1">
                <span className="text-[11px] text-[#71717A]">Language</span>
                <select
                  value={language}
                  onChange={(e) => handleLanguageChange(e.target.value)}
                  className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2 py-1.5 text-xs text-[#FAFAFA] focus:border-[#14B8A6] focus:outline-none"
                >
                  <option value="en">English</option>
                  <option value="hinglish">Hinglish</option>
                  <option value="hi">Hindi (हिन्दी)</option>
                  <option value="ta">Tamil (தமிழ்)</option>
                </select>
              </label>
            </div>

            <label className="block space-y-1">
              <span className="text-[11px] text-[#71717A]">Customer Name</span>
              <div className="flex gap-1.5">
                <input
                  value={customerName}
                  onChange={(e) => setCustomerName(e.target.value)}
                  placeholder="Enter any customer name…"
                  className="flex-1 rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-1.5 text-[#FAFAFA] placeholder:text-[#71717A] focus:border-[#14B8A6] focus:outline-none"
                />
                <button
                  type="button"
                  onClick={handleCyclePresetName}
                  title="Pick another realistic customer name"
                  className="inline-flex items-center justify-center rounded-md border border-[#27272A] bg-[#09090B] px-2.5 text-[#A1A1AA] hover:border-[#3F3F46] hover:bg-[#27272A] hover:text-[#FAFAFA] transition"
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
          {error && (
            <div className="rounded-md border border-[rgba(244,63,94,0.25)] bg-[rgba(244,63,94,0.12)] p-2 text-xs text-[#FB7185]">
              {error}
            </div>
          )}
        </div>

        {/* 3. Quick Test Replies */}
        <div className="rounded-xl border border-[#27272A] bg-[#18181B] p-3.5">
          <div className="mb-2 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[#A1A1AA]">
            <Sparkles className="h-3.5 w-3.5 text-[#14B8A6]" /> Quick Test Replies
          </div>
          <div className="flex flex-wrap gap-1.5">
            {QUICK_TESTS.map((qt) => (
              <button
                type="button"
                key={qt.label}
                disabled={!activeConvId || sending}
                onClick={() => sendText(qt.text)}
                className="rounded-full border border-[#27272A] bg-[#09090B] px-2.5 py-1 text-[11px] font-medium text-[#A1A1AA] hover:border-[rgba(20,184,166,0.28)] hover:bg-[rgba(20,184,166,0.12)] hover:text-[#2DD4BF] disabled:opacity-40 transition"
              >
                {qt.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Right Column: Customer WhatsApp Frame */}
      <div className="lg:col-span-8 flex justify-center min-h-[520px] lg:min-h-0">
        <div className="w-full max-w-2xl rounded-xl border border-[#27272A] bg-[#09090B] overflow-hidden flex flex-col min-h-0">
          {/* Header */}
          <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 border-b border-[#27272A] bg-[#18181B] px-4 py-2.5">
            <div>
              <div className="flex flex-wrap items-center gap-2 text-sm font-semibold text-[#FAFAFA]">
                <span>
                  {activeCustomer ? `${activeCustomer.customer_name} · WhatsApp` : "Dellivery Support · WhatsApp"}
                </span>
                {meta && (
                  <span
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                      meta.mode === "human"
                        ? "border-[#3F3F46] bg-[#27272A] text-[#FAFAFA]"
                        : "border-[rgba(20,184,166,0.28)] bg-[rgba(20,184,166,0.12)] text-[#2DD4BF]"
                    }`}
                  >
                    {meta.mode === "human" ? (
                      <>
                        <Headset className="h-3 w-3 text-[#F59E0B]" /> Human Ops Replying
                      </>
                    ) : (
                      <>
                        <Bot className="h-3 w-3 text-[#14B8A6]" /> Dellivery AI Active
                      </>
                    )}
                  </span>
                )}
              </div>
              <div className="mt-0.5 text-[11px] text-[#A1A1AA] tabular-nums">
                {activeAwb && meta
                  ? `${activeAwb} · ${meta.brand} · ${formatReason(meta.reason_code)} · ${formatLanguageLabel(
                      activeCustomer?.language || language
                    )} · COD ₹${meta.cod_amount}`
                  : "Pick an existing customer or mint a fresh sandbox NDR on the left"}
              </div>
            </div>

            {meta && (
              <span className="rounded-full border border-[#27272A] bg-[#09090B] px-2.5 py-0.5 text-[10px] font-semibold uppercase text-[#A1A1AA]">
                {meta.status}
              </span>
            )}
          </div>

          {/* Messages */}
          <div className="flex-1 min-h-0 overflow-y-auto bg-[#09090B] p-4 space-y-3">
            {!activeConvId ? (
              <div className="mx-auto mt-16 max-w-sm rounded-lg border border-[#27272A] bg-[#18181B] p-5 text-center text-xs text-[#A1A1AA]">
                Select any live customer from <strong className="text-[#FAFAFA]">Switch Customer</strong> or click{" "}
                <strong className="text-[#FAFAFA]">Mint Live NDR &amp; Start Chat</strong> on the left.
              </div>
            ) : (
              messages.map((m) => {
                const isCustomer = m.sender === "customer";
                const isHuman = m.sender === "human_ops";
                return (
                  <div key={m.id} className={`flex ${isCustomer ? "justify-end" : "justify-start"}`}>
                    <div
                      className={`max-w-[78%] rounded-xl border px-3.5 py-2.5 text-[13px] ${
                        isCustomer
                          ? "rounded-tr-sm border-[#27272A] bg-[#141418] text-[#E4E4E7]"
                          : isHuman
                          ? "rounded-tl-sm border-[#3F3F46] bg-[#27272A] text-[#FAFAFA]"
                          : "rounded-tl-sm border-[#27272A] border-l-[3px] border-l-[#14B8A6] bg-[#18181B] text-[#F4F4F5]"
                      }`}
                    >
                      <div className="mb-1.5 flex items-center justify-between gap-4 text-[10px] font-semibold uppercase tracking-wider">
                        <span className="inline-flex items-center gap-1.5 text-[#A1A1AA]">
                          {isCustomer ? (
                            <>
                              <UserRound className="h-3 w-3 text-[#A1A1AA]" />{" "}
                              {activeCustomer ? activeCustomer.customer_name : "You (Customer)"}
                            </>
                          ) : isHuman ? (
                            <>
                              <Headset className="h-3 w-3 text-[#FAFAFA]" /> Human Ops Agent
                            </>
                          ) : (
                            <>
                              <Bot className="h-3 w-3 text-[#14B8A6]" /> Dellivery AI
                            </>
                          )}
                        </span>
                        <span
                          className={`font-normal normal-case tabular-nums ${
                            isHuman ? "text-[#A1A1AA]" : "text-[#71717A]"
                          }`}
                        >
                          {formatISTTime(m.created_at)}
                        </span>
                      </div>
                      <div className="whitespace-pre-wrap leading-[1.65]">{m.text}</div>
                    </div>
                  </div>
                );
              })
            )}

            {sending && meta?.mode !== "human" && (
              <div className="text-[11px] italic text-[#A1A1AA]">
                Dellivery AI is typing &amp; checking TMS…
              </div>
            )}
            <div ref={bottomRef} />
          </div>

          {/* Compact Takeover Notice */}
          {meta?.mode === "human" && !meta.opted_out && (
            <div className="shrink-0 border-t border-[#27272A] bg-[#18181B] px-3.5 py-1.5 text-center text-[11px] text-[#FBBF24]">
              Human Ops Agent has taken over this chat — AI auto-replies are paused. Reply from{" "}
              <strong className="text-[#FAFAFA]">Ops Desk</strong> or hand back to AI.
            </div>
          )}

          {/* Input */}
          <div className="shrink-0 border-t border-[#27272A] bg-[#09090B] p-3 flex gap-2">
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
              className="flex-1 rounded-lg border border-[#27272A] bg-[#18181B] px-3.5 py-2 text-xs text-[#FAFAFA] placeholder:text-[#71717A] focus:border-[#14B8A6] focus:outline-none disabled:opacity-50"
            />
            <button
              type="button"
              onClick={() => sendText(input)}
              disabled={!activeConvId || !input.trim() || sending}
              className={`inline-flex items-center justify-center rounded-lg px-4 py-2 text-xs font-semibold transition ${
                !activeConvId || !input.trim() || sending
                  ? "cursor-not-allowed border border-[#27272A] bg-[#18181B] text-[#71717A]"
                  : "bg-[#FAFAFA] text-[#09090B] hover:bg-[#E4E4E7]"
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
