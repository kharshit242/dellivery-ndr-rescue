"use client";

import { useState } from "react";
import { Lock, LogIn, ShieldCheck, UserRound } from "lucide-react";
import { api, OpsUser } from "@/lib/api";

interface Props {
  onSuccess: (user: OpsUser) => void;
  onOpenSimulator: () => void;
}

export default function OpsLoginGate({ onSuccess, onOpenSimulator }: Props) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!email.trim() || !password) {
      setError("Please enter both email and password.");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const res = await api.login(email.trim(), password);
      onSuccess(res.user);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed.");
    } finally {
      setLoading(false);
    }
  };

  const fillDemo = () => {
    setEmail("fatima@dellivery.in");
    setPassword("DelliveryOps@2026");
    setError(null);
  };

  return (
    <div className="flex flex-1 items-center justify-center p-4">
      <div className="w-full max-w-md rounded-xl border border-[#27272A] bg-[#18181B] p-6 shadow-xl space-y-5">
        <div className="flex items-start gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-[rgba(20,184,166,0.3)] bg-[rgba(20,184,166,0.12)] text-[#2DD4BF]">
            <Lock className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-semibold text-[#FAFAFA]">Ops Console Sign In</h2>
            <p className="mt-0.5 text-xs text-[#A1A1AA]">
              Customer transcripts, PII phone reveal, brand policies, and TMS overrides require authenticated Ops credentials.
            </p>
          </div>
        </div>

        <form onSubmit={handleSubmit} className="space-y-3.5 text-xs">
          <label className="block space-y-1">
            <span className="font-medium text-[#D4D4D8]">Ops Email</span>
            <input
              type="email"
              autoComplete="username"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="fatima@dellivery.in"
              className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-3 py-2 text-sm text-[#FAFAFA] placeholder:text-[#A1A1AA]/70 focus:border-[#14B8A6] focus:outline-none"
            />
          </label>

          <label className="block space-y-1">
            <span className="font-medium text-[#D4D4D8]">Password</span>
            <input
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Enter ops password"
              className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-3 py-2 text-sm text-[#FAFAFA] placeholder:text-[#A1A1AA]/70 focus:border-[#14B8A6] focus:outline-none"
            />
          </label>

          {error && (
            <div
              role="alert"
              className="rounded-md border border-[rgba(244,63,94,0.35)] bg-[rgba(244,63,94,0.12)] px-3 py-2 text-xs text-[#FDA4AF]"
            >
              {error}
            </div>
          )}

          <div className="flex flex-col gap-2 pt-1">
            <button
              type="submit"
              disabled={loading}
              className="inline-flex w-full items-center justify-center gap-2 rounded-md bg-[#FAFAFA] px-4 py-2.5 text-xs font-semibold text-[#09090B] hover:bg-[#E4E4E7] disabled:opacity-50 transition"
            >
              <LogIn className="h-3.5 w-3.5" />
              {loading ? "Signing in…" : "Sign In to Ops Console"}
            </button>

            <button
              type="button"
              onClick={fillDemo}
              className="inline-flex w-full items-center justify-center gap-1.5 rounded-md border border-[#27272A] bg-[#09090B] px-3 py-2 text-xs font-medium text-[#D4D4D8] hover:border-[#3F3F46] hover:bg-[#27272A] transition"
            >
              <ShieldCheck className="h-3.5 w-3.5 text-[#14B8A6]" />
              Fill Pilot Demo Credentials
            </button>
          </div>
        </form>

        <div className="border-t border-[#27272A] pt-3 flex items-center justify-between gap-2 text-[11px] text-[#A1A1AA]">
          <span>Want to test a fresh sandbox customer chat?</span>
          <button
            type="button"
            onClick={onOpenSimulator}
            className="inline-flex items-center gap-1 font-medium text-[#2DD4BF] hover:underline whitespace-nowrap"
          >
            <UserRound className="h-3.5 w-3.5" /> Customer Simulator
          </button>
        </div>
      </div>
    </div>
  );
}
