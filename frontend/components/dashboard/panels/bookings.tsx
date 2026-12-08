"use client";

import { CalendarCheck, History, LoaderCircle, SlidersHorizontal } from "lucide-react";
import { useState } from "react";

import { Badge, EmptyState, Panel, StatusBadge, buttonStyles, inputStyles } from "@/components/ui/primitives";
import type { Operations } from "@/hooks/use-operations";
import { errorMessage } from "@/lib/api";
import { cn, formatDateTime, humanize } from "@/lib/utils";

export function BookingsPanel({
  ops,
  selected,
  onSelect,
}: {
  ops: Operations;
  selected: string;
  onSelect: (reference: string) => void;
}) {
  const { bookings, bookingDetail } = ops;
  const detail = bookingDetail && bookingDetail.reference === selected ? bookingDetail : null;
  const [nextStatus, setNextStatus] = useState("");
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const chosen = detail && detail.allowed_next.includes(nextStatus) ? nextStatus : (detail?.allowed_next[0] ?? "");

  async function save() {
    if (!detail || !chosen || saving) return;
    if (chosen === "CANCELLED" && !note.trim()) {
      ops.setError("Enter a reason before cancelling a booking.");
      return;
    }
    setSaving(true);
    try {
      await ops.changeBookingStatus(detail.reference, chosen, note);
      setNote("");
      setNextStatus("");
    } catch (reason) {
      ops.setError(errorMessage(reason, "Booking status could not be changed."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="grid gap-5 xl:grid-cols-[minmax(0,1.7fr)_minmax(0,1fr)]">
      <Panel title={`Bookings (${bookings.length})`} icon={CalendarCheck} bodyClassName="overflow-x-auto">
        {bookings.length ? (
          <table className="w-full min-w-[640px] whitespace-nowrap text-left text-sm">
            <thead className="text-[11px] uppercase tracking-wider text-ink-400">
              <tr>
                {["Reference", "Service", "Provider", "Price", "ETA", "Status"].map((h) => (
                  <th key={h} className="px-4 py-3 font-medium">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-shade/10">
              {bookings.map((b) => (
                <tr
                  key={b.reference}
                  onClick={() => onSelect(b.reference)}
                  className={cn(
                    "cursor-pointer transition hover:bg-shade/[0.03]",
                    selected === b.reference && "bg-brand-500/[0.07]",
                  )}
                >
                  <td className="px-4 py-3 font-mono text-xs font-semibold text-ink-50">{b.reference}</td>
                  <td className="px-4 py-3 capitalize text-ink-200">{humanize(b.service)}</td>
                  <td className="px-4 py-3 text-ink-300">{b.provider_name}</td>
                  <td className="px-4 py-3 tabular-nums text-ink-200">
                    {b.price} {b.currency}
                  </td>
                  <td className="px-4 py-3 tabular-nums text-ink-300">{b.eta_minutes} min</td>
                  <td className="px-4 py-3">
                    <StatusBadge value={b.status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <EmptyState icon={CalendarCheck}>No bookings yet.</EmptyState>
        )}
      </Panel>

      <Panel title="Operator actions" icon={SlidersHorizontal}>
        {detail ? (
          <div className="space-y-5 p-5">
            <div className="flex items-start justify-between gap-3">
              <div>
                <p className="font-mono text-lg font-semibold text-ink-50">{detail.reference}</p>
                <p className="mt-0.5 text-sm capitalize text-ink-400">
                  {humanize(detail.service)} · {detail.provider_name}
                </p>
              </div>
              <div className="flex flex-col items-end gap-1.5">
                <StatusBadge value={detail.status} />
                {detail.simulated && <Badge tone="warning">simulated</Badge>}
              </div>
            </div>

            <div className="space-y-2">
              <label className="block text-xs font-medium uppercase tracking-wider text-ink-400" htmlFor="next-status">
                Move to
              </label>
              <select
                id="next-status"
                value={chosen}
                onChange={(e) => setNextStatus(e.target.value)}
                className={inputStyles}
                disabled={!detail.allowed_next.length}
              >
                {detail.allowed_next.map((status) => (
                  <option key={status} value={status}>
                    {humanize(status)}
                  </option>
                ))}
                {!detail.allowed_next.length && <option value="">No further transitions</option>}
              </select>
              <label className="block pt-2 text-xs font-medium uppercase tracking-wider text-ink-400" htmlFor="status-note">
                Note {chosen === "CANCELLED" ? "(required)" : "(optional)"}
              </label>
              <textarea
                id="status-note"
                maxLength={200}
                value={note}
                onChange={(e) => setNote(e.target.value)}
                className={cn(inputStyles, "min-h-20")}
              />
              <button type="button" disabled={!chosen || saving} onClick={() => void save()} className={buttonStyles.primary}>
                {saving && <LoaderCircle className="h-4 w-4 animate-spin" />}
                {saving ? "Saving…" : "Update booking"}
              </button>
            </div>

            <div className="border-t border-shade/10 pt-4">
              <h3 className="mb-3 flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-ink-400">
                <History className="h-3.5 w-3.5" /> History
              </h3>
              <ol className="relative space-y-3 border-l border-shade/10 pl-4">
                {detail.history.map((entry, index) => (
                  <li key={`${entry.at}-${index}`} className="relative text-xs">
                    <span className="absolute -left-[21px] top-1 h-2.5 w-2.5 rounded-full bg-brand-500 ring-4 ring-ink-900" />
                    <p className="text-ink-200">
                      {entry.from ? `${humanize(entry.from)} → ` : ""}
                      <span className="font-semibold text-ink-50">{humanize(entry.to)}</span>
                    </p>
                    <p className="text-ink-400">
                      {formatDateTime(entry.at)} · {entry.by}
                      {entry.note ? ` · ${entry.note}` : ""}
                    </p>
                  </li>
                ))}
              </ol>
            </div>
          </div>
        ) : (
          <EmptyState icon={SlidersHorizontal}>Select a booking to see its history and move it along.</EmptyState>
        )}
      </Panel>
    </div>
  );
}
