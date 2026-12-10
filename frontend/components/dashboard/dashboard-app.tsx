"use client";

import {
  CalendarCheck,
  ChartColumn,
  CircleAlert,
  KeyRound,
  LayoutDashboard,
  LoaderCircle,
  LogOut,
  Map as MapIcon,
  MessageSquare,
  PhoneCall,
  Server,
  Sparkles,
  Truck,
  X,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { BrandMark } from "@/components/landing/brand";
import { AnalyticsPanel } from "@/components/dashboard/panels/analytics";
import { BookingsPanel } from "@/components/dashboard/panels/bookings";
import { CallsPanel } from "@/components/dashboard/panels/calls";
import { CopilotPanel } from "@/components/dashboard/panels/copilot";
import { MapPanel, ProvidersPanel } from "@/components/dashboard/panels/fleet";
import { MessagesPanel } from "@/components/dashboard/panels/messages";
import { OverviewPanel } from "@/components/dashboard/panels/overview";
import { SystemPanel } from "@/components/dashboard/panels/system";
import { Badge, buttonStyles, inputStyles } from "@/components/ui/primitives";
import { useOperations } from "@/hooks/use-operations";
import { errorMessage } from "@/lib/api";
import { API_BASE_URL } from "@/lib/config";
import { cn } from "@/lib/utils";
import type { ConnectionState } from "@/types/operations";

type Section = "overview" | "copilot" | "calls" | "bookings" | "map" | "providers" | "messages" | "analytics" | "system";

const SECTIONS: { key: Section; label: string; icon: LucideIcon }[] = [
  { key: "overview", label: "Overview", icon: LayoutDashboard },
  { key: "copilot", label: "AI Copilot", icon: Sparkles },
  { key: "calls", label: "Calls", icon: PhoneCall },
  { key: "bookings", label: "Bookings", icon: CalendarCheck },
  { key: "map", label: "Live map", icon: MapIcon },
  { key: "providers", label: "Providers", icon: Truck },
  { key: "messages", label: "SMS & handoffs", icon: MessageSquare },
  { key: "analytics", label: "Analytics", icon: ChartColumn },
  { key: "system", label: "System", icon: Server },
];

const CONNECTION: Record<ConnectionState, { label: string; tone: "positive" | "warning" | "neutral" }> = {
  live: { label: "Live", tone: "positive" },
  connecting: { label: "Connecting", tone: "warning" },
  reconnecting: { label: "Reconnecting", tone: "warning" },
  disconnected: { label: "Offline", tone: "neutral" },
};

function useHashSection(): [Section, (s: Section) => void] {
  const [section, setSection] = useState<Section>("overview");
  useEffect(() => {
    const read = () => {
      const value = window.location.hash.replace("#", "") as Section;
      if (SECTIONS.some((s) => s.key === value)) setSection(value);
    };
    read();
    window.addEventListener("hashchange", read);
    return () => window.removeEventListener("hashchange", read);
  }, []);
  const go = (next: Section) => {
    window.history.replaceState(null, "", `#${next}`);
    setSection(next);
  };
  return [section, go];
}

function SignIn({ onConnect }: { onConnect: (token: string) => Promise<void> }) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit() {
    setBusy(true);
    setError("");
    try {
      await onConnect(value);
    } catch (reason) {
      setError(errorMessage(reason, "Could not connect to the backend."));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="relative grid min-h-screen place-items-center overflow-hidden px-5">
      <div className="bg-grid pointer-events-none absolute inset-0 [mask-image:radial-gradient(ellipse_at_center,black_20%,transparent_70%)]" />
      <div className="pointer-events-none absolute h-96 w-96 rounded-full bg-brand-500/20 blur-[100px]" />
      <div className="glass relative w-full max-w-md animate-fade-up rounded-3xl p-8">
        <BrandMark />
        <h1 className="mt-8 text-2xl font-semibold tracking-tight text-ink-50">Operations dashboard</h1>
        <p className="mt-2 text-sm leading-relaxed text-ink-300">
          Enter the <code className="font-mono text-brand-600">DASHBOARD_TOKEN</code> from your <code className="font-mono">.env</code>.
          It is kept for this browser tab only and sent only to {API_BASE_URL}.
        </p>
        <form
          className="mt-6 space-y-3"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <label htmlFor="token" className="sr-only">
            Dashboard token
          </label>
          <div className="relative">
            <KeyRound className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-400" />
            <input
              id="token"
              type="password"
              autoComplete="current-password"
              placeholder="Dashboard token"
              value={value}
              onChange={(e) => setValue(e.target.value)}
              className={cn(inputStyles, "pl-10")}
            />
          </div>
          {error && (
            <p role="alert" className="flex items-center gap-2 text-sm text-alert-600">
              <CircleAlert className="h-4 w-4" /> {error}
            </p>
          )}
          <button type="submit" disabled={busy} className={cn(buttonStyles.primary, "w-full")}>
            {busy && <LoaderCircle className="h-4 w-4 animate-spin" />} Connect
          </button>
        </form>
        <Link href="/" className="mt-6 block text-center text-sm text-ink-400 hover:text-ink-50">
          ← Back to the website
        </Link>
      </div>
    </div>
  );
}

export function DashboardApp() {
  const ops = useOperations();
  const [section, go] = useHashSection();
  const [selectedCall, setSelectedCall] = useState("");
  const [selectedBooking, setSelectedBooking] = useState("");

  if (!ops.token) return <SignIn onConnect={ops.connect} />;

  const openCall = (sid: string) => {
    setSelectedCall(sid);
    void ops.openCall(sid);
    go("calls");
  };
  const openBooking = (reference: string) => {
    setSelectedBooking(reference);
    void ops.openBooking(reference);
  };
  const current = SECTIONS.find((s) => s.key === section) ?? SECTIONS[0];
  const connection = CONNECTION[ops.connection];
  const activeCalls = ops.calls.filter((c) => c.active).length;

  return (
    <div className="flex min-h-screen">
      <aside className="sticky top-0 hidden h-screen w-64 shrink-0 flex-col border-r border-shade/14 bg-ink-900/60 px-4 py-5 backdrop-blur-xl lg:flex">
        <div className="px-2">
          <BrandMark />
        </div>
        <nav className="mt-8 space-y-1" aria-label="Dashboard">
          {SECTIONS.map(({ key, label, icon: Icon }) => (
            <button
              key={key}
              type="button"
              onClick={() => go(key)}
              aria-current={section === key ? "page" : undefined}
              className={cn(
                "flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium transition",
                section === key
                  ? "bg-brand-500/10 text-ink-50 ring-1 ring-brand-500/25"
                  : "text-ink-300 hover:bg-shade/5 hover:text-ink-50",
              )}
            >
              <Icon className={cn("h-4 w-4", section === key ? "text-brand-600" : "text-ink-400")} aria-hidden />
              {label}
              {key === "calls" && activeCalls > 0 && (
                <span className="ml-auto rounded-full bg-signal-500/15 px-2 py-0.5 text-[11px] text-signal-600">{activeCalls}</span>
              )}
            </button>
          ))}
        </nav>
        <div className="mt-auto space-y-3 px-2">
          <Link href="/#try" className={cn(buttonStyles.secondary, "w-full")}>
            <PhoneCall className="h-4 w-4" /> Start a test call
          </Link>
          <p className="text-[11px] leading-relaxed text-ink-400">Providers, pricing and dispatch are simulated.</p>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 border-b border-shade/14 bg-ink-950/75 backdrop-blur-xl">
          <div className="flex h-16 items-center justify-between gap-4 px-5 sm:px-8">
            <div className="flex items-center gap-3">
              <div className="lg:hidden">
                <BrandMark compact />
              </div>
              <h1 className="text-lg font-semibold tracking-tight text-ink-50">{current.label}</h1>
            </div>
            <div className="flex items-center gap-3">
              <Badge tone={connection.tone} dot>
                {connection.label}
              </Badge>
              <button type="button" onClick={ops.disconnect} className={buttonStyles.ghost} aria-label="Sign out">
                <LogOut className="h-4 w-4" />
              </button>
            </div>
          </div>
          <nav className="scroll-thin flex gap-1 overflow-x-auto px-4 pb-2 lg:hidden" aria-label="Dashboard sections">
            {SECTIONS.map(({ key, label }) => (
              <button
                key={key}
                type="button"
                onClick={() => go(key)}
                className={cn(
                  "whitespace-nowrap rounded-lg px-3 py-1.5 text-xs font-medium",
                  section === key ? "bg-brand-500/15 text-ink-50" : "text-ink-400",
                )}
              >
                {label}
              </button>
            ))}
          </nav>
        </header>

        <main className="flex-1 px-5 py-6 sm:px-8">
          {ops.error && (
            <div role="alert" className="mb-5 flex items-start justify-between gap-3 rounded-xl border border-alert-400/25 bg-alert-400/10 px-4 py-3 text-sm text-alert-600">
              <span className="flex items-start gap-2">
                <CircleAlert className="mt-0.5 h-4 w-4 shrink-0" /> {ops.error}
              </span>
              <button type="button" onClick={() => ops.setError("")} aria-label="Dismiss">
                <X className="h-4 w-4" />
              </button>
            </div>
          )}
          <div key={section} className="animate-fade-up">
            {section === "overview" && <OverviewPanel ops={ops} onOpenCall={openCall} />}
            {section === "copilot" && <CopilotPanel ops={ops} />}
            {section === "calls" && <CallsPanel ops={ops} selected={selectedCall} onSelect={openCall} />}
            {section === "bookings" && <BookingsPanel ops={ops} selected={selectedBooking} onSelect={openBooking} />}
            {section === "map" && <MapPanel ops={ops} />}
            {section === "providers" && <ProvidersPanel ops={ops} />}
            {section === "messages" && <MessagesPanel ops={ops} />}
            {section === "analytics" && <AnalyticsPanel ops={ops} />}
            {section === "system" && <SystemPanel />}
          </div>
        </main>
      </div>
    </div>
  );
}
