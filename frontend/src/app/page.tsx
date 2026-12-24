"use client";

import { useState } from "react";
import { BarChart3, Headset, Sliders, Truck, UserRound } from "lucide-react";
import AnalyticsView from "@/components/AnalyticsView";
import BrandConfigsTab from "@/components/BrandConfigsTab";
import CustomerSimulator from "@/components/CustomerSimulator";
import OpsConsole from "@/components/OpsConsole";

type AppTab = "ops" | "chat" | "brands" | "analytics";

export default function HomePage() {
  const [tab, setTab] = useState<AppTab>("ops");
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [activeAwb, setActiveAwb] = useState<string | null>(null);

  const openSimulator = (convId: string, awb: string) => {
    setActiveConvId(convId);
    setActiveAwb(awb);
    setTab("chat");
  };

  return (
    <div className="min-h-screen lg:h-screen lg:overflow-hidden flex flex-col text-slate-100">
      {/* Slim 1-line Header (~48px) */}
      <header className="shrink-0 h-12 border-b border-white/10 bg-[#080d1c]/90 backdrop-blur-xl px-4">
        <div className="mx-auto flex h-full max-w-[1600px] items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-indigo-400/30 bg-indigo-500/20 text-indigo-200">
              <Truck className="h-4 w-4" />
            </div>
            <h1 className="truncate text-sm font-semibold tracking-tight text-white">
              Dellivery NDR Rescue
            </h1>
            <span
              title="All timestamps displayed in Indian Standard Time (Asia/Kolkata)"
              className="hidden sm:inline-flex items-center rounded border border-white/10 bg-white/5 px-1.5 py-0.5 text-[10px] font-medium text-slate-400"
            >
              IST
            </span>
          </div>

          <nav className="flex items-center gap-1 rounded-xl border border-white/10 bg-white/[0.03] p-0.5">
            <NavTab
              active={tab === "ops"}
              onClick={() => setTab("ops")}
              icon={<Headset className="h-3.5 w-3.5" />}
              label="Ops Desk"
            />
            <NavTab
              active={tab === "chat"}
              onClick={() => setTab("chat")}
              icon={<UserRound className="h-3.5 w-3.5" />}
              label="Customer Simulator"
            />
            <NavTab
              active={tab === "brands"}
              onClick={() => setTab("brands")}
              icon={<Sliders className="h-3.5 w-3.5" />}
              label="Brand Policies"
            />
            <NavTab
              active={tab === "analytics"}
              onClick={() => setTab("analytics")}
              icon={<BarChart3 className="h-3.5 w-3.5" />}
              label="Analytics"
            />
          </nav>
        </div>
      </header>

      {/* Main Viewport Region */}
      <main className="flex-1 min-h-0 flex flex-col">
        {tab === "ops" && (
          <OpsConsole
            onOpenCustomerChat={openSimulator}
            onOpenAnalytics={() => setTab("analytics")}
          />
        )}
        {tab === "chat" && (
          <div className="flex-1 min-h-0 overflow-y-auto lg:overflow-hidden mx-auto w-full max-w-[1600px] p-3.5">
            <CustomerSimulator
              activeConvId={activeConvId}
              activeAwb={activeAwb}
              onSelectConv={(id, awb) => {
                setActiveConvId(id);
                setActiveAwb(awb);
              }}
            />
          </div>
        )}
        {tab === "brands" && (
          <div className="flex-1 min-h-0 overflow-y-auto mx-auto w-full max-w-[1400px] p-4">
            <BrandConfigsTab />
          </div>
        )}
        {tab === "analytics" && (
          <div className="flex-1 min-h-0 overflow-y-auto mx-auto w-full max-w-[1400px] p-4">
            <AnalyticsView onBackToOps={() => setTab("ops")} />
          </div>
        )}
      </main>
    </div>
  );
}

function NavTab({
  active,
  onClick,
  icon,
  label,
}: {
  active: boolean;
  onClick: () => void;
  icon: React.ReactNode;
  label: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition whitespace-nowrap ${
        active
          ? "border-indigo-400/35 bg-indigo-500/20 text-indigo-100"
          : "border-transparent text-slate-400 hover:bg-white/5 hover:text-slate-100"
      }`}
    >
      {icon}
      <span>{label}</span>
    </button>
  );
}