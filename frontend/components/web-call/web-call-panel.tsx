"use client";

import {
  CircleAlert,
  CircleCheck,
  Headset,
  LoaderCircle,
  Lock,
  Mic,
  MicOff,
  Phone,
  PhoneOff,
  Sparkles,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { buttonStyles, inputStyles } from "@/components/ui/primitives";
import { VoiceOrb } from "@/components/web-call/voice-orb";
import { TOOL_LABELS, useWebCall } from "@/hooks/use-web-call";
import { API_BASE_URL } from "@/lib/config";
import { cn, formatDuration } from "@/lib/utils";

type WebCallConfig = {
  enabled: boolean;
  access_code_required: boolean;
  max_seconds: number;
  demo_region: string;
  phone_number: string | null;
};

const SUGGESTIONS = [
  "My car won't start — I think the battery is dead.",
  "I'm safe, I'm in a parking lot.",
  "It's a grey Honda Civic.",
  "I'm at the Holyoke Mall in Holyoke.",
  "Yes, please book it.",
];

const PHASE_LABEL: Record<string, string> = {
  idle: "Ready when you are",
  requesting: "Waiting for microphone permission…",
  connecting: "Connecting to the agent…",
  live: "Live — just talk",
  ended: "Call ended",
  error: "Something went wrong",
};

export function WebCallPanel() {
  const call = useWebCall();
  const [config, setConfig] = useState<WebCallConfig | null>(null);
  const [configError, setConfigError] = useState(false);
  const [accessCode, setAccessCode] = useState("");
  const transcriptBox = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    fetch(`${API_BASE_URL}/api/web-calls/config`, { signal: controller.signal, cache: "no-store" })
      .then((r) => (r.ok ? (r.json() as Promise<WebCallConfig>) : Promise.reject(new Error(String(r.status)))))
      .then(setConfig)
      .catch(() => {
        if (!controller.signal.aborted) setConfigError(true);
      });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    // Scroll the transcript box only: scrollIntoView would also move the page.
    const box = transcriptBox.current;
    if (box && call.transcript.length) box.scrollTo({ top: box.scrollHeight, behavior: "smooth" });
  }, [call.transcript.length]);

  const busy = call.phase === "requesting" || call.phase === "connecting";
  const live = call.phase === "live";
  const canStart = Boolean(config?.enabled) && !busy && !live;
  const remaining = Math.max(0, call.maxSeconds - call.elapsedSeconds);

  return (
    <div className="glass relative overflow-hidden rounded-3xl">
      <div className="pointer-events-none absolute inset-x-0 -top-40 mx-auto h-80 w-[36rem] rounded-full bg-brand-500/15 blur-3xl" />
      <div className="relative grid lg:grid-cols-[minmax(0,0.95fr)_minmax(0,1.05fr)]">
        {/* Call controls */}
        <div className="flex flex-col items-center gap-6 border-b border-shade/14 p-8 lg:border-b-0 lg:border-r">
          <div className="flex w-full items-center justify-between text-xs">
            <span
              className={cn(
                "inline-flex items-center gap-2 rounded-full px-3 py-1 font-medium ring-1 ring-inset",
                live ? "bg-signal-500/10 text-signal-600 ring-signal-500/25" : "bg-shade/5 text-ink-300 ring-shade/14",
              )}
            >
              <span className="relative flex h-2 w-2">
                {live && <span className="absolute inline-flex h-full w-full rounded-full bg-signal-400 animate-ping-soft" />}
                <span className={cn("relative inline-flex h-2 w-2 rounded-full", live ? "bg-signal-400" : "bg-ink-400")} />
              </span>
              {PHASE_LABEL[call.phase]}
            </span>
            <span className="font-mono tabular-nums text-ink-400">
              {live ? `${formatDuration(call.elapsedSeconds)} · ${formatDuration(remaining)} left` : "Browser call"}
            </span>
          </div>

          <VoiceOrb phase={call.phase} levels={call.levels} />

          <div className="h-6 text-center text-sm">
            {call.running ? (
              <span className="inline-flex items-center gap-2 text-brand-600">
                <LoaderCircle className="h-4 w-4 animate-spin" aria-hidden />
                <span className="shimmer-text font-medium">{TOOL_LABELS[call.running.tool] ?? call.running.tool}…</span>
              </span>
            ) : live ? (
              <span className="text-ink-400">The agent is listening — interrupt any time.</span>
            ) : null}
          </div>

          {config?.access_code_required && !live && (
            <div className="w-full max-w-xs">
              <label htmlFor="access-code" className="mb-1.5 flex items-center gap-1.5 text-xs text-ink-400">
                <Lock className="h-3.5 w-3.5" aria-hidden /> Access code
              </label>
              <input
                id="access-code"
                className={inputStyles}
                value={accessCode}
                onChange={(e) => setAccessCode(e.target.value)}
                placeholder="Enter the demo access code"
                autoComplete="off"
              />
            </div>
          )}

          <div className="flex flex-wrap items-center justify-center gap-3">
            {live ? (
              <>
                <button
                  type="button"
                  className={buttonStyles.secondary}
                  onClick={() => call.setMuted(!call.muted)}
                  aria-pressed={call.muted}
                >
                  {call.muted ? <MicOff className="h-4 w-4" /> : <Mic className="h-4 w-4" />}
                  {call.muted ? "Unmute" : "Mute"}
                </button>
                <button type="button" className={buttonStyles.danger} onClick={call.hangUp}>
                  <PhoneOff className="h-4 w-4" /> Hang up
                </button>
              </>
            ) : (
              <button
                type="button"
                className={cn(buttonStyles.primary, "px-7 py-3 text-base")}
                disabled={!canStart}
                onClick={() => void call.start(accessCode)}
              >
                {busy ? <LoaderCircle className="h-5 w-5 animate-spin" /> : <Phone className="h-5 w-5" />}
                {busy ? "Connecting…" : call.phase === "ended" ? "Call again" : "Start a call"}
              </button>
            )}
          </div>

          {(call.phase === "error" || configError || (config && !config.enabled)) && (
            <p role="alert" className="flex max-w-sm items-start gap-2 text-left text-sm text-alert-600">
              <CircleAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
              {call.phase === "error"
                ? call.detail
                : configError
                  ? `The backend at ${API_BASE_URL} is not reachable. Start it with "docker compose up".`
                  : "Browser calls are switched off, or GOOGLE_API_KEY is not configured on the backend."}
            </p>
          )}

          <p className="flex items-center gap-2 text-xs text-ink-400">
            <Headset className="h-3.5 w-3.5" aria-hidden />
            Headphones give the best experience. Calls last up to {Math.round((config?.max_seconds ?? 300) / 60)} min.
          </p>
        </div>

        {/* Conversation */}
        <div className="flex min-h-[32rem] flex-col">
          <ol className="grid grid-cols-7 gap-1 border-b border-shade/14 px-5 py-4" aria-label="Booking progress">
            {call.steps.map((step, index) => (
              <li key={step.key} className="flex flex-col items-center gap-1.5 text-center">
                <span
                  className={cn(
                    "grid h-7 w-7 place-items-center rounded-full text-[11px] font-semibold ring-1 transition-all duration-500",
                    step.done
                      ? "bg-signal-500/15 text-signal-600 ring-signal-500/40 shadow-[0_0_18px_-4px_rgba(16,185,129,0.7)]"
                      : "bg-shade/5 text-ink-400 ring-shade/14",
                  )}
                >
                  {step.done ? <CircleCheck className="h-4 w-4" aria-hidden /> : index + 1}
                </span>
                <span className={cn("text-[10px] leading-tight sm:text-[11px]", step.done ? "text-ink-200" : "text-ink-400")}>
                  {step.label}
                </span>
              </li>
            ))}
          </ol>

          <div ref={transcriptBox} className="scroll-thin flex-1 space-y-3 overflow-y-auto px-5 py-5" style={{ maxHeight: "26rem" }}>
            {call.transcript.length === 0 ? (
              <div className="flex h-full flex-col justify-center gap-4 py-6">
                <p className="flex items-center gap-2 text-sm font-medium text-ink-50">
                  <Sparkles className="h-4 w-4 text-brand-600" aria-hidden /> Try saying
                </p>
                <ul className="space-y-2">
                  {SUGGESTIONS.map((line) => (
                    <li key={line} className="rounded-xl border border-shade/14 bg-shade/[0.03] px-4 py-2.5 text-sm text-ink-300">
                      “{line}”
                    </li>
                  ))}
                </ul>
                <p className="text-xs text-ink-400">
                  Describe a place in or around {config?.demo_region ?? "the demo region"}. Providers and prices are simulated.
                </p>
              </div>
            ) : (
              call.transcript.map((line) => (
                <div
                  key={line.id}
                  className={cn(
                    "flex animate-fade-up",
                    line.role === "caller" ? "justify-end" : line.role === "system" ? "justify-center" : "justify-start",
                  )}
                >
                  <p
                    className={cn(
                      "max-w-[85%] rounded-2xl px-4 py-2.5 text-sm leading-relaxed",
                      line.role === "caller" && "rounded-br-md bg-signal-500/12 text-ink-200 ring-1 ring-signal-500/20",
                      line.role === "agent" && "rounded-bl-md bg-shade/[0.05] text-ink-200 ring-1 ring-shade/12",
                      line.role === "system" && "bg-amber-400/10 text-xs text-amber-800 ring-1 ring-amber-400/20",
                    )}
                  >
                    {line.role !== "system" && (
                      <span
                        className={cn(
                          "mb-0.5 block text-[10px] font-semibold uppercase tracking-wider",
                          line.role === "caller" ? "text-signal-600" : "text-brand-600",
                        )}
                      >
                        {line.role === "caller" ? "You" : "RescueRoute AI"}
                      </span>
                    )}
                    {line.text}
                  </p>
                </div>
              ))
            )}
          </div>

          {call.activity.length > 0 && (
            <div className="border-t border-shade/14 px-5 py-3">
              <p className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-ink-400">Agent actions</p>
              <ul className="flex flex-wrap gap-1.5">
                {call.activity
                  .filter((item) => item.status !== "running")
                  .slice(0, 6)
                  .map((item) => (
                    <li
                      key={`${item.tool}-${item.at}`}
                      className={cn(
                        "rounded-lg px-2 py-1 font-mono text-[11px] ring-1",
                        item.status === "ok"
                          ? "bg-signal-500/10 text-signal-600 ring-signal-500/20"
                          : "bg-amber-400/10 text-amber-700 ring-amber-400/20",
                      )}
                    >
                      {item.tool}
                    </li>
                  ))}
              </ul>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
