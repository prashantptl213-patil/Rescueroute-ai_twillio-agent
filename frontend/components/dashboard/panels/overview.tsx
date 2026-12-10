import { Activity, CalendarCheck, Gauge, PhoneCall, Radio, Truck, Users } from "lucide-react";

import { EmptyState, Panel, StatCard, StatusBadge } from "@/components/ui/primitives";
import type { Operations } from "@/hooks/use-operations";
import { callLabel } from "@/components/dashboard/panels/calls";
import { formatTime, humanize, ms, percent } from "@/lib/utils";

const EVENT_LABELS: Record<string, string> = {
  "call.started": "Call started",
  "call.status": "Call status",
  "call.transcript": "Transcript",
  "call.tool": "Tool",
  "call.handoff": "Handoff",
  "call.ended": "Call ended",
  "call.reviewed": "AI review ready",
  "location.shared": "Location shared",
  "booking.created": "Booking created",
  "booking.status": "Booking status",
  "notification.sent": "SMS sent",
  "notification.status": "SMS status",
};

export function OverviewPanel({ ops, onOpenCall }: { ops: Operations; onOpenCall: (sid: string) => void }) {
  const { analytics, calls, bookings, events } = ops;
  const activeCalls = calls.filter((call) => call.active).length;
  const activeBookings = bookings.filter((b) => !["COMPLETED", "CANCELLED", "FAILED"].includes(b.status)).length;

  return (
    <div className="space-y-5">
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard label="Active calls" value={activeCalls} icon={PhoneCall} accent={activeCalls > 0} hint={`${analytics?.calls.total ?? 0} total`} />
        <StatCard label="Active jobs" value={activeBookings} icon={Truck} hint={`${analytics?.bookings.by_status.COMPLETED ?? 0} completed`} />
        <StatCard
          label="Booking conversion"
          value={percent(analytics?.calls.booking_conversion)}
          icon={CalendarCheck}
          hint="calls that ended in a booking"
        />
        <StatCard
          label="Median response"
          value={ms(analytics?.voice.response_latency_median_ms)}
          icon={Gauge}
          hint={`p95 ${ms(analytics?.voice.response_latency_p95_ms)}`}
        />
      </div>

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
        <Panel title="Recent calls" icon={Users}>
          {calls.length ? (
            <ul className="divide-y divide-shade/10">
              {calls.slice(0, 8).map((call) => (
                <li key={call.call_sid}>
                  <button
                    type="button"
                    onClick={() => onOpenCall(call.call_sid)}
                    className="flex w-full items-center justify-between gap-3 px-5 py-3 text-left text-sm transition hover:bg-shade/[0.03]"
                  >
                    <span className="min-w-0">
                      <span className="font-medium text-ink-50">{call.caller}</span>
                      <span className="ml-2 text-xs text-ink-400">
                        {formatTime(call.started_at)} · {humanize(call.stage) || "—"}
                      </span>
                    </span>
                    <StatusBadge value={callLabel(call)} />
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <EmptyState icon={PhoneCall}>No calls yet. Start one from the home page or call the Twilio number.</EmptyState>
          )}
        </Panel>

        <Panel
          title="Live activity"
          icon={Activity}
          actions={
            <span className="flex items-center gap-1.5 text-xs text-ink-400">
              <Radio className="h-3.5 w-3.5" aria-hidden /> Server-Sent Events
            </span>
          }
        >
          {events.length ? (
            <ul className="scroll-thin max-h-[26rem] divide-y divide-shade/10 overflow-y-auto">
              {events.slice(0, 20).map((event, index) => (
                <li key={`${event.ts}-${index}`} className="flex items-start gap-3 px-5 py-3 text-sm animate-fade-up">
                  <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-brand-400" />
                  <div className="min-w-0 flex-1">
                    <p className="text-ink-200">
                      <span className="font-medium text-ink-50">{EVENT_LABELS[event.type] ?? event.type}</span>
                      {typeof event.tool === "string" && <span className="ml-2 font-mono text-xs text-ink-400">{event.tool}</span>}
                      {typeof event.status === "string" && <span className="ml-2 text-xs text-ink-400">{humanize(event.status)}</span>}
                    </p>
                    {typeof event.text === "string" && (
                      <p className="mt-0.5 truncate text-xs text-ink-400">
                        {String(event.role ?? "")}: {event.text}
                      </p>
                    )}
                  </div>
                  <time className="shrink-0 font-mono text-[11px] text-ink-400">
                    {new Date(event.ts * 1000).toLocaleTimeString()}
                  </time>
                </li>
              ))}
            </ul>
          ) : (
            <EmptyState icon={Radio}>Waiting for live events…</EmptyState>
          )}
        </Panel>
      </div>
    </div>
  );
}
