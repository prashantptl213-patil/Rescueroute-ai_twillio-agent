"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { type CallPhase, type ToolProgress, type TranscriptLine, WebCallClient } from "@/lib/web-call/client";

export type WorkflowStep = { key: string; label: string; tools: string[] };

/** The booking workflow as the caller experiences it; each step lights up when its tool succeeds. */
export const WORKFLOW: WorkflowStep[] = [
  { key: "safety", label: "Safety check", tools: ["check_safety"] },
  { key: "problem", label: "Problem", tools: ["classify_service_request"] },
  { key: "vehicle", label: "Vehicle", tools: ["collect_vehicle_details"] },
  { key: "location", label: "Location", tools: ["resolve_location", "confirm_location", "check_shared_location"] },
  { key: "providers", label: "Providers", tools: ["find_available_providers"] },
  { key: "quote", label: "Quote", tools: ["generate_quote"] },
  { key: "booked", label: "Booked", tools: ["create_booking"] },
];

export const TOOL_LABELS: Record<string, string> = {
  check_safety: "Checking your safety",
  classify_service_request: "Understanding the problem",
  collect_vehicle_details: "Recording vehicle details",
  resolve_location: "Finding your location on the map",
  confirm_location: "Confirming the location",
  check_shared_location: "Reading your shared location",
  find_available_providers: "Searching nearby providers",
  generate_quote: "Calculating price and arrival time",
  confirm_booking: "Recording your confirmation",
  create_booking: "Creating the booking",
  lookup_booking: "Looking up your booking",
  cancel_booking: "Cancelling the booking",
  get_booking_status: "Checking the booking status",
  get_service_alternatives: "Looking for alternatives",
  calculate_route: "Calculating the driving route",
  calculate_eta: "Estimating arrival time",
  send_location_link: "Sending a location link",
  send_sms_confirmation: "Sending a confirmation text",
  request_human_handoff: "Requesting a human agent",
};

export function useWebCall() {
  const client = useRef<WebCallClient | null>(null);
  const [phase, setPhase] = useState<CallPhase>("idle");
  const [detail, setDetail] = useState<string | undefined>();
  const [transcript, setTranscript] = useState<TranscriptLine[]>([]);
  const [activity, setActivity] = useState<ToolProgress[]>([]);
  const [completed, setCompleted] = useState<Set<string>>(new Set());
  const [levels, setLevels] = useState({ caller: 0, agent: 0 });
  const [muted, setMutedState] = useState(false);
  const [startedAt, setStartedAt] = useState<number | null>(null);
  const [now, setNow] = useState(0); // set by the call clock; never read during prerender
  const [maxSeconds, setMaxSeconds] = useState(300);

  useEffect(() => {
    if (phase !== "live") return;
    const timer = window.setInterval(() => setNow(Date.now()), 500);
    return () => window.clearInterval(timer);
  }, [phase]);

  useEffect(() => () => client.current?.hangUp(), []);

  const start = useCallback(async (accessCode?: string) => {
    setTranscript([]);
    setActivity([]);
    setCompleted(new Set());
    setDetail(undefined);
    setMutedState(false);
    const call = new WebCallClient({
      onPhase: (next, message) => {
        setPhase(next);
        setDetail(message);
        if (next === "live") {
          const started = Date.now();
          setStartedAt(started);
          setNow(started);
          setMaxSeconds(call.maxSeconds);
        }
      },
      onTranscript: (line) => setTranscript((lines) => [...lines, line]),
      onProgress: (progress) => {
        setActivity((items) => [progress, ...items].slice(0, 8));
        if (progress.status === "ok") setCompleted((done) => new Set(done).add(progress.tool));
      },
      onLevels: setLevels,
    });
    client.current = call;
    await call.start(accessCode);
  }, []);

  const hangUp = useCallback(() => client.current?.hangUp(), []);

  const setMuted = useCallback((value: boolean) => {
    client.current?.setMuted(value);
    setMutedState(value);
  }, []);

  const elapsedSeconds = startedAt && phase === "live" ? Math.max(0, Math.floor((now - startedAt) / 1000)) : 0;
  const steps = WORKFLOW.map((step) => ({ ...step, done: step.tools.some((tool) => completed.has(tool)) }));
  const running = activity.find((item) => item.status === "running" && now - item.at < 15_000);

  return {
    phase,
    detail,
    transcript,
    activity,
    steps,
    running,
    levels,
    muted,
    elapsedSeconds,
    maxSeconds,
    start,
    hangUp,
    setMuted,
  };
}
