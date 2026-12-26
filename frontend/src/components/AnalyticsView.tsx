"use client";

import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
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
import { api, EvalReport, formatDuration, formatReason, OpsMetrics } from "@/lib/api";

interface Props {
  onBackToOps: () => void;
}

export default function AnalyticsView({ onBackToOps }: Props) {
  const [metrics, setMetrics] = useState<OpsMetrics | null>(null);
  const [evalReport, setEvalReport] = useState<EvalReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [stale, setStale] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [evalError, setEvalError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    setEvalError(null);
    const [mRes, repRes] = await Promise.allSettled([
      api.getMetrics(),
      api.getEvalReport(),
    ]);
    if (mRes.status === "fulfilled") {
      setMetrics(mRes.value);
      setStale(false);
    } else {
      setStale(true);
      setError(mRes.reason instanceof Error ? mRes.reason.message : "Failed to load live analytics.");
    }
    if (repRes.status === "fulfilled") {
      if (repRes.value && repRes.value.total_conversations) {
        setEvalReport(repRes.value);
      } else {
        setEvalReport(null);
      }
    } else {
      setEvalError(
        repRes.reason instanceof Error ? repRes.reason.message : "Failed to load offline eval report."
      );
    }
    setLoading(false);
  }, []);

  useEffect(() => {
    let cancelled = false;
    Promise.allSettled([api.getMetrics(), api.getEvalReport()]).then(([mRes, repRes]) => {
      if (cancelled) return;
      if (mRes.status === "fulfilled") {
        setMetrics(mRes.value);
        setStale(false);
        setError(null);
      } else {
        setStale(true);
        setError(mRes.reason instanceof Error ? mRes.reason.message : "Failed to load live analytics.");
      }
      if (repRes.status === "fulfilled") {
        if (repRes.value && repRes.value.total_conversations) {
          setEvalReport(repRes.value);
        } else {
          setEvalReport(null);
        }
        setEvalError(null);
      } else {
        setEvalError(
          repRes.reason instanceof Error ? repRes.reason.message : "Failed to load offline eval report."
        );
      }
      setLoading(false);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const contactedCount = metrics?.contacted ?? 0;
  const uncontacted =
    metrics?.uncontacted ?? Math.max(0, (metrics?.total_shipments ?? 0) - contactedCount);
  const inProgressCount = metrics?.in_progress ?? 0;
  const statusRows = Object.entries(metrics?.by_status ?? {}).sort((a, b) => b[1] - a[1]);
  const lowSample = (metrics?.resolved ?? 0) < 5;
  const totalShipments = metrics?.total_shipments || 1;
  const rescuedBooked = metrics?.rescued_booked ?? metrics?.rescued ?? 0;
  const inclEscRate = metrics?.rescue_rate_incl_escalated_pct;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={onBackToOps}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1.5 text-xs font-medium text-[#F4F4F5] hover:border-[#3F3F46] hover:bg-[#27272A] transition min-h-[28px]"
          >
            <ArrowLeft className="h-3.5 w-3.5" /> Ops Desk
          </button>
          <div>
            <h2 className="text-sm font-semibold text-[#FAFAFA]">Live Operations &amp; Unit Economics</h2>
            <p className="text-[11px] text-[#A1A1AA]">
              Booked rescue funnel, LLM + WhatsApp cost per booked rescue, and dynamic offline benchmark report.
            </p>
          </div>
        </div>

        <button
          type="button"
          onClick={() => refresh()}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-md border border-[#27272A] bg-[#18181B] px-3 py-1.5 text-xs font-medium text-[#F4F4F5] hover:border-[#3F3F46] hover:bg-[#27272A] disabled:opacity-50 transition min-h-[28px]"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin text-[#14B8A6]" : ""}`} />
          Refresh
        </button>
      </div>

      {error && (
        <div
          role="alert"
          className="flex items-center justify-between gap-3 rounded-lg border border-[rgba(244,63,94,0.35)] bg-[rgba(244,63,94,0.12)] px-3.5 py-2.5 text-xs text-[#FDA4AF]"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{error}{stale && metrics ? " (Showing cached data)" : ""}</span>
          </div>
          <button
            type="button"
            onClick={refresh}
            className="inline-flex items-center gap-1 rounded border border-[rgba(244,63,94,0.4)] px-2.5 py-1 text-xs font-medium text-[#FAFAFA]"
          >
            Retry
          </button>
        </div>
      )}

      {/* Dynamic Offline Benchmark Proof Banner loaded from eval/eval_report.json (AUD-45) */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#27272A] border-l-[3px] border-l-[#14B8A6] bg-[#18181B] px-4 py-3 text-xs">
        <div className="flex items-center gap-2.5">
          <Sparkles className="h-4 w-4 shrink-0 text-[#14B8A6]" />
          <div>
            <div className="font-semibold text-[#FAFAFA]">
              {evalReport?.total_conversations
                ? `Offline Eval Report (eval_report.json): ${evalReport.accuracy_pct}% Accuracy (${evalReport.passed} / ${evalReport.total_conversations})`
                : evalError
                ? "Offline Eval Report unavailable"
                : "Offline Eval Report: Run eval/run_eval.py to generate eval_report.json"}
            </div>
            <div className={`text-[11px] ${evalError ? "text-[#FDA4AF]" : "text-[#A1A1AA]"}`}>
              {evalError
                ? `${evalError} — Click Refresh to retry.`
                : evalReport?.by_language
                ? `${evalReport.model || "Gemini"} · ` +
                  Object.entries(evalReport.by_language)
                    .map(([k, v]) => `${k.toUpperCase()} ${v.accuracy_pct}%`)
                    .join(" · ")
                : "Synthetic offline benchmark (distinct from live tenant KPIs below)"}
            </div>
          </div>
        </div>
        {evalReport?.total_conversations && (
          <div className="flex flex-wrap items-center gap-2 text-[11px] tabular-nums">
            <span className="rounded-md border border-[rgba(16,185,129,0.25)] bg-[rgba(16,185,129,0.12)] px-2 py-0.5 text-[#34D399]">
              {evalReport.pii_leaks ?? 0} PII Leaks
            </span>
            <span className="rounded-md border border-[rgba(16,185,129,0.25)] bg-[rgba(16,185,129,0.12)] px-2 py-0.5 text-[#34D399]">
              {evalReport.promise_violations ?? 0} Promise Violations
            </span>
            <span className="rounded-md border border-[#27272A] bg-[#09090B] px-2 py-0.5 text-[#FAFAFA]">
              ₹{(evalReport.cost_per_rescued_shipment_inr ?? 0).toFixed(3)} / Booked Rescue
            </span>
          </div>
        )}
      </div>

      {/* Loading skeleton prevents CLS on initial mount (AUD-29) */}
      {loading && !metrics ? (
        <div aria-busy="true" aria-label="Loading analytics" className="space-y-3 animate-pulse">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-6">
            {[1, 2, 3, 4, 5, 6].map((n) => (
              <div key={n} className="h-[88px] rounded-xl border border-[#27272A] bg-[#18181B]" />
            ))}
          </div>
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
            {[1, 2, 3].map((n) => (
              <div key={n} className="h-52 rounded-xl border border-[#27272A] bg-[#18181B]" />
            ))}
          </div>
        </div>
      ) : (
      <>
      {/* Detailed Live KPI Cards (AUD-44: explicitly labels Booked Rescues & includes escalations) */}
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
          sub={`${rescuedBooked} booked · ${metrics?.rto ?? 0} RTO · Delivered: N/A (mock TMS)`}
        />
        <MetricCard
          icon={<Activity className="h-4 w-4 text-[#34D399]" />}
          label="Booked Rescue %"
          value={
            (metrics?.resolved ?? 0) + (metrics?.escalated ?? 0) > 0
              ? `${inclEscRate ?? metrics?.rescued_pct ?? 0}%`
              : "—"
          }
          valueClass="text-[#34D399]"
          badge={lowSample ? "Low sample" : undefined}
          sub={
            inclEscRate !== undefined
              ? `Incl. ${metrics?.escalated ?? 0} escalated (${metrics?.rescued_pct ?? 0}% excl. esc.)`
              : `${metrics?.escalated ?? 0} escalated · TMS booking rate`
          }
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
          label="Cost / Booked Rescue"
          value={`₹${(metrics?.cost_per_rescued_inr ?? 0).toFixed(2)}`}
          sub={`LLM ₹${(metrics?.llm_cost_per_rescued_inr ?? 0).toFixed(3)} · Cap ₹10`}
        />
        <MetricCard
          icon={<ShieldCheck className="h-4 w-4 text-[#34D399]" />}
          label="Est. RTO Saved"
          value={`₹${(metrics?.estimated_rto_savings_inr ?? 0).toLocaleString("en-IN")}`}
          valueClass="text-[#34D399]"
          sub="₹175 est. / booked rescue"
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
              label="LLM Cost / Booked Rescue"
              value={`₹${(metrics?.llm_cost_per_rescued_inr ?? 0).toFixed(3)}`}
            />
            <Row
              label={`Est. WhatsApp Utility (${contactedCount} × ₹0.12)`}
              value={`₹${(metrics?.whatsapp_est_cost_inr ?? 0).toFixed(2)}`}
            />
            <Row
              label="Combined Cost / Booked Rescue"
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
                    ? "bg-[#34D399]"
                    : status === "escalated"
                    ? "bg-[#FBBF24]"
                    : status === "rto"
                    ? "bg-[#F43F5E]"
                    : status === "pending"
                    ? "bg-[#71717A]"
                    : "bg-[#38BDF8]"
                }
              />
            ))}
          </div>
        </div>
      </div>
      </>
      )}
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
      <div className="flex items-center justify-between text-[11px] text-[#A1A1AA]">
        <span>{label}</span>
        {icon}
      </div>
      <div className="mt-1.5 flex items-center gap-1.5">
        <span className={`text-lg font-bold tabular-nums ${valueClass}`}>{value}</span>
        {badge && (
          <span className="rounded border border-[rgba(245,158,11,0.3)] bg-[rgba(245,158,11,0.12)] px-1.5 py-0.5 text-[9px] font-medium text-[#FBBF24]">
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
    <div className="flex items-center justify-between border-b border-[#27272A] pb-1.5 last:border-b-0 last:pb-0">
      <span className="text-[#A1A1AA]">{label}</span>
      <span className={highlight ? "font-semibold text-[#34D399]" : "font-medium text-[#FAFAFA]"}>
        {value}
      </span>
    </div>
  );
}

const BAR_FILL_HEX: Record<string, string> = {
  "bg-[#14B8A6]": "#14B8A6",
  "bg-[#34D399]": "#34D399",
  "bg-[#FBBF24]": "#FBBF24",
  "bg-[#F43F5E]": "#F43F5E",
  "bg-[#71717A]": "#71717A",
  "bg-[#38BDF8]": "#38BDF8",
};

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
  const fill = BAR_FILL_HEX[barClass] || "#14B8A6";
  const clamped = Math.min(100, Math.max(4, pct));
  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between text-[11px]">
        <span className="text-[#E4E4E7]">{label}</span>
        <span className="text-[#A1A1AA] tabular-nums">
          {count} ({pct}%)
        </span>
      </div>
      <svg
        aria-hidden="true"
        viewBox="0 0 100 6"
        preserveAspectRatio="none"
        className="block h-1.5 w-full rounded-full bg-[#27272A]"
      >
        <rect x="0" y="0" width={clamped} height="6" rx="3" fill={fill} />
      </svg>
    </div>
  );
}
