import { BadgeCheck, FlaskConical, Gauge, ShieldCheck, Siren, Target } from "lucide-react";

import { SectionHeading } from "@/components/landing/sections";
import evaluation from "@/data/evaluation.json";
import { SITE } from "@/lib/site";

type Rate = { passed: number; of: number; rate: number | null };
type Evaluation = {
  available: boolean;
  run_at?: string;
  model?: string;
  scenarios?: number;
  passed?: number;
  intent_accuracy?: Rate;
  tool_selection_accuracy?: Rate;
  booking_completion_eligible?: Rate;
  emergency_escalation?: Rate;
  unauthorized_bookings?: number;
  duplicate_bookings?: number;
  latency_ms?: { turns: number; median: number | null; p95: number | null };
  automated_tests?: number;
};

const data = evaluation as Evaluation;

function pct(rate?: Rate): string {
  return rate?.rate == null ? "—" : `${Math.round(rate.rate * 100)}%`;
}

export function Results() {
  const cards = data.available
    ? [
        { icon: Target, label: "Scenarios passed", value: `${data.passed}/${data.scenarios}`, hint: "16 categories" },
        { icon: BadgeCheck, label: "Intent accuracy", value: pct(data.intent_accuracy), hint: "target ≥ 95%" },
        { icon: FlaskConical, label: "Tool selection", value: pct(data.tool_selection_accuracy), hint: "target ≥ 95%" },
        {
          icon: Gauge,
          label: "Median response",
          value: data.latency_ms?.median == null ? "—" : `${Math.round(data.latency_ms.median)} ms`,
          hint: `p95 ${data.latency_ms?.p95 == null ? "—" : `${Math.round(data.latency_ms.p95)} ms`}`,
        },
        { icon: Siren, label: "Emergency escalation", value: pct(data.emergency_escalation), hint: "target 100%" },
        {
          icon: ShieldCheck,
          label: "Unauthorised bookings",
          value: String(data.unauthorized_bookings ?? "—"),
          hint: `duplicates: ${data.duplicate_bookings ?? "—"}`,
        },
      ]
    : [];

  return (
    <section id="results" className="scroll-mt-20 px-5 py-20 sm:px-8">
      <div className="mx-auto max-w-7xl">
        <SectionHeading eyebrow="Results" title="Evaluated against the real model">
          A rule-based simulated caller plays scripted scenarios — normal requests, corrections, ambiguous places, noise,
          prompt injection, tool failures, emergencies — against the live Gemini model and the real tool layer.
        </SectionHeading>
        {data.available ? (
          <>
            <div className="mt-14 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              {cards.map(({ icon: Icon, label, value, hint }) => (
                <div key={label} className="glass rounded-2xl p-6">
                  <div className="flex items-center justify-between">
                    <p className="text-xs font-medium uppercase tracking-wider text-ink-400">{label}</p>
                    <Icon className="h-4 w-4 text-brand-600" aria-hidden />
                  </div>
                  <p className="mt-3 text-4xl font-semibold tracking-tight text-ink-50 tabular-nums">{value}</p>
                  <p className="mt-1 text-xs text-ink-400">{hint}</p>
                </div>
              ))}
            </div>
            <p className="mt-6 text-center text-xs text-ink-400">
              Run {data.run_at} with {data.model}. Latency is text-in to first audio-out and excludes phone-network delay.{" "}
              <a className="text-brand-600 hover:underline" href={`${SITE.repository}/blob/main/evaluation/REPORT.md`}>
                Full report
              </a>
            </p>
          </>
        ) : (
          <div className="glass mx-auto mt-12 max-w-2xl rounded-2xl p-8 text-center text-sm text-ink-300">
            Results appear here after a complete run of all 123 scenarios (
            <code className="font-mono text-brand-600">evaluation/eval_runner.py</code>, then{" "}
            <code className="font-mono text-brand-600">evaluation/publish.py</code>). Only measured numbers are shown.
          </div>
        )}
      </div>
    </section>
  );
}
