"use client";

import { useEffect, useState } from "react";
import { Save } from "lucide-react";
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

export default function BrandConfigsTab() {
  const [brands, setBrands] = useState<BrandConfigItem[]>([]);
  const [saving, setSaving] = useState<string | null>(null);
  const [savedMsg, setSavedMsg] = useState<string | null>(null);

  useEffect(() => {
    api.listBrands().then((r) => setBrands(r.items)).catch(() => {});
  }, []);

  const toggleItem = (
    brandName: string,
    field: "allowed_actions" | "supported_languages",
    value: string
  ) => {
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
    setSaving(b.brand_name);
    try {
      await api.updateBrand(b.brand_name, {
        tone: b.tone,
        allowed_actions: b.allowed_actions,
        supported_languages: b.supported_languages,
        support_contact: b.support_contact,
      });
      setSavedMsg(`Saved ${b.brand_name} policy configuration`);
      setTimeout(() => setSavedMsg(null), 3000);
    } finally {
      setSaving(null);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-sm font-semibold text-[#FAFAFA]">Per-Brand Rescue Policies</h2>
          <p className="text-xs text-[#A1A1AA]">
            Configure tone, allowed TMS write-back actions, and supported languages per D2C brand.
          </p>
        </div>
        {savedMsg && (
          <div className="rounded-md border border-[rgba(16,185,129,0.25)] bg-[rgba(16,185,129,0.12)] px-3 py-1.5 text-xs font-medium text-[#34D399]">
            {savedMsg}
          </div>
        )}
      </div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {brands.map((b) => (
          <div
            key={b.brand_name}
            className="rounded-xl border border-[#27272A] bg-[#18181B] p-4 space-y-3"
          >
            <div className="flex items-center justify-between">
              <div>
                <div className="text-sm font-semibold text-[#FAFAFA]">{b.brand_name}</div>
                <div className="text-[11px] text-[#A1A1AA]">{formatTone(b.tone)}</div>
              </div>
              <button
                type="button"
                onClick={() => handleSave(b)}
                disabled={saving === b.brand_name}
                className="inline-flex items-center gap-1.5 rounded-md bg-[#FAFAFA] px-3 py-1.5 text-xs font-semibold text-[#09090B] hover:bg-[#E4E4E7] disabled:opacity-50 transition"
              >
                <Save className="h-3.5 w-3.5" /> {saving === b.brand_name ? "Saving…" : "Save"}
              </button>
            </div>

            <div className="grid grid-cols-2 gap-2.5 text-xs">
              <label className="space-y-1">
                <span className="text-[11px] text-[#71717A]">Tone Key</span>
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
                    <option value={b.tone}>{formatTone(b.tone)}</option>
                  )}
                  {TONE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="space-y-1">
                <span className="text-[11px] text-[#71717A]">Support Contact</span>
                <input
                  value={b.support_contact}
                  onChange={(e) =>
                    setBrands((prev) =>
                      prev.map((x) =>
                        x.brand_name === b.brand_name ? { ...x, support_contact: e.target.value } : x
                      )
                    )
                  }
                  className="w-full rounded-md border border-[#27272A] bg-[#09090B] px-2.5 py-1.5 text-[#FAFAFA] focus:border-[#14B8A6] focus:outline-none"
                />
              </label>
            </div>

            <div className="text-xs">
              <div className="mb-1.5 text-[11px] text-[#71717A]">Allowed Actions</div>
              <div className="flex flex-wrap gap-1.5">
                {ALL_ACTIONS.map((a) => (
                  <button
                    type="button"
                    key={a}
                    onClick={() => toggleItem(b.brand_name, "allowed_actions", a)}
                    className={`rounded-md border px-2.5 py-1 text-[11px] font-medium transition ${
                      b.allowed_actions.includes(a)
                        ? "border-[rgba(16,185,129,0.25)] bg-[rgba(16,185,129,0.12)] text-[#34D399]"
                        : "border-[#27272A] bg-[#09090B] text-[#71717A] hover:text-[#A1A1AA]"
                    }`}
                  >
                    {formatActionLabel(a)}
                  </button>
                ))}
              </div>
            </div>

            <div className="text-xs">
              <div className="mb-1.5 text-[11px] text-[#71717A]">Supported Languages</div>
              <div className="flex flex-wrap gap-1.5">
                {ALL_LANGS.map((l) => (
                  <button
                    type="button"
                    key={l}
                    onClick={() => toggleItem(b.brand_name, "supported_languages", l)}
                    className={`rounded-md border px-2.5 py-1 text-[11px] font-medium uppercase transition ${
                      b.supported_languages.includes(l)
                        ? "border-[rgba(20,184,166,0.28)] bg-[rgba(20,184,166,0.12)] text-[#2DD4BF]"
                        : "border-[#27272A] bg-[#09090B] text-[#71717A] hover:text-[#A1A1AA]"
                    }`}
                  >
                    {l}
                  </button>
                ))}
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}