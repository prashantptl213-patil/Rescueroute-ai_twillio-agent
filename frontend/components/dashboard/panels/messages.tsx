import { Headset, MessageSquare } from "lucide-react";

import { EmptyState, Panel, StatusBadge } from "@/components/ui/primitives";
import type { Operations } from "@/hooks/use-operations";
import { formatDateTime, humanize } from "@/lib/utils";

export function MessagesPanel({ ops }: { ops: Operations }) {
  const { notifications, handoffs } = ops;
  return (
    <div className="grid gap-5 xl:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
      <Panel title={`SMS notifications (${notifications.length})`} icon={MessageSquare} bodyClassName="overflow-x-auto">
        {notifications.length ? (
          <table className="w-full min-w-[680px] text-left text-sm">
            <thead className="text-[11px] uppercase tracking-wider text-ink-400">
              <tr>
                {["Sent", "Type", "Recipient", "Booking", "Status", "Error"].map((h) => (
                  <th key={h} className="px-5 py-3 font-medium">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-shade/10">
              {notifications.map((n) => (
                <tr key={n.id}>
                  <td className="px-5 py-3 text-xs text-ink-400">{formatDateTime(n.created_at)}</td>
                  <td className="px-5 py-3 capitalize text-ink-200">{humanize(n.kind)}</td>
                  <td className="px-5 py-3 font-mono text-xs text-ink-300">{n.recipient}</td>
                  <td className="px-5 py-3 font-mono text-xs text-ink-300">{n.booking_reference ?? "—"}</td>
                  <td className="px-5 py-3">
                    <StatusBadge value={n.status} />
                  </td>
                  <td className="px-5 py-3 font-mono text-xs text-ink-400">{n.error_code ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <EmptyState icon={MessageSquare}>No texts sent. SMS is off unless ENABLE_SMS=true.</EmptyState>
        )}
      </Panel>

      <Panel title={`Human handoffs (${handoffs.length})`} icon={Headset}>
        {handoffs.length ? (
          <ul className="divide-y divide-shade/10">
            {handoffs.map((h, index) => (
              <li key={`${h.call_sid}-${h.created_at}-${index}`} className="p-5">
                <div className="flex flex-wrap justify-between gap-2 text-xs">
                  <span className="font-mono text-ink-300">{h.call_sid ?? "Unknown call"}</span>
                  <time className="text-ink-400">{formatDateTime(h.created_at)}</time>
                </div>
                <p className="mt-2 whitespace-pre-wrap text-sm leading-relaxed text-ink-200">
                  {h.summary ?? "No summary recorded."}
                </p>
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState icon={Headset}>No transfers to a human yet.</EmptyState>
        )}
      </Panel>
    </div>
  );
}
