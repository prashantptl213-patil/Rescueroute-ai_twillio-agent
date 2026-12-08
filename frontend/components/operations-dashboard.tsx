"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useRef, useState } from "react";

import { SystemStatus } from "@/components/system-status";
import type { MapJob, MapProvider } from "@/components/live-map";
import { API_BASE_URL } from "@/lib/config";

// Leaflet touches `window` on import, so the map is never rendered on the server.
const LiveMap = dynamic(() => import("@/components/live-map"), {
  ssr: false,
  loading: () => <p className="px-4 py-8 text-center text-sm text-zinc-500">Loading map…</p>,
});

type ListResponse<T> = { items: T[]; count: number };
type Call = {
  call_sid: string;
  caller: string;
  direction: string | null;
  status: string | null;
  stage: string | null;
  started_at: string | null;
  ended_at: string | null;
  end_reason: string | null;
  active: boolean;
};
type TranscriptEntry = { role: string; text: string; at: string | null };
type CallDetail = Call & { transcript: TranscriptEntry[] };
type Booking = {
  reference: string;
  status: string;
  service: string;
  provider_name: string;
  price: number;
  currency: string;
  eta_minutes: number;
  caller: string;
  created_at: string;
  simulated: boolean;
};
type BookingDetail = Booking & {
  allowed_next: string[];
  history: { from: string | null; to: string; by: string; note: string | null; at: string }[];
};
type Notification = {
  id: string;
  kind: string;
  status: string;
  recipient: string;
  error_code: string | null;
  call_sid: string | null;
  booking_reference: string | null;
  created_at: string;
  updated_at: string;
};
type Handoff = { call_sid: string | null; summary: string | null; created_at: string };
type Provider = MapProvider & { rating: number; service_radius_km: number; services: string[]; simulated: boolean };
type Counts = Record<string, number>;
type Analytics = {
  calls: {
    total: number;
    by_status: Counts;
    by_end_reason: Counts;
    average_duration_seconds: number | null;
    booking_conversion: number | null;
  };
  bookings: {
    total: number;
    by_status: Counts;
    by_service: Counts;
    average_eta_minutes: number | null;
    average_price: number | null;
  };
  notifications: { by_status: Counts };
  handoffs: number;
  voice: {
    calls_measured: number;
    response_latency_median_ms: number | null;
    response_latency_p95_ms: number | null;
    first_audio_ms: number | null;
    interruptions_per_call: number | null;
    interruption_clear_ms: number | null;
    gemini_connect_ms: number | null;
  };
  tools: { tool: string; calls: number; failures: number; average_ms: number }[];
  providers: { total: number; available: number };
};
type DashboardEvent = { type: string; ts: number; [key: string]: unknown };
type Tab = "Overview" | "Calls" | "Map" | "Bookings" | "Providers" | "SMS" | "Handoffs" | "Analytics" | "System";

const TABS: Tab[] = ["Overview", "Calls", "Map", "Bookings", "Providers", "SMS", "Handoffs", "Analytics", "System"];
const DEFAULT_CENTER: [number, number] = [42.17, -72.6];

async function api<T>(path: string, token: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${token}`);
  if (init.body) headers.set("Content-Type", "application/json");
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers,
    cache: "no-store",
  });
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try {
      const body = (await response.json()) as { detail?: string; error?: { message?: string } };
      message = body.detail ?? body.error?.message ?? message;
    } catch {
      // Keep the HTTP status when the server does not return JSON.
    }
    throw new Error(message);
  }
  return (await response.json()) as T;
}

function formatTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString();
}

function StatusBadge({ value }: { value: string | null }) {
  const positive = ["ready", "live", "delivered", "completed", "active", "up"].includes((value ?? "").toLowerCase());
  const negative = ["failed", "undelivered", "cancelled", "down"].includes((value ?? "").toLowerCase());
  const color = positive
    ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300"
    : negative
      ? "bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-300"
      : "bg-amber-100 text-amber-900 dark:bg-amber-900/40 dark:text-amber-200";
  return <span className={`inline-flex rounded-full px-2.5 py-1 text-xs font-medium ${color}`}>{value ?? "unknown"}</span>;
}

function Metric({ label, value }: { label: string; value: number | string }) {
  return (
    <div className="rounded-xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900">
      <p className="text-sm text-zinc-500">{label}</p>
      <p className="mt-1 text-2xl font-semibold">{value}</p>
    </div>
  );
}

function Breakdown({ title, counts }: { title: string; counts: Counts }) {
  const entries = Object.entries(counts).sort((a, b) => b[1] - a[1]);
  const max = Math.max(1, ...entries.map(([, n]) => n));
  return (
    <section className="rounded-xl border border-zinc-200 p-4 dark:border-zinc-800">
      <h3 className="mb-3 text-sm font-semibold">{title}</h3>
      {entries.length ? (
        <ul className="space-y-2">
          {entries.map(([key, n]) => (
            <li key={key} className="text-sm">
              <div className="flex justify-between gap-2">
                <span>{key.replaceAll("_", " ").toLowerCase()}</span>
                <span className="tabular-nums text-zinc-500">{n}</span>
              </div>
              <div className="mt-1 h-1.5 rounded-full bg-zinc-100 dark:bg-zinc-800">
                <div className="h-1.5 rounded-full bg-orange-500" style={{ width: `${(n / max) * 100}%` }} />
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm text-zinc-500">No data yet.</p>
      )}
    </section>
  );
}

function Empty({ children }: { children: string }) {
  return <p className="px-4 py-8 text-center text-sm text-zinc-500">{children}</p>;
}

const FINAL_CALL_STATUSES = ["completed", "busy", "failed", "no-answer", "canceled"];

// A call is archived when its media stream ends; Twilio's final status may arrive later (never, for simulated calls).
function callLabel(call: Call): string | null {
  if (call.active) return "active";
  if (call.ended_at && !FINAL_CALL_STATUSES.includes(call.status ?? "")) return "ended";
  return call.status;
}

function mean(points: { latitude: number; longitude: number }[]): [number, number] {
  const sum = points.reduce((acc, p) => [acc[0] + p.latitude, acc[1] + p.longitude], [0, 0]);
  return [sum[0] / points.length, sum[1] / points.length];
}

export function OperationsDashboard() {
  const [tokenInput, setTokenInput] = useState("");
  const [token, setToken] = useState("");
  const [error, setError] = useState("");
  const [connection, setConnection] = useState("Disconnected");
  const [tab, setTab] = useState<Tab>("Overview");
  const [calls, setCalls] = useState<Call[]>([]);
  const [bookings, setBookings] = useState<Booking[]>([]);
  const [notifications, setNotifications] = useState<Notification[]>([]);
  const [handoffs, setHandoffs] = useState<Handoff[]>([]);
  const [events, setEvents] = useState<DashboardEvent[]>([]);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [mapJobs, setMapJobs] = useState<MapJob[]>([]);
  const [stats, setStats] = useState<Analytics | null>(null);
  const [selectedCall, setSelectedCall] = useState("");
  const [callDetail, setCallDetail] = useState<CallDetail | null>(null);
  const [selectedBooking, setSelectedBooking] = useState("");
  const [bookingDetail, setBookingDetail] = useState<BookingDetail | null>(null);
  const [nextStatus, setNextStatus] = useState("");
  const [statusNote, setStatusNote] = useState("");
  const [savingStatus, setSavingStatus] = useState(false);
  const eventCursor = useRef("");
  // Read by the live stream without restarting it whenever the selection changes.
  const selectedCallRef = useRef("");
  const selectedBookingRef = useRef("");
  useEffect(() => {
    selectedCallRef.current = selectedCall;
    selectedBookingRef.current = selectedBooking;
  }, [selectedCall, selectedBooking]);

  const refresh = useCallback(async (activeToken: string) => {
    const [callList, bookingList, notificationList, handoffList, providerList, map, analytics] = await Promise.all([
      api<ListResponse<Call>>("/api/calls?limit=100", activeToken),
      api<ListResponse<Booking>>("/api/bookings?limit=100", activeToken),
      api<ListResponse<Notification>>("/api/notifications?limit=100", activeToken),
      api<ListResponse<Handoff>>("/api/handoffs?limit=100", activeToken),
      api<ListResponse<Provider>>("/api/providers", activeToken),
      api<{ jobs: MapJob[] }>("/api/map", activeToken),
      api<Analytics>("/api/analytics", activeToken),
    ]);
    setProviders(providerList.items);
    setMapJobs(map.jobs);
    setStats(analytics);
    setCalls(callList.items);
    setBookings(bookingList.items);
    setNotifications(notificationList.items);
    setHandoffs(handoffList.items);
  }, []);

  const loadCall = useCallback(async (callSid: string, activeToken: string) => {
    const detail = await api<CallDetail>(`/api/calls/${encodeURIComponent(callSid)}`, activeToken);
    setCallDetail(detail);
  }, []);

  const loadBooking = useCallback(async (reference: string, activeToken: string) => {
    const detail = await api<BookingDetail>(`/api/bookings/${encodeURIComponent(reference)}`, activeToken);
    setBookingDetail(detail);
    setNextStatus(detail.allowed_next[0] ?? "");
  }, []);

  async function connect() {
    const candidate = tokenInput.trim();
    if (!candidate) {
      setError("Enter the dashboard token from .env.");
      return;
    }
    setError("");
    try {
      await api<ListResponse<Booking>>("/api/bookings?limit=1", candidate);
      eventCursor.current = "";
      setToken(candidate);
      setConnection("Connecting");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not connect to the backend.");
    }
  }

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    let stopped = false;

    const load = async () => {
      try {
        await refresh(token);
        if (!stopped) setError("");
      } catch (reason) {
        if (!stopped) setError(reason instanceof Error ? reason.message : "Dashboard data could not be loaded.");
      }
    };
    void load();
    const timer = window.setInterval(() => void load(), 30_000);
    // Many events arrive in bursts (one per transcript line): reload the lists at most once a second.
    let pending: number | undefined;
    const scheduleLoad = () => {
      if (pending !== undefined) return;
      pending = window.setTimeout(() => {
        pending = undefined;
        void load();
      }, 1000);
    };

    async function listen() {
      while (!controller.signal.aborted) {
        try {
          setConnection("Connecting");
          const headers = new Headers({ Authorization: `Bearer ${token}` });
          if (eventCursor.current) headers.set("Last-Event-ID", eventCursor.current);
          const response = await fetch(`${API_BASE_URL}/api/events`, {
            headers,
            cache: "no-store",
            signal: controller.signal,
          });
          if (!response.ok) {
            if (response.status === 401 || response.status === 503) {
              setConnection("Disconnected");
              setError(`Live dashboard authorization failed (${response.status}). Reconnect with the current token.`);
              return;
            }
            throw new Error(`Live event stream failed (${response.status}).`);
          }
          if (!response.body) throw new Error("The browser could not open the live event stream.");
          setConnection("Live");
          const reader = response.body.getReader();
          const decoder = new TextDecoder();
          let buffer = "";
          while (!controller.signal.aborted) {
            const { done, value } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            let boundary = buffer.indexOf("\n\n");
            while (boundary >= 0) {
              const block = buffer.slice(0, boundary);
              buffer = buffer.slice(boundary + 2);
              let data = "";
              for (const line of block.split("\n")) {
                if (line.startsWith("id:")) eventCursor.current = line.slice(3).trim();
                if (line.startsWith("data:")) data += line.slice(5).trim();
              }
              if (data) {
                const event = JSON.parse(data) as DashboardEvent;
                setEvents((current) => [event, ...current].slice(0, 30));
                if (event.type !== "call.transcript") scheduleLoad();
                const callSid = selectedCallRef.current;
                if (typeof event.call_sid === "string" && event.call_sid === callSid) {
                  void loadCall(callSid, token).catch((reason: unknown) => {
                    if (!controller.signal.aborted) {
                      setError(reason instanceof Error ? reason.message : "Call transcript refresh failed.");
                    }
                  });
                }
                const reference = selectedBookingRef.current;
                if (typeof event.reference === "string" && event.reference === reference) {
                  void loadBooking(reference, token).catch((reason: unknown) => {
                    if (!controller.signal.aborted) {
                      setError(reason instanceof Error ? reason.message : "Booking refresh failed.");
                    }
                  });
                }
              }
              boundary = buffer.indexOf("\n\n");
            }
          }
          if (!controller.signal.aborted) setConnection("Reconnecting");
        } catch (reason) {
          if (controller.signal.aborted) return;
          setConnection("Reconnecting");
          setError(reason instanceof Error ? reason.message : "Live event stream disconnected.");
        }
        await new Promise((resolve) => window.setTimeout(resolve, 1500));
      }
    }

    void listen();
    return () => {
      stopped = true;
      controller.abort();
      window.clearInterval(timer);
      window.clearTimeout(pending);
    };
  }, [loadBooking, loadCall, refresh, token]);

  async function changeBookingStatus() {
    if (!bookingDetail || !nextStatus || savingStatus) return;
    if (nextStatus === "CANCELLED" && !statusNote.trim()) {
      setError("Enter a reason before cancelling a booking.");
      return;
    }
    setSavingStatus(true);
    setError("");
    try {
      await api(`/api/bookings/${encodeURIComponent(bookingDetail.reference)}/status`, token, {
        method: "POST",
        body: JSON.stringify({ status: nextStatus, note: statusNote.trim() || null }),
      });
      await Promise.all([refresh(token), loadBooking(bookingDetail.reference, token)]);
      setStatusNote("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Booking status could not be changed.");
    } finally {
      setSavingStatus(false);
    }
  }

  const activeBookings = bookings.filter((booking) => !["COMPLETED", "CANCELLED", "FAILED"].includes(booking.status));

  return (
    <main className="mx-auto w-full max-w-7xl px-4 py-8 sm:px-6 lg:px-8">
      <header className="flex flex-col gap-5 border-b border-zinc-200 pb-6 dark:border-zinc-800 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="text-sm font-medium text-orange-600">RescueRoute Operations</p>
          <h1 className="mt-1 text-3xl font-semibold tracking-tight">Live dashboard</h1>
          <p className="mt-2 text-sm text-zinc-500">Calls, bookings, notifications and handoffs · simulated dispatch demo</p>
        </div>
        <div className="flex flex-col gap-2 sm:min-w-96 sm:flex-row">
          {token ? (
            <>
              <span className="flex items-center gap-2 text-sm text-zinc-600 dark:text-zinc-300">
                <StatusBadge value={connection} />
              </span>
              <button
                className="rounded-md border border-zinc-300 px-4 py-2 text-sm font-medium hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
                onClick={() => {
                  setToken("");
                  setConnection("Disconnected");
                  setEvents([]);
                  setError("");
                }}
              >
                Disconnect
              </button>
            </>
          ) : (
            <>
              <label className="sr-only" htmlFor="dashboard-token">Dashboard token</label>
              <input
                id="dashboard-token"
                type="password"
                autoComplete="current-password"
                placeholder="Dashboard token"
                value={tokenInput}
                onChange={(event) => setTokenInput(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter") void connect();
                }}
                className="min-w-0 flex-1 rounded-md border border-zinc-300 bg-white px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900"
              />
              <button
                className="rounded-md bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-700 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-white"
                onClick={() => void connect()}
              >
                Connect
              </button>
            </>
          )}
        </div>
      </header>

      {error && (
        <div role="alert" className="mt-5 rounded-lg border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-800 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300">
          {error}
        </div>
      )}

      {!token ? (
        <section className="mt-8 rounded-xl border border-zinc-200 bg-white p-6 dark:border-zinc-800 dark:bg-zinc-900">
          <h2 className="font-semibold">Connect to the backend</h2>
          <p className="mt-2 text-sm text-zinc-500">
            Enter the dashboard token configured in your backend environment. The token stays in this page&apos;s memory
            and is sent only to {API_BASE_URL}.
          </p>
        </section>
      ) : (
        <>
          <section aria-label="Operational summary" className="mt-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Metric label="Active calls" value={calls.filter((call) => call.active).length} />
            <Metric label="Active bookings" value={activeBookings.length} />
            <Metric label="Completed bookings" value={stats?.bookings.by_status.COMPLETED ?? 0} />
            <Metric label="Available providers" value={stats ? `${stats.providers.available} / ${stats.providers.total}` : "—"} />
            <Metric label="Total calls" value={stats?.calls.total ?? "—"} />
            <Metric
              label="Booking conversion"
              value={stats?.calls.booking_conversion == null ? "—" : `${Math.round(stats.calls.booking_conversion * 100)}%`}
            />
            <Metric
              label="Median response latency"
              value={stats?.voice.response_latency_median_ms == null ? "—" : `${Math.round(stats.voice.response_latency_median_ms)} ms`}
            />
            <Metric label="SMS · handoffs" value={`${notifications.length} · ${handoffs.length}`} />
          </section>

          <nav aria-label="Dashboard sections" className="mt-7 flex gap-1 overflow-x-auto border-b border-zinc-200 dark:border-zinc-800">
            {TABS.map((name) => (
              <button
                key={name}
                aria-current={tab === name ? "page" : undefined}
                className={`whitespace-nowrap border-b-2 px-4 py-3 text-sm font-medium ${
                  tab === name
                    ? "border-orange-500 text-orange-700 dark:text-orange-300"
                    : "border-transparent text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-100"
                }`}
                onClick={() => setTab(name)}
              >
                {name}
              </button>
            ))}
          </nav>

          {tab === "Overview" && (
            <div className="mt-6 grid gap-6 lg:grid-cols-2">
              <section className="rounded-xl border border-zinc-200 dark:border-zinc-800">
                <div className="border-b border-zinc-200 px-4 py-3 font-semibold dark:border-zinc-800">Recent calls</div>
                {calls.length ? calls.slice(0, 6).map((call) => (
                  <button
                    key={call.call_sid}
                    onClick={() => { setTab("Calls"); setSelectedCall(call.call_sid); void loadCall(call.call_sid, token).catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "Call details failed.")); }}
                    className="flex w-full items-center justify-between gap-3 border-b border-zinc-100 px-4 py-3 text-left text-sm last:border-0 hover:bg-zinc-50 dark:border-zinc-800 dark:hover:bg-zinc-900"
                  >
                    <span><span className="font-medium">{call.caller}</span><span className="ml-2 text-zinc-500">{call.call_sid}</span></span>
                    <StatusBadge value={callLabel(call)} />
                  </button>
                )) : <Empty>No calls recorded yet.</Empty>}
              </section>
              <section className="rounded-xl border border-zinc-200 dark:border-zinc-800">
                <div className="border-b border-zinc-200 px-4 py-3 font-semibold dark:border-zinc-800">Live activity</div>
                {events.length ? (
                  <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
                    {events.slice(0, 10).map((event, index) => (
                      <li key={`${event.ts}-${index}`} className="px-4 py-3 text-sm">
                        <span className="font-medium">{event.type}</span>
                        <span className="ml-2 text-zinc-500">{typeof event.call_sid === "string" ? event.call_sid : ""}</span>
                        <time className="ml-2 text-xs text-zinc-400">{formatTime(new Date(event.ts * 1000).toISOString())}</time>
                      </li>
                    ))}
                  </ul>
                ) : <Empty>Waiting for live events.</Empty>}
              </section>
            </div>
          )}

          {tab === "Calls" && (
            <div className="mt-6 grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
              <section className="overflow-hidden rounded-xl border border-zinc-200 dark:border-zinc-800">
                <h2 className="border-b border-zinc-200 px-4 py-3 font-semibold dark:border-zinc-800">Calls</h2>
                {calls.length ? calls.map((call) => (
                  <button
                    key={call.call_sid}
                    onClick={() => { setSelectedCall(call.call_sid); void loadCall(call.call_sid, token).catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "Call details failed.")); }}
                    className={`w-full border-b border-zinc-100 px-4 py-3 text-left text-sm last:border-0 hover:bg-zinc-50 dark:border-zinc-800 dark:hover:bg-zinc-900 ${selectedCall === call.call_sid ? "bg-zinc-50 dark:bg-zinc-900" : ""}`}
                  >
                    <span className="flex items-center justify-between gap-2"><strong>{call.caller}</strong><StatusBadge value={callLabel(call)} /></span>
                    <span className="mt-1 block text-xs text-zinc-500">{call.call_sid} · {formatTime(call.started_at)}</span>
                  </button>
                )) : <Empty>No calls recorded yet.</Empty>}
              </section>
              <section className="rounded-xl border border-zinc-200 dark:border-zinc-800">
                <h2 className="border-b border-zinc-200 px-4 py-3 font-semibold dark:border-zinc-800">Transcript</h2>
                {callDetail ? (
                  <>
                    <div className="border-b border-zinc-100 px-4 py-3 text-sm text-zinc-500 dark:border-zinc-800">
                      {callDetail.call_sid} · {callDetail.stage ?? "stage unavailable"} · {callDetail.end_reason ?? (callDetail.active ? "in progress" : "ended")}
                    </div>
                    <ol className="max-h-[32rem] space-y-3 overflow-y-auto p-4">
                      {callDetail.transcript.map((entry, index) => (
                        <li key={`${entry.at}-${index}`} className="rounded-lg bg-zinc-50 p-3 dark:bg-zinc-900">
                          <div className="flex justify-between gap-3 text-xs font-medium uppercase text-zinc-500">
                            <span>{entry.role}</span><time>{formatTime(entry.at)}</time>
                          </div>
                          <p className="mt-1 whitespace-pre-wrap text-sm">{entry.text}</p>
                        </li>
                      ))}
                      {!callDetail.transcript.length && <li className="text-sm text-zinc-500">No transcript available.</li>}
                    </ol>
                  </>
                ) : <Empty>Select a call to inspect its transcript.</Empty>}
              </section>
            </div>
          )}

          {tab === "Bookings" && (
            <div className="mt-6 grid gap-6 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
              <section className="overflow-x-auto rounded-xl border border-zinc-200 dark:border-zinc-800">
                <h2 className="border-b border-zinc-200 px-4 py-3 font-semibold dark:border-zinc-800">Bookings</h2>
                <table className="w-full min-w-[650px] text-left text-sm">
                  <thead className="text-xs uppercase text-zinc-500"><tr>{["Reference", "Service", "Provider", "Price", "Status"].map((item) => <th key={item} className="px-4 py-3">{item}</th>)}</tr></thead>
                  <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
                    {bookings.map((booking) => (
                      <tr key={booking.reference} className={`cursor-pointer hover:bg-zinc-50 dark:hover:bg-zinc-900 ${selectedBooking === booking.reference ? "bg-zinc-50 dark:bg-zinc-900" : ""}`} onClick={() => { setSelectedBooking(booking.reference); void loadBooking(booking.reference, token).catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "Booking details failed.")); }}>
                        <td className="px-4 py-3 font-medium">{booking.reference}</td><td className="px-4 py-3">{booking.service.replaceAll("_", " ")}</td><td className="px-4 py-3">{booking.provider_name}</td><td className="px-4 py-3">{booking.price} {booking.currency}</td><td className="px-4 py-3"><StatusBadge value={booking.status} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {!bookings.length && <Empty>No bookings recorded yet.</Empty>}
              </section>
              <section className="rounded-xl border border-zinc-200 dark:border-zinc-800">
                <h2 className="border-b border-zinc-200 px-4 py-3 font-semibold dark:border-zinc-800">Operator actions</h2>
                {bookingDetail ? (
                  <div className="space-y-4 p-4">
                    <div><p className="text-lg font-semibold">{bookingDetail.reference}</p><p className="text-sm text-zinc-500">{bookingDetail.service.replaceAll("_", " ")} · {bookingDetail.provider_name}</p></div>
                    <StatusBadge value={bookingDetail.status} />
                    <label className="block text-sm font-medium" htmlFor="next-status">Move to status</label>
                    <select id="next-status" value={nextStatus} onChange={(event) => setNextStatus(event.target.value)} className="w-full rounded-md border border-zinc-300 bg-white px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900">
                      {bookingDetail.allowed_next.map((status) => <option key={status} value={status}>{status}</option>)}
                      {!bookingDetail.allowed_next.length && <option value="">No available transitions</option>}
                    </select>
                    <label className="block text-sm font-medium" htmlFor="status-note">Note{nextStatus === "CANCELLED" ? " (required for cancellation)" : " (optional)"}</label>
                    <textarea id="status-note" maxLength={200} value={statusNote} onChange={(event) => setStatusNote(event.target.value)} className="min-h-20 w-full rounded-md border border-zinc-300 bg-white px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900" />
                    <button disabled={!nextStatus || savingStatus} onClick={() => void changeBookingStatus()} className="rounded-md bg-zinc-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900">
                      {savingStatus ? "Saving…" : "Update booking"}
                    </button>
                    <div className="border-t border-zinc-200 pt-3 dark:border-zinc-800">
                      <h3 className="mb-2 text-sm font-semibold">Status history</h3>
                      <ol className="space-y-2 text-xs text-zinc-500">{bookingDetail.history.map((entry, index) => <li key={`${entry.at}-${index}`}>{formatTime(entry.at)} · {entry.from ?? "—"} → {entry.to} · {entry.by}{entry.note ? ` · ${entry.note}` : ""}</li>)}</ol>
                    </div>
                  </div>
                ) : <Empty>Select a booking to view history and available actions.</Empty>}
              </section>
            </div>
          )}

          {tab === "SMS" && (
            <section className="mt-6 overflow-x-auto rounded-xl border border-zinc-200 dark:border-zinc-800">
              <h2 className="border-b border-zinc-200 px-4 py-3 font-semibold dark:border-zinc-800">SMS notifications</h2>
              <table className="w-full min-w-[700px] text-left text-sm">
                <thead className="text-xs uppercase text-zinc-500"><tr>{["Created", "Type", "Recipient", "Booking", "Status", "Error"].map((item) => <th key={item} className="px-4 py-3">{item}</th>)}</tr></thead>
                <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
                  {notifications.map((item) => <tr key={item.id}><td className="px-4 py-3">{formatTime(item.created_at)}</td><td className="px-4 py-3">{item.kind.replaceAll("_", " ")}</td><td className="px-4 py-3">{item.recipient}</td><td className="px-4 py-3">{item.booking_reference ?? "—"}</td><td className="px-4 py-3"><StatusBadge value={item.status} /></td><td className="px-4 py-3">{item.error_code ?? "—"}</td></tr>)}
                </tbody>
              </table>
              {!notifications.length && <Empty>No SMS notifications recorded.</Empty>}
            </section>
          )}

          {tab === "Handoffs" && (
            <section className="mt-6 rounded-xl border border-zinc-200 dark:border-zinc-800">
              <h2 className="border-b border-zinc-200 px-4 py-3 font-semibold dark:border-zinc-800">Human handoffs</h2>
              {handoffs.length ? handoffs.map((item, index) => (
                <article key={`${item.call_sid}-${item.created_at}-${index}`} className="border-b border-zinc-100 p-4 last:border-0 dark:border-zinc-800">
                  <div className="flex flex-wrap justify-between gap-2 text-sm"><strong>{item.call_sid ?? "Unknown call"}</strong><time className="text-zinc-500">{formatTime(item.created_at)}</time></div>
                  <p className="mt-2 whitespace-pre-wrap text-sm text-zinc-600 dark:text-zinc-300">{item.summary ?? "No handoff summary recorded."}</p>
                </article>
              )) : <Empty>No handoffs recorded.</Empty>}
            </section>
          )}

          {tab === "Map" && (
            <section className="mt-6 rounded-xl border border-zinc-200 dark:border-zinc-800">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-200 px-4 py-3 dark:border-zinc-800">
                <h2 className="font-semibold">Active jobs</h2>
                <p className="flex flex-wrap gap-4 text-xs text-zinc-500">
                  <span><span className="mr-1 inline-block h-2.5 w-2.5 rounded-full bg-red-600" />Breakdown (≈100 m)</span>
                  <span><span className="mr-1 inline-block h-2.5 w-2.5 rounded-full bg-orange-600" />Assigned provider</span>
                  <span><span className="mr-1 inline-block h-2.5 w-2.5 rounded-full bg-zinc-500" />Other providers</span>
                </p>
              </div>
              <div className="p-2">
                <LiveMap
                  providers={providers}
                  jobs={mapJobs}
                  center={providers.length ? mean(providers) : DEFAULT_CENTER}
                />
              </div>
              <p className="px-4 pb-3 text-xs text-zinc-500">
                {mapJobs.length} active job{mapJobs.length === 1 ? "" : "s"}. Lines are straight connectors, not driving routes.
              </p>
            </section>
          )}

          {tab === "Providers" && (
            <section className="mt-6 overflow-x-auto rounded-xl border border-zinc-200 dark:border-zinc-800">
              <h2 className="border-b border-zinc-200 px-4 py-3 font-semibold dark:border-zinc-800">
                Providers <span className="text-sm font-normal text-zinc-500">({providers.length}, all simulated)</span>
              </h2>
              <table className="w-full min-w-[760px] text-left text-sm">
                <thead className="text-xs uppercase text-zinc-500"><tr>{["Code", "Name", "Rating", "Jobs", "Radius", "Services", "Status"].map((item) => <th key={item} className="px-4 py-3">{item}</th>)}</tr></thead>
                <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
                  {providers.map((p) => (
                    <tr key={p.code}>
                      <td className="px-4 py-2 font-mono text-xs">{p.code}</td>
                      <td className="px-4 py-2">{p.name}</td>
                      <td className="px-4 py-2 tabular-nums">{p.rating.toFixed(1)}</td>
                      <td className="px-4 py-2 tabular-nums">{p.active_jobs}/{p.max_jobs}</td>
                      <td className="px-4 py-2 tabular-nums">{p.service_radius_km} km</td>
                      <td className="px-4 py-2 text-xs text-zinc-500">{p.services.map((s) => s.replaceAll("_", " ")).join(", ")}</td>
                      <td className="px-4 py-2"><StatusBadge value={!p.available ? "unavailable" : p.active_jobs >= p.max_jobs ? "full" : "ready"} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {!providers.length && <Empty>No providers loaded.</Empty>}
            </section>
          )}

          {tab === "Analytics" && (
            stats ? (
              <div className="mt-6 space-y-6">
                <section className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                  <Metric label="Calls recorded" value={stats.calls.total} />
                  <Metric label="Bookings" value={stats.bookings.total} />
                  <Metric label="Human handoffs" value={stats.handoffs} />
                  <Metric label="Interruptions per call" value={stats.voice.interruptions_per_call ?? "—"} />
                  <Metric label="Response latency (median)" value={stats.voice.response_latency_median_ms == null ? "—" : `${Math.round(stats.voice.response_latency_median_ms)} ms`} />
                  <Metric label="Response latency (p95)" value={stats.voice.response_latency_p95_ms == null ? "—" : `${Math.round(stats.voice.response_latency_p95_ms)} ms`} />
                  <Metric label="First agent audio" value={stats.voice.first_audio_ms == null ? "—" : `${Math.round(stats.voice.first_audio_ms)} ms`} />
                  <Metric label="Completion rate" value={stats.bookings.total ? `${Math.round(((stats.bookings.by_status.COMPLETED ?? 0) / stats.bookings.total) * 100)}%` : "—"} />
                </section>
                <p className="text-xs text-zinc-500">
                  Voice figures are averages over the last {stats.voice.calls_measured} measured calls.
                  Gemini connect {stats.voice.gemini_connect_ms == null ? "—" : `${Math.round(stats.voice.gemini_connect_ms)} ms`} ·
                  interruption to playback stop {stats.voice.interruption_clear_ms == null ? "—" : `${stats.voice.interruption_clear_ms} ms`} (sent to Twilio).
                </p>
                <p className="text-sm text-zinc-500">
                  Average call {stats.calls.average_duration_seconds === null ? "—" : `${Math.round(stats.calls.average_duration_seconds)} s`} ·
                  average quoted ETA {stats.bookings.average_eta_minutes ?? "—"} min · average price {stats.bookings.average_price ?? "—"} (simulated)
                </p>
                <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
                  <Breakdown title="Bookings by status" counts={stats.bookings.by_status} />
                  <Breakdown title="Bookings by service" counts={stats.bookings.by_service} />
                  <Breakdown title="Calls by end reason" counts={stats.calls.by_end_reason} />
                  <Breakdown title="Calls by status" counts={stats.calls.by_status} />
                  <Breakdown title="SMS by status" counts={stats.notifications.by_status} />
                </div>
                <section className="overflow-x-auto rounded-xl border border-zinc-200 dark:border-zinc-800">
                  <h3 className="border-b border-zinc-200 px-4 py-3 text-sm font-semibold dark:border-zinc-800">Tool executions</h3>
                  <table className="w-full min-w-[520px] text-left text-sm">
                    <thead className="text-xs uppercase text-zinc-500"><tr>{["Tool", "Calls", "Failures", "Average"].map((item) => <th key={item} className="px-4 py-2">{item}</th>)}</tr></thead>
                    <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
                      {stats.tools.map((t) => (
                        <tr key={t.tool}>
                          <td className="px-4 py-2 font-mono text-xs">{t.tool}</td>
                          <td className="px-4 py-2 tabular-nums">{t.calls}</td>
                          <td className="px-4 py-2 tabular-nums">{t.failures} ({t.calls ? Math.round((t.failures / t.calls) * 100) : 0}%)</td>
                          <td className="px-4 py-2 tabular-nums">{Math.round(t.average_ms)} ms</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  {!stats.tools.length && <Empty>No tool executions recorded.</Empty>}
                </section>
              </div>
            ) : <Empty>Loading analytics…</Empty>
          )}

          {tab === "System" && <div className="mt-6"><SystemStatus /></div>}

          {tab === "Overview" && <div className="mt-6"><SystemStatus /></div>}
        </>
      )}
      <footer className="mt-10 border-t border-zinc-200 pt-4 text-xs text-zinc-500 dark:border-zinc-800">
        Demo only: providers, pricing and dispatch are simulated. Dashboard access is protected by the operator token.
      </footer>
    </main>
  );
}
