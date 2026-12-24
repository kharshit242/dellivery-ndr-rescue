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
    <div className="min-h-screen lg:h-screen lg:overflow-hidden flex flex-col bg-[#09090B] text-[#F4F4F5]">
      {/* Slim 1-line Header (~48px) */}
      <header className="shrink-0 h-12 border-b border-[#27272A] bg-[#09090B] px-4">
        <div className="mx-auto flex h-full max-w-[1600px] items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-[#27272A] bg-[#18181B] text-[#14B8A6]">
              <Truck className="h-4 w-4" />
            </div>
            <h1 className="truncate text-sm font-semibold tracking-tight text-[#FAFAFA]">
              Dellivery NDR Rescue
            </h1>
            <span
              title="All timestamps displayed in Indian Standard Time (Asia/Kolkata)"
              className="hidden sm:inline-flex items-center rounded border border-[#27272A] bg-[#18181B] px-1.5 py-0.5 text-[10px] font-medium text-[#71717A]"
            >
              IST
            </span>
          </div>

          <nav className="flex items-center gap-1 rounded-lg border border-[#27272A] bg-[#09090B] p-0.5">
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
      <main className="flex-1 min-h-0 flex flex-col bg-[#111216]">
        {tab === "ops" && (
          <OpsConsole onOpenCustomerChat={openSimulator} />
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
      className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition whitespace-nowrap ${
        active
          ? "border-[#3F3F46] bg-[#18181B] text-[#FAFAFA]"
          : "border-transparent text-[#A1A1AA] hover:bg-[#18181B]/70 hover:text-[#FAFAFA]"
      }`}
    >
      <span className={active ? "text-[#14B8A6]" : "text-[#71717A]"}>{icon}</span>
      <span>{label}</span>
    </button>
  );
}