"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, RefreshCw, Save } from "lucide-react";
import { api, BrandConfigItem, formatActionLabel, formatTone } from "@/lib/api";

const ALL_ACTIONS = ["reattempt", "address_update", "prepaid", "rto"];
const ALL_LANGS = ["en", "hinglish", "hi", "ta"];
const TONE_OPTIONS = [
  { value: "warm_friendly", label: "Warm & Friendly" },
  { value: "warm_professional", label: "Warm & Professional" },
  { value: "friendly_casual", label: "Friendly & Casual" },
  { value: "concise_direct", label: "Concise & Direct" },
  { value: "formal_premium", label: "Formal & Premium" },
  { value: "helpful_empathetic", label: "Helpful & Empathetic" },
];
const CONTACT_RE = /^(?:[^@\s]+@[^@\s]+\.[^@\s]+|[+\d][\d\s\-()]{6,20})$/;

interface BrandConfigsProps {
  opsRole?: string;
}

export default function BrandConfigsTab({ opsRole = "ops_admin" }: BrandConfigsProps) {
  const isAdmin = opsRole === "ops_admin";
  const savedTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef(true);
  const [brands, setBrands] = useState<BrandConfigItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState<string | null>(null);
  const [savedMsg, setSavedMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [cardErrors, setCardErrors] = useState<Record<string, string>>({});

  const loadBrands = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const r = await api.listBrands();
      setBrands(r.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load brand policies.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    loadBrands();
    return () => {
      mountedRef.current = false;
      if (savedTimerRef.current) clearTimeout(savedTimerRef.current);
    };
  }, [loadBrands]);

  const toggleItem = (
    brandName: string,
    field: "allowed_actions" | "supported_languages",
    value: string
  ) => {
    setCardErrors((prev) => ({ ...prev, [brandName]: "" }));
    setBrands((prev) =>
      prev.map((b) => {
        if (b.brand_name !== brandName) return b;
        const curr = b[field];
        const next = curr.includes(value) ? curr.filter((x) => x !== value) : [...curr, value];
        return { ...b, [field]: next };
      })
    );
  };

  const handleSave = async (b: BrandConfigItem) => {
    if (b.allowed_actions.length === 0) {
      setCardErrors((prev) => ({
        ...prev,
        [b.brand_name]: "Keep at least one allowed action enabled before saving.",
      }));
      return;
    }
    if (b.supported_languages.length === 0) {
      setCardErrors((prev) => ({
        ...prev,
        [b.brand_name]: "Keep at least one supported language enabled before saving.",
      }));
      return;
    }
    if (!CONTACT_RE.test(b.support_contact.trim())) {
      setCardErrors((prev) => ({
        ...prev,
        [b.brand_name]: "Enter a valid support email address or phone number.",
      }));
      return;
    }

    setSaving(b.brand_name);
    setCardErrors((prev) => ({ ...prev, [b.brand_name]: "" }));
    setError(null);
    try {
      const updated = await api.updateBrand(b.brand_name, {
        tone: b.tone,
        allowed_actions: b.allowed_actions,
        supported_languages: b.supported_languages,
        support_contact: b.support_contact.trim(),
        auto_outreach_enabled: Boolean(b.auto_outreach_enabled),
      });
      if (!mountedRef.current) return;
      setBrands((prev) => prev.map((x) => (x.brand_name === updated.brand_name ? updated : x)));
      setSavedMsg(`Saved ${b.brand_name} policy configuration`);
      if (savedTimerRef.current) clearTimeout(savedTimerRef.current);
      savedTimerRef.current = setTimeout(() => {
        if (mountedRef.current) setSavedMsg(null);
      }, 3000);
    } catch (err) {
      setCardErrors((prev) => ({
        ...prev,
        [b.brand_name]: err instanceof Error ? err.message : "Failed to save brand policy.",
      }));
    } finally {
      setSaving(null);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-[#FAFAFA]">Per-Brand Rescue Policies</h2>
          <p className="text-xs text-[#A1A1AA]">
            Configure tone, allowed TMS write-back actions, and supported languages per D2C brand.
          </p>
        </div>
        {savedMsg && (
          <div
            role="status"
            aria-live="polite"
            className="rounded-md border border-[rgba(16,185,129,0.25)] bg-[rgba(16,185,129,0.12)] px-3 py-1.5 text-xs font-medium text-[#34D399]"
          >
            {savedMsg}
          </div>
        )}
      </div>

      {!isAdmin && (
        <div
          role="note"
          className="rounded-lg border border-[rgba(245,158,11,0.3)] bg-[rgba(245,158,11,0.1)] px-3.5 py-2 text-xs text-[#FBBF24]"
        >
          Read-only view (ops_agent). Saving brand policy changes requires an Ops Admin account.
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="flex items-center justify-between gap-3 rounded-lg border border-[rgba(244,63,94,0.35)] bg-[rgba(244,63,94,0.12)] px-3.5 py-2.5 text-xs text-[#FDA4AF]"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{error}</span>
          </div>
          <button
            type="button"
            onClick={loadBrands}
            className="inline-flex items-center gap-1 rounded border border-[rgba(244,63,94,0.4)] px-2.5 py-1 text-xs font-medium text-[#FAFAFA] hover:bg-[rgba(244,63,94,0.2)]"
          >
            <RefreshCw className="h-3 w-3" /> Retry
          </button>
        </div>
      )}

      {loading && brands.length === 0 ? (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {[1, 2, 3, 4].map((n) => (
            <div
              key={n}
              className="h-52 rounded-xl border border-[#27272A] bg-[#18181B] animate-pulse"
            />
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {brands.map((b) => (
            <div
              key={b.brand_name}
              className="rounded-xl border border-[#27272A] bg-[#18181B] p-4 space-y-3"
            >
              <div className="flex items-center justify-between gap-2">
                <div>
                  <div className="text-sm font-semibold text-[#FAFAFA]">{b.brand_name}</div>
                  <div className="text-[11px] text-[#A1A1AA]">{formatTone(b.tone)}</div>
                </div>
                <button
                  type="button"
                  onClick={() => handleSave(b)}
                  disabled={!isAdmin || saving === b.brand_name}
                  title={!isAdmin ? "Requires ops_admin role" : undefined}
                  className="inline-flex items-center gap-1.5 rounded-md bg-[#FAFAFA] px-3 py-1.5 text-xs font-semibold text-[#09090B] hover:bg-[#E4E4E7] disabled:cursor-not-allowed disabled:opacity-40 transition min-h-[28px]"
                >
                  <Save className="h-3.5 w-3.5" /> {saving === b.brand_name ? "Saving…" : "Save"}
                </button>
              </div>

              {cardErrors[b.brand_name] && (
                <div
                  role="alert"
                  className="rounded-md border border-[rgba(244,63,94,0.35)] bg-[rgba(244,63,94,0.12)] px-2.5 py-1.5 text-[11px] text-[#FDA4AF]"
                >
                  {cardErrors[b.brand_name]}
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-xs">
                <label className="space-y-1">
                  <span className="text-[11px] text-[#A1A1AA]">Tone Key</span>
                  <select
                    value={b.tone}
                    onChange={(e) =>
                      setBrands((prev) =>
                        prev.map((x) => (x.brand_name === b.brand_name ? { ...x, tone: e.target.value } : x))
                      )
                    }
                    className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-1.5 text-[#FAFAFA] focus:border-[#14B8A6] focus:outline-none"
                  >
                    {!TONE_OPTIONS.some((opt) => opt.value === b.tone) && (
                      <option value={b.tone}>{formatTone(b.tone)} (Legacy — pick canonical tone)</option>
                    )}
                    {TONE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-[#A1A1AA]">Support Contact</span>
                  <input
                    maxLength={120}
                    value={b.support_contact}
                    onChange={(e) => {
                      setCardErrors((prev) => ({ ...prev, [b.brand_name]: "" }));
                      setBrands((prev) =>
                        prev.map((x) =>
                          x.brand_name === b.brand_name ? { ...x, support_contact: e.target.value } : x
                        )
                      );
                    }}
                    className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-1.5 text-[#FAFAFA] focus:border-[#14B8A6] focus:outline-none"
                  />
                </label>
              </div>

              <div className="text-xs">
                <div className="mb-1.5 text-[11px] text-[#A1A1AA]">Allowed Actions</div>
                <div className="flex flex-wrap gap-1.5">
                  {ALL_ACTIONS.map((a) => (
                    <button
                      type="button"
                      key={a}
                      onClick={() => toggleItem(b.brand_name, "allowed_actions", a)}
                      className={`rounded-md border px-2.5 py-1 text-[11px] font-medium transition min-h-[28px] ${
                        b.allowed_actions.includes(a)
                          ? "border-[rgba(16,185,129,0.25)] bg-[rgba(16,185,129,0.12)] text-[#34D399]"
                          : "border-[#27272A] bg-[#09090B] text-[#A1A1AA] hover:text-[#FAFAFA]"
                      }`}
                    >
                      {formatActionLabel(a)}
                    </button>
                  ))}
                </div>
              </div>

              <div className="text-xs">
                <div className="mb-1.5 text-[11px] text-[#A1A1AA]">Supported Languages</div>
                <div className="flex flex-wrap gap-1.5">
                  {ALL_LANGS.map((l) => (
                    <button
                      type="button"
                      key={l}
                      onClick={() => toggleItem(b.brand_name, "supported_languages", l)}
                      className={`rounded-md border px-2.5 py-1 text-[11px] font-medium uppercase transition min-h-[28px] ${
                        b.supported_languages.includes(l)
                          ? "border-[rgba(20,184,166,0.28)] bg-[rgba(20,184,166,0.12)] text-[#2DD4BF]"
                          : "border-[#27272A] bg-[#09090B] text-[#A1A1AA] hover:text-[#FAFAFA]"
                      }`}
                    >
                      {l}
                    </button>
                  ))}
                </div>
              </div>

              <div className="flex items-center justify-between gap-2 border-t border-[#27272A] pt-2.5 text-xs">
                <div>
                  <div className="text-[11px] font-medium text-[#F4F4F5]">Auto-Outreach on New NDR</div>
                  <div className="text-[10px] text-[#A1A1AA]">
                    Starts AI WhatsApp outreach automatically during IST 09:00–21:00 (respects STOP)
                  </div>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={Boolean(b.auto_outreach_enabled)}
                  aria-label={`Toggle auto-outreach for ${b.brand_name}`}
                  onClick={() =>
                    setBrands((prev) =>
                      prev.map((x) =>
                        x.brand_name === b.brand_name
                          ? { ...x, auto_outreach_enabled: !x.auto_outreach_enabled }
                          : x
                      )
                    )
                  }
                  className={`shrink-0 rounded-md border px-2.5 py-1 text-[11px] font-semibold transition min-h-[28px] ${
                    b.auto_outreach_enabled
                      ? "border-[rgba(16,185,129,0.28)] bg-[rgba(16,185,129,0.14)] text-[#34D399]"
                      : "border-[#27272A] bg-[#09090B] text-[#A1A1AA] hover:text-[#FAFAFA]"
                  }`}
                >
                  {b.auto_outreach_enabled ? "Auto" : "Manual"}
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
