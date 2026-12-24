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
            className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/5 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-white/10"
          >
            <ArrowLeft className="h-3.5 w-3.5" /> Ops Desk
          </button>
          <div>
            <h2 className="text-sm font-semibold text-white">Live Operations &amp; Unit Economics</h2>
            <p className="text-[11px] text-slate-400">
              Real-time rescue funnel, LLM + WhatsApp cost per rescued shipment, and offline benchmark verification.
            </p>
          </div>
        </div>

        <button
          type="button"
          onClick={() => refresh()}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/5 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-white/10 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </button>
      </div>

      {/* Offline Benchmark Proof Banner */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-indigo-400/25 bg-indigo-500/10 px-4 py-3 text-xs">
        <div className="flex items-center gap-2.5">
          <Sparkles className="h-4 w-4 shrink-0 text-indigo-300" />
          <div>
            <div className="font-semibold text-indigo-100">
              Offline Evaluation Benchmark: 99.67% Accuracy (299 / 300 Conversations)
            </div>
            <div className="text-[11px] text-indigo-200/80">
              Gemini 3.5 Flash-Lite (Vertex AI) · EN 100% · Hinglish 100% · Tamil 100% · Hindi 98.6%
            </div>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-[11px] tabular-nums">
          <span className="rounded-md border border-emerald-400/30 bg-emerald-500/15 px-2 py-0.5 text-emerald-200">
            0 PII Leaks
          </span>
          <span className="rounded-md border border-emerald-400/30 bg-emerald-500/15 px-2 py-0.5 text-emerald-200">
            0 Promise Violations
          </span>
          <span className="rounded-md border border-white/15 bg-white/5 px-2 py-0.5 text-slate-200">
            ₹0.304 / Rescued
          </span>
        </div>
      </div>

      {/* Detailed Live KPI Cards */}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-6">
        <MetricCard
          icon={<MessageSquare className="h-4 w-4 text-slate-300" />}
          label="Contacted"
          value={String(metrics?.contacted ?? 0)}
          sub={`${uncontacted} pending · ${metrics?.total_shipments ?? 0} total`}
        />
        <MetricCard
          icon={<CheckCircle2 className="h-4 w-4 text-emerald-400" />}
          label="Resolved"
          value={String(metrics?.resolved ?? 0)}
          sub={`${metrics?.rescued ?? 0} rescued · ${metrics?.rto ?? 0} RTO`}
        />
        <MetricCard
          icon={<Activity className="h-4 w-4 text-emerald-300" />}
          label="Rescued %"
          value={(metrics?.resolved ?? 0) > 0 ? `${metrics?.rescued_pct ?? 0}%` : "—"}
          badge={lowSample ? "Low sample" : undefined}
          sub={`${metrics?.escalated ?? 0} escalated · Target >70%`}
        />
        <MetricCard
          icon={<Clock className="h-4 w-4 text-indigo-300" />}
          label="Median Resolve"
          value={formatDuration(
            metrics?.median_time_to_resolve_mins ?? 0,
            metrics?.median_time_to_resolve_secs
          )}
          sub="Target <2h"
        />
        <MetricCard
          icon={<IndianRupee className="h-4 w-4 text-amber-300" />}
          label="Cost / Rescue"
          value={`₹${(metrics?.cost_per_rescued_inr ?? 0).toFixed(2)}`}
          sub={`LLM ₹${(metrics?.llm_cost_per_rescued_inr ?? 0).toFixed(3)} · Cap ₹10`}
        />
        <MetricCard
          icon={<ShieldCheck className="h-4 w-4 text-emerald-300" />}
          label="RTO Freight Saved"
          value={`₹${(metrics?.estimated_rto_savings_inr ?? 0).toLocaleString("en-IN")}`}
          sub="₹175 avg / rescued"
        />
      </div>

      {/* Cost Breakdown & Distributions */}
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
        <div className="rounded-xl border border-white/10 bg-white/[0.03] p-4 space-y-2.5 text-xs">
          <div className="flex items-center gap-1.5 font-semibold text-white">
            <Cpu className="h-4 w-4 text-indigo-300" />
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

        <div className="rounded-xl border border-white/10 bg-white/[0.03] p-4 space-y-2.5 text-xs">
          <div className="font-semibold text-white">By NDR Reason Code</div>
          <div className="space-y-2 pt-1">
            {Object.entries(metrics?.by_reason_code ?? {}).map(([reason, count]) => (
              <BarRow
                key={reason}
                label={formatReason(reason)}
                count={count}
                pct={Math.round((count / totalShipments) * 100)}
                barClass="bg-indigo-400/70"
              />
            ))}
          </div>
        </div>

        <div className="rounded-xl border border-white/10 bg-white/[0.03] p-4 space-y-2.5 text-xs">
          <div className="font-semibold text-white">By Resolution Status</div>
          <div className="space-y-2 pt-1">
            {statusRows.map(([status, count]) => (
              <BarRow
                key={status}
                label={status.replaceAll("_", " ").toUpperCase()}
                count={count}
                pct={Math.round((count / totalShipments) * 100)}
                barClass={
                  status === "rescued"
                    ? "bg-emerald-400/75"
                    : status === "escalated"
                    ? "bg-amber-400/75"
                    : status === "rto"
                    ? "bg-rose-400/75"
                    : status === "active"
                    ? "bg-indigo-400/70"
                    : "bg-slate-400/60"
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
}: {
  icon: React.ReactNode;
  label: string;
  value: string;
  sub: string;
  badge?: string;
}) {
  return (
    <div className="rounded-xl border border-white/10 bg-white/[0.03] p-3">
      <div className="flex items-center justify-between text-[11px] text-slate-400">
        <span>{label}</span>
        {icon}
      </div>
      <div className="mt-1.5 flex items-center gap-1.5">
        <span className="text-lg font-bold text-white tabular-nums">{value}</span>
        {badge && (
          <span className="rounded border border-amber-400/30 bg-amber-500/15 px-1.5 py-0.5 text-[9px] font-medium text-amber-300">
            {badge}
          </span>
        )}
      </div>
      <div className="mt-0.5 truncate text-[10px] text-slate-400 tabular-nums">{sub}</div>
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
    <div className="flex items-center justify-between border-b border-white/5 pb-1.5 last:border-b-0 last:pb-0">
      <span className="text-slate-400">{label}</span>
      <span className={highlight ? "font-semibold text-emerald-300" : "font-medium text-slate-100"}>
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
        <span className="text-slate-300">{label}</span>
        <span className="text-slate-400 tabular-nums">
          {count} ({pct}%)
        </span>
      </div>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/5">
        <div className={`h-full rounded-full ${barClass}`} style={{ width: `${Math.max(4, pct)}%` }} />
      </div>
    </div>
  );
}