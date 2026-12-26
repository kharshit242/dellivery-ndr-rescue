"use client";

import { useCallback, useEffect, useState } from "react";
import { BarChart3, Headset, LogOut, Sliders, Truck, UserRound } from "lucide-react";
import AnalyticsView from "@/components/AnalyticsView";
import BrandConfigsTab from "@/components/BrandConfigsTab";
import CustomerSimulator from "@/components/CustomerSimulator";
import OpsConsole from "@/components/OpsConsole";
import OpsLoginGate from "@/components/OpsLoginGate";
import {
  api,
  clearOpsSession,
  clearSimulatorSession,
  getOpsToken,
  getOpsUser,
  getSimulatorSession,
  OPS_AUTH_EXPIRED_EVENT,
  OpsUser,
  saveSimulatorSession,
} from "@/lib/api";

type AppTab = "ops" | "chat" | "brands" | "analytics";

function parseTabFromUrl(): AppTab {
  if (typeof window === "undefined") return "ops";
  const t = new URLSearchParams(window.location.search).get("tab");
  if (t === "chat" || t === "brands" || t === "analytics" || t === "ops") return t;
  return "ops";
}

function parseAwbFromUrl(): string | null {
  if (typeof window === "undefined") return null;
  return new URLSearchParams(window.location.search).get("awb");
}

export default function HomePage() {
  const [tab, setTabState] = useState<AppTab>("ops");
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [activeAwb, setActiveAwb] = useState<string | null>(null);
  const [opsUser, setOpsUser] = useState<OpsUser | null>(null);
  const [authChecked, setAuthChecked] = useState(false);

  const navigateTab = useCallback((nextTab: AppTab, awb?: string | null) => {
    setTabState(nextTab);
    if (typeof window !== "undefined") {
      const params = new URLSearchParams(window.location.search);
      params.set("tab", nextTab);
      if (awb) {
        params.set("awb", awb);
      } else if (nextTab !== "ops") {
        params.delete("awb");
      }
      const nextUrl = `${window.location.pathname}?${params.toString()}`;
      window.history.pushState({ tab: nextTab }, "", nextUrl);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    const onPopState = () => {
      setTabState(parseTabFromUrl());
      setActiveAwb(parseAwbFromUrl());
    };
    const onAuthExpired = () => {
      setOpsUser(null);
    };
    window.addEventListener("popstate", onPopState);
    window.addEventListener(OPS_AUTH_EXPIRED_EVENT, onAuthExpired);

    Promise.resolve().then(() => {
      if (cancelled) return;
      const initialTab = parseTabFromUrl();
      setTabState(initialTab);
      const urlAwb = parseAwbFromUrl();
      if (urlAwb) setActiveAwb(urlAwb);

      const savedSim = getSimulatorSession();
      if (savedSim?.convId) {
        setActiveConvId(savedSim.convId);
        if (!urlAwb && savedSim.awb) setActiveAwb(savedSim.awb);
      }

      const token = getOpsToken();
      const cached = getOpsUser();
      if (token) {
        if (cached) setOpsUser(cached);
        api
          .getMe()
          .then((u) => {
            if (!cancelled) setOpsUser(u);
          })
          .catch(() => {
            clearOpsSession();
            if (!cancelled) setOpsUser(null);
          })
          .finally(() => {
            if (!cancelled) setAuthChecked(true);
          });
      } else {
        setAuthChecked(true);
      }
    });

    return () => {
      cancelled = true;
      window.removeEventListener("popstate", onPopState);
      window.removeEventListener(OPS_AUTH_EXPIRED_EVENT, onAuthExpired);
    };
  }, []);

  const openSimulator = (convId: string, awb: string) => {
    setActiveConvId(convId);
    setActiveAwb(awb);
    saveSimulatorSession(convId, awb);
    navigateTab("chat", awb);
  };

  const handleLogout = () => {
    void api.logout();
    setOpsUser(null);
  };

  const requiresOpsAuth = tab === "ops" || tab === "brands" || tab === "analytics";

  return (
    <div className="min-h-screen lg:h-screen lg:overflow-hidden flex flex-col bg-[#09090B] text-[#F4F4F5] max-w-full overflow-x-hidden">
      {/* Responsive Header — wraps cleanly on 360px/390px viewports (AUD-24) */}
      <header className="shrink-0 border-b border-[#27272A] bg-[#09090B] px-3 py-2 sm:px-4">
        <div className="mx-auto flex max-w-[1600px] flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-[#27272A] bg-[#18181B] text-[#14B8A6]">
              <Truck className="h-4 w-4" />
            </div>
            <h1 className="truncate text-sm font-semibold tracking-tight text-[#FAFAFA]">
              Dellivery NDR Rescue
            </h1>
            <span
              title="All timestamps displayed in Indian Standard Time (Asia/Kolkata)"
              className="hidden sm:inline-flex items-center rounded border border-[#27272A] bg-[#18181B] px-1.5 py-0.5 text-[10px] font-medium text-[#A1A1AA]"
            >
              IST
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2 max-w-full">
            <nav
              aria-label="Primary navigation"
              className="flex flex-wrap items-center gap-1 rounded-lg border border-[#27272A] bg-[#09090B] p-0.5 max-w-full"
            >
              <NavTab
                active={tab === "ops"}
                onClick={() => navigateTab("ops")}
                icon={<Headset className="h-3.5 w-3.5" />}
                label="Ops Desk"
              />
              <NavTab
                active={tab === "chat"}
                onClick={() => navigateTab("chat")}
                icon={<UserRound className="h-3.5 w-3.5" />}
                label="Simulator"
              />
              <NavTab
                active={tab === "brands"}
                onClick={() => navigateTab("brands")}
                icon={<Sliders className="h-3.5 w-3.5" />}
                label="Policies"
              />
              <NavTab
                active={tab === "analytics"}
                onClick={() => navigateTab("analytics")}
                icon={<BarChart3 className="h-3.5 w-3.5" />}
                label="Analytics"
              />
            </nav>

            {opsUser && (
              <div className="flex items-center gap-2 pl-1">
                <span className="hidden md:inline text-[11px] text-[#A1A1AA] truncate max-w-[140px]">
                  {opsUser.name}
                </span>
                <button
                  type="button"
                  onClick={handleLogout}
                  title="Sign out of Ops Console"
                  className="inline-flex items-center gap-1 rounded-md border border-[#27272A] bg-[#18181B] px-2.5 py-1 text-xs font-medium text-[#D4D4D8] hover:border-[#3F3F46] hover:bg-[#27272A] min-h-[28px]"
                >
                  <LogOut className="h-3.5 w-3.5 text-[#A1A1AA]" />
                  <span className="hidden sm:inline">Sign Out</span>
                </button>
              </div>
            )}
          </div>
        </div>
      </header>

      {/* Main Viewport Region */}
      <main className="flex-1 min-h-0 flex flex-col bg-[#111216]">
        {requiresOpsAuth && !authChecked ? (
          <div className="flex flex-1 items-center justify-center p-6 text-xs text-[#A1A1AA]">
            Checking Ops session…
          </div>
        ) : requiresOpsAuth && !opsUser ? (
          <OpsLoginGate
            onSuccess={(u) => setOpsUser(u)}
            onOpenSimulator={() => navigateTab("chat")}
          />
        ) : (
          <>
            {tab === "ops" && <OpsConsole onOpenCustomerChat={openSimulator} />}
            {tab === "chat" && (
              <div className="flex-1 min-h-0 overflow-y-auto lg:overflow-hidden mx-auto w-full max-w-[1600px] p-3.5">
                <CustomerSimulator
                  activeConvId={activeConvId}
                  activeAwb={activeAwb}
                  isOpsAuthenticated={Boolean(opsUser)}
                  onSelectConv={(id, awb) => {
                    setActiveConvId(id);
                    setActiveAwb(awb);
                    saveSimulatorSession(id, awb);
                  }}
                  onClearConv={() => {
                    setActiveConvId(null);
                    clearSimulatorSession();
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
                <AnalyticsView onBackToOps={() => navigateTab("ops")} />
              </div>
            )}
          </>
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
      className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-xs font-medium transition whitespace-nowrap min-h-[28px] ${
        active
          ? "border-[#3F3F46] bg-[#18181B] text-[#FAFAFA]"
          : "border-transparent text-[#A1A1AA] hover:bg-[#18181B]/70 hover:text-[#FAFAFA]"
      }`}
    >
      <span className={active ? "text-[#14B8A6]" : "text-[#A1A1AA]"}>{icon}</span>
      <span>{label}</span>
    </button>
  );
}
