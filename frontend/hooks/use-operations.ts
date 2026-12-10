"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { api, errorMessage } from "@/lib/api";
import { API_BASE_URL } from "@/lib/config";
import type {
  Analytics,
  Booking,
  BookingDetail,
  Call,
  CallDetail,
  ConnectionState,
  DashboardEvent,
  Handoff,
  ListResponse,
  MapJob,
  Notification,
  Provider,
} from "@/types/operations";

const TOKEN_KEY = "rescueroute.operator-token";

/**
 * Everything the operations dashboard shows, kept fresh by Server-Sent Events.
 *
 * Lists reload when events arrive (at most once a second) and every 30 s as a safety net.
 * The SSE stream resumes from the last event ID after a reconnect, so nothing is missed.
 */
export function useOperations() {
  // A token saved for this browser tab (sessionStorage: gone when the tab closes). This hook runs in the
  // browser only (the dashboard is loaded with ssr: false), so storage can be read on first render.
  const [token, setToken] = useState(() => window.sessionStorage.getItem(TOKEN_KEY) ?? "");
  const [error, setError] = useState("");
  const [connection, setConnection] = useState<ConnectionState>("disconnected");
  const [calls, setCalls] = useState<Call[]>([]);
  const [bookings, setBookings] = useState<Booking[]>([]);
  const [notifications, setNotifications] = useState<Notification[]>([]);
  const [handoffs, setHandoffs] = useState<Handoff[]>([]);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [mapJobs, setMapJobs] = useState<MapJob[]>([]);
  const [analytics, setAnalytics] = useState<Analytics | null>(null);
  const [events, setEvents] = useState<DashboardEvent[]>([]);
  const [callDetail, setCallDetail] = useState<CallDetail | null>(null);
  const [bookingDetail, setBookingDetail] = useState<BookingDetail | null>(null);
  const eventCursor = useRef("");
  const selectedCall = useRef("");
  const selectedBooking = useRef("");

  const refresh = useCallback(async (activeToken: string) => {
    const [callList, bookingList, notificationList, handoffList, providerList, map, stats] = await Promise.all([
      api<ListResponse<Call>>("/api/calls?limit=100", activeToken),
      api<ListResponse<Booking>>("/api/bookings?limit=100", activeToken),
      api<ListResponse<Notification>>("/api/notifications?limit=100", activeToken),
      api<ListResponse<Handoff>>("/api/handoffs?limit=100", activeToken),
      api<ListResponse<Provider>>("/api/providers", activeToken),
      api<{ jobs: MapJob[] }>("/api/map", activeToken),
      api<Analytics>("/api/analytics", activeToken),
    ]);
    setCalls(callList.items);
    setBookings(bookingList.items);
    setNotifications(notificationList.items);
    setHandoffs(handoffList.items);
    setProviders(providerList.items);
    setMapJobs(map.jobs);
    setAnalytics(stats);
  }, []);

  const openCall = useCallback(
    async (callSid: string) => {
      selectedCall.current = callSid;
      try {
        setCallDetail(await api<CallDetail>(`/api/calls/${encodeURIComponent(callSid)}`, token));
      } catch (reason) {
        setError(errorMessage(reason, "Call details could not be loaded."));
      }
    },
    [token],
  );

  const openBooking = useCallback(
    async (reference: string) => {
      selectedBooking.current = reference;
      try {
        setBookingDetail(await api<BookingDetail>(`/api/bookings/${encodeURIComponent(reference)}`, token));
      } catch (reason) {
        setError(errorMessage(reason, "Booking details could not be loaded."));
      }
    },
    [token],
  );

  const changeBookingStatus = useCallback(
    async (reference: string, status: string, note: string) => {
      await api(`/api/bookings/${encodeURIComponent(reference)}/status`, token, {
        method: "POST",
        body: JSON.stringify({ status, note: note.trim() || null }),
      });
      await Promise.all([refresh(token), openBooking(reference)]);
    },
    [openBooking, refresh, token],
  );

  /** Ask the AI to review a finished call again, then show the new review. */
  const reviewCall = useCallback(
    async (callSid: string) => {
      await api(`/api/calls/${encodeURIComponent(callSid)}/review`, token, { method: "POST" });
      await openCall(callSid);
    },
    [openCall, token],
  );

  const connect = useCallback(async (candidate: string) => {
    const value = candidate.trim();
    if (!value) throw new Error("Enter the DASHBOARD_TOKEN from your .env file.");
    await api<ListResponse<Booking>>("/api/bookings?limit=1", value);
    window.sessionStorage.setItem(TOKEN_KEY, value);
    eventCursor.current = "";
    setError("");
    setToken(value);
  }, []);

  const disconnect = useCallback(() => {
    window.sessionStorage.removeItem(TOKEN_KEY);
    setToken("");
    setConnection("disconnected");
    setEvents([]);
    setError("");
  }, []);

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    let pending: number | undefined;

    const load = async () => {
      try {
        await refresh(token);
        if (!controller.signal.aborted) setError("");
      } catch (reason) {
        if (!controller.signal.aborted) setError(errorMessage(reason, "Dashboard data could not be loaded."));
      }
    };
    const scheduleLoad = () => {
      if (pending !== undefined) return;
      pending = window.setTimeout(() => {
        pending = undefined;
        void load();
      }, 1000);
    };
    void load();
    const timer = window.setInterval(() => void load(), 30_000);

    const handle = (event: DashboardEvent) => {
      setEvents((current) => [event, ...current].slice(0, 40));
      if (event.type !== "call.transcript") scheduleLoad();
      if (typeof event.call_sid === "string" && event.call_sid === selectedCall.current) {
        void api<CallDetail>(`/api/calls/${encodeURIComponent(event.call_sid)}`, token)
          .then(setCallDetail)
          .catch(() => undefined);
      }
      if (typeof event.reference === "string" && event.reference === selectedBooking.current) {
        void api<BookingDetail>(`/api/bookings/${encodeURIComponent(event.reference)}`, token)
          .then(setBookingDetail)
          .catch(() => undefined);
      }
    };

    async function listen() {
      while (!controller.signal.aborted) {
        try {
          setConnection("connecting");
          const headers = new Headers({ Authorization: `Bearer ${token}` });
          if (eventCursor.current) headers.set("Last-Event-ID", eventCursor.current);
          const response = await fetch(`${API_BASE_URL}/api/events`, {
            headers,
            cache: "no-store",
            signal: controller.signal,
          });
          if (response.status === 401 || response.status === 503) {
            setConnection("disconnected");
            setError(`Authorization failed (${response.status}). Reconnect with the current token.`);
            return;
          }
          if (!response.ok || !response.body) throw new Error(`Live event stream failed (${response.status}).`);
          setConnection("live");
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
              if (data) handle(JSON.parse(data) as DashboardEvent);
              boundary = buffer.indexOf("\n\n");
            }
          }
          if (!controller.signal.aborted) setConnection("reconnecting");
        } catch (reason) {
          if (controller.signal.aborted) return;
          setConnection("reconnecting");
          setError(errorMessage(reason, "Live event stream disconnected."));
        }
        await new Promise((resolve) => window.setTimeout(resolve, 1500));
      }
    }
    void listen();

    return () => {
      controller.abort();
      window.clearInterval(timer);
      window.clearTimeout(pending);
    };
  }, [refresh, token]);

  return {
    token,
    error,
    setError,
    connection,
    calls,
    bookings,
    notifications,
    handoffs,
    providers,
    mapJobs,
    analytics,
    events,
    callDetail,
    bookingDetail,
    connect,
    disconnect,
    openCall,
    openBooking,
    changeBookingStatus,
    reviewCall,
    refresh: () => refresh(token),
  };
}

export type Operations = ReturnType<typeof useOperations>;
