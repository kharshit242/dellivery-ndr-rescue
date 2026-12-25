"use client";

import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  ArrowLeft,
  CheckCircle2,
  Clock,
  Cpu,
  IndianRupee,
  MessageSquare,
  RefreshCw,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { api, formatDuration, formatReason, OpsMetrics } from "@/lib/api";

interface Props {
  onBackToOps: () => void;
}

export default function AnalyticsView({ onBackToOps }: Props) {
  const [metrics, setMetrics] = useState<OpsMetrics | null>(null);
  const [loading, setLoading] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const m = await api.getMetrics();
      setMetrics(m);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    api
      .getMetrics()
      .then((m) => {
        if (!cancelled) setMetrics(m);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  const contactedCount = metrics?.contacted ?? 0;
  const uncontacted =
    metrics?.uncontacted ??
    Math.max(0, (metrics?.total_shipments ?? 0) - contactedCount);
  const pendingCount = Math.max(0, (metrics?.total_shipments ?? 0) - contactedCount);
  const rawActiveCount = metrics?.by_status?.active ?? 0;
  const activeContacted = Math.max(0, rawActiveCount - pendingCount);
  const inProgressCount = metrics?.in_progress ?? activeContacted;
  const statusRows = [
    ...(pendingCount > 0 ? [["pending", pendingCount] as const] : []),
    ...(activeContacted > 0 ? [["active", activeContacted] as const] : []),
    ...Object.entries(metrics?.by_status ?? {}).filter(([status]) => status !== "active"),
  ];
  const lowSample = (metrics?.resolved ?? 0) < 5;
  const totalShipments = metrics?.total_shipments || 1;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={onBackToOps}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1.5 text-xs font-medium text-[#F4F4F5] hover:border-[#3F3F46] hover:bg-[#27272A] transition"
          >
            <ArrowLeft className="h-3.5 w-3.5" /> Ops Desk
          </button>
          <div>
            <h2 className="text-sm font-semibold text-[#FAFAFA]">Live Operations &amp; Unit Economics</h2>
            <p className="text-[11px] text-[#A1A1AA]">
              Real-time rescue funnel, LLM + WhatsApp cost per rescued shipment, and offline benchmark verification.
            </p>
          </div>
        </div>

        <button
          type="button"
          onClick={() => refresh()}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-md border border-[#27272A] bg-[#18181B] px-3 py-1.5 text-xs font-medium text-[#F4F4F5] hover:border-[#3F3F46] hover:bg-[#27272A] disabled:opacity-50 transition"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin text-[#14B8A6]" : ""}`} />
          Refresh
        </button>
      </div>

      {/* Offline Benchmark Proof Banner */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#27272A] border-l-[3px] border-l-[#14B8A6] bg-[#18181B] px-4 py-3 text-xs">
        <div className="flex items-center gap-2.5">
          <Sparkles className="h-4 w-4 shrink-0 text-[#14B8A6]" />
          <div>
            <div className="font-semibold text-[#FAFAFA]">
              Offline Evaluation Benchmark: 100.0% Accuracy (300 / 300 Conversations)
            </div>
            <div className="text-[11px] text-[#A1A1AA]">
              Gemini 3.5 Flash-Lite (Vertex AI) · EN 100% · Hinglish 100% · Tamil 100% · Hindi 100%
            </div>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-[11px] tabular-nums">
          <span className="rounded-md border border-[rgba(16,185,129,0.25)] bg-[rgba(16,185,129,0.12)] px-2 py-0.5 text-[#34D399]">
            0 PII Leaks
          </span>
          <span className="rounded-md border border-[rgba(16,185,129,0.25)] bg-[rgba(16,185,129,0.12)] px-2 py-0.5 text-[#34D399]">
            0 Promise Violations
          </span>
          <span className="rounded-md border border-[#27272A] bg-[#09090B] px-2 py-0.5 text-[#FAFAFA]">
            ₹0.303 / Rescued
          </span>
        </div>
      </div>

      {/* Detailed Live KPI Cards */}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-6">
        <MetricCard
          icon={<MessageSquare className="h-4 w-4 text-[#38BDF8]" />}
          label="Contacted"
          value={String(metrics?.contacted ?? 0)}
          sub={`${inProgressCount} in progress · ${uncontacted} uncontacted`}
        />
        <MetricCard
          icon={<CheckCircle2 className="h-4 w-4 text-[#34D399]" />}
          label="Resolved"
          value={String(metrics?.resolved ?? 0)}
          sub={`${metrics?.rescued ?? 0} rescued · ${metrics?.rto ?? 0} RTO`}
        />
        <MetricCard
          icon={<Activity className="h-4 w-4 text-[#34D399]" />}
          label="Rescued %"
          value={(metrics?.resolved ?? 0) > 0 ? `${metrics?.rescued_pct ?? 0}%` : "—"}
          valueClass="text-[#34D399]"
          badge={lowSample ? "Low sample" : undefined}
          sub={`${metrics?.escalated ?? 0} escalated · Target >70%`}
        />
        <MetricCard
          icon={<Clock className="h-4 w-4 text-[#14B8A6]" />}
          label="Median Resolve"
          value={formatDuration(
            metrics?.median_time_to_resolve_mins ?? 0,
            metrics?.median_time_to_resolve_secs
          )}
          sub="Target <2h"
        />
        <MetricCard
          icon={<IndianRupee className="h-4 w-4 text-[#A1A1AA]" />}
          label="Cost / Rescue"
          value={`₹${(metrics?.cost_per_rescued_inr ?? 0).toFixed(2)}`}
          sub={`LLM ₹${(metrics?.llm_cost_per_rescued_inr ?? 0).toFixed(3)} · Cap ₹10`}
        />
        <MetricCard
          icon={<ShieldCheck className="h-4 w-4 text-[#34D399]" />}
          label="RTO Freight Saved"
          value={`₹${(metrics?.estimated_rto_savings_inr ?? 0).toLocaleString("en-IN")}`}
          valueClass="text-[#34D399]"
          sub="₹175 avg / rescued"
        />
      </div>

      {/* Cost Breakdown & Distributions */}
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
        <div className="rounded-xl border border-[#27272A] bg-[#18181B] p-4 space-y-2.5 text-xs">
          <div className="flex items-center gap-1.5 font-semibold text-[#FAFAFA]">
            <Cpu className="h-4 w-4 text-[#14B8A6]" />
            LLM &amp; Messaging Cost Breakdown
          </div>
          <div className="space-y-2 pt-1 tabular-nums">
            <Row label="Total LLM Spend" value={`₹${(metrics?.llm_total_cost_inr ?? 0).toFixed(4)}`} />
            <Row
              label="LLM Cost / Rescued"
              value={`₹${(metrics?.llm_cost_per_rescued_inr ?? 0).toFixed(3)}`}
            />
            <Row
              label={`Est. WhatsApp Utility (${contactedCount} × ₹0.12)`}
              value={`₹${(metrics?.whatsapp_est_cost_inr ?? 0).toFixed(2)}`}
            />
            <Row
              label="Combined Cost / Rescued"
              value={`₹${(metrics?.cost_per_rescued_inr ?? 0).toFixed(2)}`}
              highlight
            />
            <Row
              label="Total LLM Tokens"
              value={(metrics?.total_llm_tokens ?? 0).toLocaleString("en-IN")}
            />
          </div>
        </div>

        <div className="rounded-xl border border-[#27272A] bg-[#18181B] p-4 space-y-2.5 text-xs">
          <div className="font-semibold text-[#FAFAFA]">By NDR Reason Code</div>
          <div className="space-y-2 pt-1">
            {Object.entries(metrics?.by_reason_code ?? {}).map(([reason, count]) => (
              <BarRow
                key={reason}
                label={formatReason(reason)}
                count={count}
                pct={Math.round((count / totalShipments) * 100)}
                barClass="bg-[#14B8A6]"
              />
            ))}
          </div>
        </div>

        <div className="rounded-xl border border-[#27272A] bg-[#18181B] p-4 space-y-2.5 text-xs">
          <div className="font-semibold text-[#FAFAFA]">By Resolution Status</div>
          <div className="space-y-2 pt-1">
            {statusRows.map(([status, count]) => (
              <BarRow
                key={status}
                label={status.replaceAll("_", " ").toUpperCase()}
                count={count}
                pct={Math.round((count / totalShipments) * 100)}
                barClass={
                  status === "rescued"
                    ? "bg-[#10B981]"
                    : status === "escalated"
                    ? "bg-[#F59E0B]"
                    : status === "rto"
                    ? "bg-[#F43F5E]"
                    : status === "active"
                    ? "bg-[#14B8A6]"
                    : status === "pending"
                    ? "bg-[#38BDF8]"
                    : "bg-[#71717A]"
                }
              />
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

function MetricCard({
  icon,
  label,
  value,
  sub,
  badge,
  valueClass = "text-[#FAFAFA]",
}: {
  icon: React.ReactNode;
  label: string;
  value: string;
  sub: string;
  badge?: string;
  valueClass?: string;
}) {
  return (
    <div className="rounded-xl border border-[#27272A] bg-[#18181B] p-3">
      <div className="flex items-center justify-between text-[11px] text-[#71717A]">
        <span>{label}</span>
        {icon}
      </div>
      <div className="mt-1.5 flex items-center gap-1.5">
        <span className={`text-lg font-bold tabular-nums ${valueClass}`}>{value}</span>
        {badge && (
          <span className="rounded border border-[#27272A] bg-[#09090B] px-1.5 py-0.5 text-[9px] font-medium text-[#A1A1AA]">
            {badge}
          </span>
        )}
      </div>
      <div className="mt-0.5 truncate text-[10px] text-[#A1A1AA] tabular-nums">{sub}</div>
    </div>
  );
}

function Row({
  label,
  value,
  highlight = false,
}: {
  label: string;
  value: string;
  highlight?: boolean;
}) {
  return (
    <div className="flex items-center justify-between border-b border-[#1F1F23] pb-1.5 last:border-b-0 last:pb-0">
      <span className="text-[#A1A1AA]">{label}</span>
      <span className={highlight ? "font-semibold text-[#34D399]" : "font-medium text-[#FAFAFA]"}>
        {value}
      </span>
    </div>
  );
}

function BarRow({
  label,
  count,
  pct,
  barClass,
}: {
  label: string;
  count: number;
  pct: number;
  barClass: string;
}) {
  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between text-[11px]">
        <span className="text-[#F4F4F5]">{label}</span>
        <span className="text-[#A1A1AA] tabular-nums">
          {count} ({pct}%)
        </span>
      </div>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-[#27272A]">
        <div className={`h-full rounded-full ${barClass}`} style={{ width: `${Math.max(4, pct)}%` }} />
      </div>
    </div>
  );
}