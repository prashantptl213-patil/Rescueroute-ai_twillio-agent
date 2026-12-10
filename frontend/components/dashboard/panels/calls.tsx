import { Bot, Globe, MessagesSquare, Phone, PhoneCall, User } from "lucide-react";

import { CallReviewPanel } from "@/components/dashboard/panels/call-review";
import { Badge, EmptyState, Panel, StatusBadge } from "@/components/ui/primitives";
import type { Operations } from "@/hooks/use-operations";
import { cn, formatDateTime, formatTime, humanize } from "@/lib/utils";
import type { Call } from "@/types/operations";

const FINAL_CALL_STATUSES = ["completed", "busy", "failed", "no-answer", "canceled"];

/** A call is archived when its stream ends; Twilio's final status can arrive later. */
export function callLabel(call: Call): string | null {
  if (call.active) return "active";
  if (call.ended_at && !FINAL_CALL_STATUSES.includes(call.status ?? "")) return "ended";
  return call.status;
}

export function CallsPanel({ ops, selected, onSelect }: { ops: Operations; selected: string; onSelect: (sid: string) => void }) {
  const { calls, callDetail } = ops;
  const detail = callDetail && callDetail.call_sid === selected ? callDetail : null;

  return (
    <div className="grid gap-5 xl:grid-cols-[minmax(0,0.9fr)_minmax(0,1.3fr)]">
      <Panel title={`Calls (${calls.length})`} icon={PhoneCall}>
        {calls.length ? (
          <ul className="scroll-thin max-h-[40rem] divide-y divide-shade/10 overflow-y-auto">
            {calls.map((call) => (
              <li key={call.call_sid}>
                <button
                  type="button"
                  onClick={() => onSelect(call.call_sid)}
                  className={cn(
                    "w-full px-5 py-3.5 text-left text-sm transition hover:bg-shade/[0.03]",
                    selected === call.call_sid && "bg-brand-500/[0.07] shadow-[inset_2px_0_0_var(--color-brand-500)]",
                  )}
                >
                  <span className="flex items-center justify-between gap-2">
                    <span className="flex items-center gap-2 font-medium text-ink-50">
                      {call.direction === "web" ? (
                        <Globe className="h-3.5 w-3.5 text-sky-600" aria-hidden />
                      ) : (
                        <Phone className="h-3.5 w-3.5 text-ink-400" aria-hidden />
                      )}
                      {call.caller}
                    </span>
                    <StatusBadge value={callLabel(call)} />
                  </span>
                  <span className="mt-1 block text-xs text-ink-400">
                    {formatDateTime(call.started_at)} · {humanize(call.stage) || "—"}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState icon={PhoneCall}>No calls recorded yet.</EmptyState>
        )}
      </Panel>

      <div className="min-w-0 space-y-5">
      {detail && <CallReviewPanel detail={detail} onRerun={ops.reviewCall} />}
      <Panel
        title="Transcript"
        icon={MessagesSquare}
        actions={
          detail && (
            <span className="flex items-center gap-2">
              {detail.stage && <Badge tone="brand">{humanize(detail.stage)}</Badge>}
              <Badge>{detail.end_reason ? humanize(detail.end_reason) : detail.active ? "in progress" : "ended"}</Badge>
            </span>
          )
        }
      >
        {detail ? (
          <ol className="scroll-thin max-h-[40rem] space-y-3 overflow-y-auto p-5">
            {detail.transcript.map((entry, index) => {
              const caller = entry.role === "caller";
              return (
                <li key={`${entry.at}-${index}`} className={cn("flex gap-3", caller && "flex-row-reverse")}>
                  <span
                    className={cn(
                      "grid h-8 w-8 shrink-0 place-items-center rounded-full ring-1",
                      caller ? "bg-signal-500/10 ring-signal-500/25" : "bg-brand-500/10 ring-brand-500/25",
                    )}
                  >
                    {caller ? <User className="h-4 w-4 text-signal-600" /> : <Bot className="h-4 w-4 text-brand-600" />}
                  </span>
                  <div
                    className={cn(
                      "max-w-[80%] rounded-2xl px-4 py-2.5 text-sm leading-relaxed ring-1",
                      caller ? "rounded-tr-md bg-signal-500/[0.07] ring-signal-500/15" : "rounded-tl-md bg-shade/[0.04] ring-shade/12",
                    )}
                  >
                    <p className="text-ink-200">{entry.text}</p>
                    <time className="mt-1 block text-[11px] text-ink-400">{formatTime(entry.at)}</time>
                  </div>
                </li>
              );
            })}
            {!detail.transcript.length && <li className="text-sm text-ink-400">No transcript available.</li>}
          </ol>
        ) : (
          <EmptyState icon={MessagesSquare}>Select a call to read its transcript and AI review.</EmptyState>
        )}
      </Panel>
      </div>
    </div>
  );
}
