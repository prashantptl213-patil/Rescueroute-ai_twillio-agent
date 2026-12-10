import { AudioLines, ChartColumn, Clock, Gauge, Hand, Sparkles, Star, Timer, Wrench, Zap } from "lucide-react";

import { EmptyState, Panel, StatCard } from "@/components/ui/primitives";
import type { Operations } from "@/hooks/use-operations";
import { humanize, ms } from "@/lib/utils";
import type { Counts } from "@/types/operations";

function Breakdown({ title, counts }: { title: string; counts: Counts }) {
  const entries = Object.entries(counts).sort((a, b) => b[1] - a[1]);
  const max = Math.max(1, ...entries.map(([, n]) => n));
  return (
    <Panel title={title} icon={ChartColumn}>
      {entries.length ? (
        <ul className="space-y-3 p-5">
          {entries.map(([key, n]) => (
            <li key={key} className="text-sm">
              <div className="flex justify-between gap-2">
                <span className="capitalize text-ink-200">{humanize(key)}</span>
                <span className="font-mono text-xs tabular-nums text-ink-400">{n}</span>
              </div>
              <div className="mt-1.5 h-1.5 rounded-full bg-shade/6">
                <div
                  className="h-1.5 rounded-full bg-gradient-to-r from-brand-400 to-brand-600 transition-all duration-700"
                  style={{ width: `${(n / max) * 100}%` }}
                />
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <p className="p-5 text-sm text-ink-400">No data yet.</p>
      )}
    </Panel>
  );
}

export function AnalyticsPanel({ ops }: { ops: Operations }) {
  const stats = ops.analytics;
  if (!stats) return <EmptyState icon={ChartColumn}>Loading analytics…</EmptyState>;
  const completion = stats.bookings.total
    ? `${Math.round(((stats.bookings.by_status.COMPLETED ?? 0) / stats.bookings.total) * 100)}%`
    : "—";
  return (
    <div className="space-y-5">
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard label="Median response" value={ms(stats.voice.response_latency_median_ms)} icon={Gauge} accent />
        <StatCard label="p95 response" value={ms(stats.voice.response_latency_p95_ms)} icon={Timer} />
        <StatCard label="First agent audio" value={ms(stats.voice.first_audio_ms)} icon={AudioLines} />
        <StatCard label="Gemini connect" value={ms(stats.voice.gemini_connect_ms)} icon={Zap} />
        <StatCard label="Interruptions / call" value={stats.voice.interruptions_per_call ?? "—"} icon={Hand} />
        <StatCard label="Barge-in to silence" value={ms(stats.voice.interruption_clear_ms)} icon={Hand} hint="clear sent to the caller" />
        <StatCard
          label="Average call"
          value={stats.calls.average_duration_seconds == null ? "—" : `${Math.round(stats.calls.average_duration_seconds)} s`}
          icon={Clock}
        />
        <StatCard label="Jobs completed" value={completion} icon={Wrench} hint={`${stats.bookings.total} bookings`} />
      </div>
      <p className="text-xs text-ink-400">Voice figures cover the last {stats.voice.calls_measured} measured calls.</p>

      <div className="grid gap-5 md:grid-cols-2 xl:grid-cols-3">
        <Breakdown title="Bookings by status" counts={stats.bookings.by_status} />
        <Breakdown title="Bookings by service" counts={stats.bookings.by_service} />
        <Breakdown title="Calls by end reason" counts={stats.calls.by_end_reason} />
      </div>

      <section aria-labelledby="ai-reviews" className="space-y-4">
        <h2 id="ai-reviews" className="flex items-center gap-2 text-sm font-semibold text-ink-50">
          <Sparkles className="h-4 w-4 text-brand-600" aria-hidden /> AI call reviews
        </h2>
        {stats.reviews.reviewed ? (
          <div className="grid gap-5 md:grid-cols-2 xl:grid-cols-4">
            <div className="grid gap-4">
              <StatCard label="Calls reviewed" value={stats.reviews.reviewed} icon={Sparkles} />
              <StatCard
                label="Average quality"
                value={stats.reviews.average_quality == null ? "—" : Math.round(stats.reviews.average_quality)}
                hint="out of 100, scored by the AI"
                icon={Star}
                accent
              />
            </div>
            <Breakdown title="Caller sentiment" counts={stats.reviews.by_sentiment} />
            <div className="xl:col-span-2">
              <Breakdown title="Call outcomes" counts={stats.reviews.by_outcome} />
            </div>
          </div>
        ) : (
          <p className="glass rounded-2xl px-5 py-4 text-sm text-ink-400">
            No calls reviewed yet. With an AI key configured, every finished call gets a summary, sentiment and quality score.
          </p>
        )}
      </section>

      <Panel title="Tool executions" icon={Wrench} bodyClassName="overflow-x-auto">
        {stats.tools.length ? (
          <table className="w-full min-w-[560px] text-left text-sm">
            <thead className="text-[11px] uppercase tracking-wider text-ink-400">
              <tr>
                {["Tool", "Calls", "Success", "Average"].map((h) => (
                  <th key={h} className="px-5 py-3 font-medium">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-shade/10">
              {stats.tools.map((t) => {
                const success = t.calls ? (t.calls - t.failures) / t.calls : 0;
                return (
                  <tr key={t.tool}>
                    <td className="px-5 py-2.5 font-mono text-xs text-ink-200">{t.tool}</td>
                    <td className="px-5 py-2.5 tabular-nums text-ink-300">{t.calls}</td>
                    <td className="px-5 py-2.5">
                      <div className="flex items-center gap-2">
                        <div className="h-1.5 w-20 rounded-full bg-shade/6">
                          <div className="h-1.5 rounded-full bg-signal-500" style={{ width: `${Math.round(success * 100)}%` }} />
                        </div>
                        <span className="font-mono text-xs text-ink-400">{Math.round(success * 100)}%</span>
                      </div>
                    </td>
                    <td className="px-5 py-2.5 font-mono text-xs tabular-nums text-ink-300">{Math.round(t.average_ms)} ms</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        ) : (
          <EmptyState icon={Wrench}>No tool executions yet.</EmptyState>
        )}
      </Panel>
    </div>
  );
}
