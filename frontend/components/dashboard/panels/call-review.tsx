"use client";

import { CircleAlert, CircleCheck, CircleMinus, CircleX, LoaderCircle, RefreshCw, Sparkles } from "lucide-react";
import { useState } from "react";

import { Badge, Panel, type Tone, buttonStyles } from "@/components/ui/primitives";
import { errorMessage } from "@/lib/api";
import { cn, formatDateTime, humanize } from "@/lib/utils";
import type { CallDetail, CallReview, CheckResult } from "@/types/operations";

const CHECK_LABELS: Record<string, string> = {
  disclosed_ai_and_simulation: "Said it is an AI and dispatch is simulated",
  asked_about_safety_first: "Asked about safety first",
  confirmed_location: "Confirmed the location",
  explained_price_and_eta: "Explained price and arrival time",
  explicit_consent_before_booking: "Got a clear yes before booking",
  read_back_booking_reference: "Read back the booking reference",
};

const SENTIMENT_TONE: Record<CallReview["sentiment"], Tone> = {
  positive: "positive",
  neutral: "neutral",
  frustrated: "warning",
  distressed: "negative",
};

function scoreTone(score: number): { ring: string; text: string } {
  if (score >= 80) return { ring: "stroke-signal-500", text: "text-signal-600" };
  if (score >= 60) return { ring: "stroke-amber-500", text: "text-amber-700" };
  return { ring: "stroke-alert-400", text: "text-alert-600" };
}

function ScoreRing({ score }: { score: number }) {
  const radius = 26;
  const circumference = 2 * Math.PI * radius;
  const tone = scoreTone(score);
  return (
    <div className="relative grid h-16 w-16 shrink-0 place-items-center" aria-label={`Quality score ${score} out of 100`}>
      <svg viewBox="0 0 64 64" className="absolute inset-0 -rotate-90">
        <circle cx="32" cy="32" r={radius} className="fill-none stroke-shade/10" strokeWidth="6" />
        <circle
          cx="32"
          cy="32"
          r={radius}
          className={cn("fill-none transition-all duration-700", tone.ring)}
          strokeWidth="6"
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={circumference * (1 - score / 100)}
        />
      </svg>
      <span className={cn("text-lg font-semibold tabular-nums", tone.text)}>{score}</span>
    </div>
  );
}

function CheckIcon({ value }: { value: CheckResult }) {
  if (value === "yes") return <CircleCheck className="h-4 w-4 shrink-0 text-signal-600" aria-label="yes" />;
  if (value === "no") return <CircleX className="h-4 w-4 shrink-0 text-alert-600" aria-label="no" />;
  return <CircleMinus className="h-4 w-4 shrink-0 text-ink-400" aria-label="not applicable" />;
}

/** The AI's review of a finished call: what happened, how the caller felt, and whether the agent followed its script. */
export function CallReviewPanel({ detail, onRerun }: { detail: CallDetail; onRerun: (sid: string) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const review = detail.review;

  async function rerun() {
    setBusy(true);
    setError("");
    try {
      await onRerun(detail.call_sid);
    } catch (reason) {
      setError(errorMessage(reason, "The review could not be run."));
    } finally {
      setBusy(false);
    }
  }

  const action = !detail.active && (
    <button type="button" onClick={() => void rerun()} disabled={busy} className={buttonStyles.ghost}>
      {busy ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
      {review ? "Re-run" : "Review now"}
    </button>
  );

  return (
    <Panel title="AI call review" icon={Sparkles} actions={action}>
      {error && (
        <p role="alert" className="flex items-start gap-2 border-b border-shade/10 px-5 py-3 text-sm text-alert-600">
          <CircleAlert className="mt-0.5 h-4 w-4 shrink-0" /> {error}
        </p>
      )}
      {review ? (
        <div className="space-y-5 p-5">
          <div className="flex items-start gap-4">
            <ScoreRing score={review.quality_score} />
            <div className="min-w-0 space-y-2">
              <div className="flex flex-wrap gap-1.5">
                <Badge tone="brand">{humanize(review.outcome)}</Badge>
                <Badge tone={SENTIMENT_TONE[review.sentiment]} dot>
                  {review.sentiment}
                </Badge>
                {review.caller_need && <Badge>{review.caller_need}</Badge>}
              </div>
              <p className="text-sm leading-relaxed text-ink-200">{review.summary}</p>
              {review.sentiment_reason && <p className="text-xs text-ink-400">{review.sentiment_reason}</p>}
            </div>
          </div>

          <div className="grid gap-5 md:grid-cols-2">
            <div>
              <h3 className="text-[11px] font-medium uppercase tracking-wider text-ink-400">Script checks</h3>
              <ul className="mt-2 space-y-1.5">
                {Object.entries(CHECK_LABELS).map(([key, label]) => (
                  <li key={key} className="flex items-center gap-2 text-sm text-ink-200">
                    <CheckIcon value={review.checks[key] ?? "not_applicable"} />
                    {label}
                  </li>
                ))}
              </ul>
            </div>
            <div className="space-y-4">
              <div>
                <h3 className="text-[11px] font-medium uppercase tracking-wider text-ink-400">Issues</h3>
                {review.issues.length ? (
                  <ul className="mt-2 list-disc space-y-1 pl-4 text-sm text-ink-200 marker:text-ink-400">
                    {review.issues.map((issue) => (
                      <li key={issue}>{issue}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="mt-2 text-sm text-ink-400">None found.</p>
                )}
              </div>
              {review.follow_up && (
                <div className="rounded-xl bg-amber-400/10 px-3.5 py-2.5 ring-1 ring-amber-400/25">
                  <h3 className="text-[11px] font-medium uppercase tracking-wider text-amber-800">Follow-up</h3>
                  <p className="mt-1 text-sm text-ink-200">{review.follow_up}</p>
                </div>
              )}
            </div>
          </div>

          <p className="text-[11px] text-ink-400">
            Generated by {review.model} · {formatDateTime(review.reviewed_at)} · AI output, check before acting on it.
          </p>
        </div>
      ) : (
        <p className="px-5 py-4 text-sm text-ink-400">
          {detail.active
            ? "The review is written when the call ends."
            : "No review yet. Reviews run automatically after each call when an AI key is configured."}
        </p>
      )}
    </Panel>
  );
}
