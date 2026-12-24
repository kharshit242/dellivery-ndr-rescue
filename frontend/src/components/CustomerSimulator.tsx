"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Bot, Headset, PlusCircle, Send, Sparkles, UserRound } from "lucide-react";
import { api, ChatMessage, formatISTTime, formatReason } from "@/lib/api";

const QUICK_TESTS = [
  { label: "Hinglish Re-attempt", text: "Main ghar pe nahi tha, parso shaam mein aa jao bhaiya" },
  { label: "Bad Pincode (41102)", text: "Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102" },
  { label: "Fix Pincode (411021)", text: "Sorry, 411021 hai" },
  { label: "Hindi Reschedule", text: "हाँ चाहिए, कल सुबह में आ जाइए।" },
  { label: "Tamil Prepaid", text: "பணம் இல்லை. ஆன்லைனில் செலுத்தலாமா?" },
  { label: "Discount Trap", text: "Discount do toh le lunga" },
  { label: "Confirm (Haan)", text: "Haan sahi hai" },
  { label: "STOP Opt-out", text: "STOP" },
];

interface Props {
  activeConvId: string | null;
  activeAwb: string | null;
  onSelectConv: (convId: string, awb: string) => void;
}

export default function CustomerSimulator({ activeConvId, activeAwb, onSelectConv }: Props) {
  const [reasonCode, setReasonCode] = useState("ADDRESS_ISSUE");
  const [language, setLanguage] = useState("hinglish");
  const [customerName, setCustomerName] = useState("Aarav Sharma");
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
  const bottomRef = useRef<HTMLDivElement | null>(null);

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
    if (activeConvId) {
      loadThread(activeConvId, true).catch(() => {});
      const t = setInterval(() => {
        if (!sendingRef.current) {
          loadThread(activeConvId).catch(() => {});
        }
      }, 3500);
      return () => clearInterval(t);
    }
  }, [activeConvId, loadThread]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, sending]);

  const handleCreateLiveNdr = async () => {
    setCreating(true);
    setError(null);
    try {
      const res = await api.createSandboxNdrChat(reasonCode, language, customerName);
      onSelectConv(res.conversation_id, res.awb);
      await loadThread(res.conversation_id, true);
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
      {/* Left: Live Sandbox NDR Generator */}
      <div className="lg:col-span-4 space-y-3.5 overflow-y-auto min-h-0 pr-0.5">
        <div className="rounded-xl border border-emerald-400/25 bg-emerald-500/10 p-3 text-xs text-emerald-100">
          <div className="flex items-center gap-1.5 font-semibold text-emerald-300">
            <UserRound className="h-3.5 w-3.5" />
            Customer Perspective (WhatsApp Simulator)
          </div>
          <p className="mt-1 text-[11px] text-emerald-100/80">
            Messages sent here hit the live orchestrator and write confirmed updates directly to Dellivery&apos;s TMS sandbox.
          </p>
        </div>

        <div className="rounded-xl border border-white/10 bg-white/[0.03] p-3.5 space-y-3">
          <div className="flex items-center gap-1.5 text-xs font-semibold text-white">
            <PlusCircle className="h-4 w-4 text-emerald-400" />
            Mint Live Sandbox NDR
          </div>
          <div className="space-y-2.5 text-xs">
            <label className="block space-y-1">
              <span className="text-[11px] text-slate-400">Failure Reason</span>
              <select
                value={reasonCode}
                onChange={(e) => setReasonCode(e.target.value)}
                className="w-full rounded-lg border border-white/10 bg-slate-950 px-2.5 py-1.5 text-slate-100"
              >
                <option value="ADDRESS_ISSUE">Address Issue (Pincode + Landmark)</option>
                <option value="CUSTOMER_NOT_REACHABLE">Customer Not Reachable</option>
                <option value="COD_NOT_READY">COD Not Ready (Prepaid Switch)</option>
                <option value="FUTURE_DELIVERY_REQUESTED">Future Delivery Requested</option>
                <option value="CUSTOMER_REFUSED">Customer Refused (RTO)</option>
              </select>
            </label>

            <label className="block space-y-1">
              <span className="text-[11px] text-slate-400">Initial Language</span>
              <select
                value={language}
                onChange={(e) => setLanguage(e.target.value)}
                className="w-full rounded-lg border border-white/10 bg-slate-950 px-2.5 py-1.5 text-slate-100"
              >
                <option value="en">English</option>
                <option value="hinglish">Hinglish</option>
                <option value="hi">Hindi (हिन्दी)</option>
                <option value="ta">Tamil (தமிழ்)</option>
              </select>
            </label>

            <label className="block space-y-1">
              <span className="text-[11px] text-slate-400">Customer Name</span>
              <input
                value={customerName}
                onChange={(e) => setCustomerName(e.target.value)}
                className="w-full rounded-lg border border-white/10 bg-slate-950 px-2.5 py-1.5 text-slate-100"
              />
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

      {/* Right: Customer WhatsApp Frame */}
      <div className="lg:col-span-8 flex justify-center min-h-[520px] lg:min-h-0">
        <div className="w-full max-w-2xl rounded-2xl border border-white/10 bg-slate-950/60 overflow-hidden flex flex-col min-h-0">
          {/* Header */}
          <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 border-b border-white/10 bg-slate-900/80 px-4 py-2.5">
            <div>
              <div className="flex items-center gap-2 text-sm font-semibold text-white">
                <span>Dellivery Support · WhatsApp</span>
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
                  ? `${activeAwb} · ${meta.brand} · ${formatReason(meta.reason_code)} · COD ₹${meta.cod_amount}`
                  : "Mint a live NDR on the left or open one from Ops Desk"}
              </div>
            </div>

            {meta && (
              <span className="rounded-full border border-white/10 bg-white/5 px-2.5 py-0.5 text-[10px] font-semibold uppercase text-slate-200">
                {meta.status}
              </span>
            )}
          </div>

          {/* Messages (Consistent Role Colors: Customer=Emerald, AI=Indigo, Human=Amber) */}
          <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-2.5">
            {!activeConvId ? (
              <div className="mx-auto mt-16 max-w-sm rounded-xl border border-white/10 bg-white/[0.03] p-5 text-center text-xs text-slate-400">
                Click <strong>Mint Live NDR &amp; Start Chat</strong> on the left to simulate a live customer conversation.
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
                              <UserRound className="h-3 w-3" /> You (Customer)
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

          {/* Compact Amber Takeover Notice above Input */}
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