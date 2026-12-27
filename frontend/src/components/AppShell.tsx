"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { BarChart3, Headset, LogOut, Sliders, Truck, UserRound } from "lucide-react";
import AnalyticsView from "@/components/AnalyticsView";
import BrandConfigsTab from "@/components/BrandConfigsTab";
import CustomerSimulator from "@/components/CustomerSimulator";
import OpsConsole from "@/components/OpsConsole";
import OpsLoginGate from "@/components/OpsLoginGate";
import {
  api,
  ApiError,
  clearOpsSession,
  clearSimulatorSession,
  getOpsUser,
  getSimulatorSession,
  OPS_AUTH_EXPIRED_EVENT,
  OpsUser,
  saveSimulatorSession,
} from "@/lib/api";

export type AppTab = "ops" | "chat" | "brands" | "analytics";

const TAB_PATHS: Record<AppTab, string> = {
  ops: "/",
  chat: "/simulator",
  brands: "/brands",
  analytics: "/analytics",
};

function parseTabParam(raw: string | null): AppTab | null {
  if (raw === "chat" || raw === "brands" || raw === "analytics" || raw === "ops") return raw;
  return null;
}

function parseTabFromLocation(fallback: AppTab): AppTab {
  if (typeof window === "undefined") return fallback;
  const p = window.location.pathname;
  if (p.startsWith("/analytics")) return "analytics";
  if (p.startsWith("/brands")) return "brands";
  if (p.startsWith("/simulator")) return "chat";
  return parseTabParam(new URLSearchParams(window.location.search).get("tab")) ?? fallback;
}

function parseAwbFromUrl(): string | null {
  if (typeof window === "undefined") return null;
  return new URLSearchParams(window.location.search).get("awb");
}

export default function AppShell({ initialTab = "ops" }: { initialTab?: AppTab }) {
  return (
    <Suspense fallback={<div className="min-h-screen bg-[#09090B]" />}>
      <AppShellInner initialTab={initialTab} />
    </Suspense>
  );
}

function AppShellInner({ initialTab }: { initialTab: AppTab }) {
  const searchParams = useSearchParams();
  const [tab, setTabState] = useState<AppTab>(
    () => parseTabParam(searchParams.get("tab")) ?? initialTab
  );
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [activeAwb, setActiveAwb] = useState<string | null>(() => searchParams.get("awb"));
  const [opsUser, setOpsUser] = useState<OpsUser | null>(null);
  const [authChecked, setAuthChecked] = useState(false);

  const navigateTab = useCallback((nextTab: AppTab, awb?: string | null) => {
    setTabState(nextTab);
    if (typeof window !== "undefined") {
      const targetPath = TAB_PATHS[nextTab];
      const params = new URLSearchParams();
      if (awb) params.set("awb", awb);
      const qs = params.toString();
      window.history.pushState({ tab: nextTab }, "", qs ? `${targetPath}?${qs}` : targetPath);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    const onPopState = () => {
      setTabState(parseTabFromLocation(initialTab));
      setActiveAwb(parseAwbFromUrl());
    };
    const onAuthExpired = () => {
      setOpsUser(null);
      setActiveConvId(null);
      setActiveAwb(null);
    };
    window.addEventListener("popstate", onPopState);
    window.addEventListener(OPS_AUTH_EXPIRED_EVENT, onAuthExpired);

    Promise.resolve().then(() => {
      if (cancelled) return;
      setTabState(parseTabFromLocation(initialTab));
      const urlAwb = parseAwbFromUrl();
      if (urlAwb) setActiveAwb(urlAwb);

      const savedSim = getSimulatorSession();
      if (savedSim?.convId) {
        setActiveConvId(savedSim.convId);
        if (!urlAwb && savedSim.awb) setActiveAwb(savedSim.awb);
      }

      const cached = getOpsUser();
      if (cached) setOpsUser(cached);

      // HttpOnly session cookie is verified directly with the backend (AUD-01)
      api
        .getMe()
        .then((u) => {
          if (!cancelled) setOpsUser(u);
        })
        .catch((err) => {
          if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
            clearOpsSession();
            if (!cancelled) setOpsUser(null);
          }
        })
        .finally(() => {
          if (!cancelled) setAuthChecked(true);
        });
    });

    return () => {
      cancelled = true;
      window.removeEventListener("popstate", onPopState);
      window.removeEventListener(OPS_AUTH_EXPIRED_EVENT, onAuthExpired);
    };
  }, [initialTab]);

  const openSimulator = (convId: string, awb: string) => {
    setActiveConvId(convId);
    setActiveAwb(awb);
    saveSimulatorSession(convId, awb);
    navigateTab("chat", awb);
  };

  const handleLogout = async () => {
    await api.logout();
    setOpsUser(null);
    setActiveConvId(null);
    setActiveAwb(null);
  };

  const requiresOpsAuth = tab === "ops" || tab === "brands" || tab === "analytics";

  return (
    <div className="min-h-screen lg:h-screen lg:overflow-hidden flex flex-col bg-[#09090B] text-[#F4F4F5] max-w-full overflow-x-hidden">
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
                href="/"
                active={tab === "ops"}
                onClick={() => navigateTab("ops")}
                icon={<Headset className="h-3.5 w-3.5" />}
                label="Ops Desk"
              />
              <NavTab
                href="/simulator"
                active={tab === "chat"}
                onClick={() => navigateTab("chat", activeAwb)}
                icon={<UserRound className="h-3.5 w-3.5" />}
                label="Simulator"
              />
              <NavTab
                href="/brands"
                active={tab === "brands"}
                onClick={() => navigateTab("brands")}
                icon={<Sliders className="h-3.5 w-3.5" />}
                label="Policies"
              />
              <NavTab
                href="/analytics"
                active={tab === "analytics"}
                onClick={() => navigateTab("analytics")}
                icon={<BarChart3 className="h-3.5 w-3.5" />}
                label="Analytics"
              />
            </nav>

            <div className="flex min-w-[96px] items-center justify-end gap-2 pl-1">
              {opsUser && (
                <>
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
                </>
              )}
            </div>
          </div>
        </div>
      </header>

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
            {tab === "ops" && (
              <OpsConsole
                opsRole={opsUser?.role}
                evalHooksEnabled={Boolean(opsUser?.eval_hooks_enabled)}
                onOpenCustomerChat={openSimulator}
              />
            )}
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
                    if (typeof window !== "undefined") {
                      const params = new URLSearchParams(window.location.search);
                      params.set("awb", awb);
                      window.history.replaceState(
                        { tab: "chat", awb },
                        "",
                        `${window.location.pathname}?${params.toString()}`
                      );
                    }
                  }}
                  onClearConv={() => {
                    setActiveConvId(null);
                    setActiveAwb(null);
                    clearSimulatorSession();
                  }}
                />
              </div>
            )}
            {tab === "brands" && (
              <div className="flex-1 min-h-0 overflow-y-auto mx-auto w-full max-w-[1400px] p-4">
                <BrandConfigsTab opsRole={opsUser?.role} />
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
  href,
  active,
  onClick,
  icon,
  label,
}: {
  href: string;
  active: boolean;
  onClick: () => void;
  icon: React.ReactNode;
  label: string;
}) {
  return (
    <Link
      href={href}
      aria-current={active ? "page" : undefined}
      onClick={(e) => {
        if (!e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey) {
          e.preventDefault();
          onClick();
        }
      }}
      className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-xs font-medium transition whitespace-nowrap min-h-[28px] ${
        active
          ? "border-[#3F3F46] bg-[#18181B] text-[#FAFAFA]"
          : "border-transparent text-[#A1A1AA] hover:bg-[#18181B]/70 hover:text-[#FAFAFA]"
      }`}
    >
      <span className={active ? "text-[#14B8A6]" : "text-[#A1A1AA]"}>{icon}</span>
      <span>{label}</span>
    </Link>
  );
}
