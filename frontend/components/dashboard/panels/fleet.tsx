"use client";

import { Map as MapIcon, Star, Truck } from "lucide-react";
import dynamic from "next/dynamic";

import { Badge, EmptyState, Panel } from "@/components/ui/primitives";
import type { Operations } from "@/hooks/use-operations";
import { humanize } from "@/lib/utils";

// Leaflet touches `window` on import, so the map is never rendered on the server.
const LiveMap = dynamic(() => import("@/components/dashboard/live-map"), {
  ssr: false,
  loading: () => <div className="h-[34rem] animate-pulse rounded-xl bg-shade/[0.03]" />,
});

const DEFAULT_CENTER: [number, number] = [42.17, -72.6];

function centre(points: { latitude: number; longitude: number }[]): [number, number] {
  if (!points.length) return DEFAULT_CENTER;
  const sum = points.reduce((acc, p) => [acc[0] + p.latitude, acc[1] + p.longitude], [0, 0]);
  return [sum[0] / points.length, sum[1] / points.length];
}

function Legend({ color, children }: { color: string; children: string }) {
  return (
    <span className="flex items-center gap-1.5">
      <span className="h-2.5 w-2.5 rounded-full" style={{ background: color }} />
      {children}
    </span>
  );
}

export function MapPanel({ ops }: { ops: Operations }) {
  return (
    <Panel
      title={`Live map · ${ops.mapJobs.length} active job${ops.mapJobs.length === 1 ? "" : "s"}`}
      icon={MapIcon}
      actions={
        <div className="hidden flex-wrap gap-4 text-xs text-ink-400 sm:flex">
          <Legend color="#dc2626">Breakdown (≈100 m)</Legend>
          <Legend color="#ea580c">Assigned provider</Legend>
          <Legend color="#475569">Other providers</Legend>
        </div>
      }
    >
      <div className="p-2">
        <LiveMap providers={ops.providers} jobs={ops.mapJobs} center={centre(ops.providers)} />
      </div>
      <p className="px-5 pb-3 text-xs text-ink-400">Dashed lines connect provider and breakdown; they are not driving routes.</p>
    </Panel>
  );
}

export function ProvidersPanel({ ops }: { ops: Operations }) {
  const { providers } = ops;
  return (
    <Panel
      title={`Providers (${providers.length})`}
      icon={Truck}
      actions={<Badge tone="warning">all simulated</Badge>}
      bodyClassName="overflow-x-auto"
    >
      {providers.length ? (
        <table className="w-full min-w-[820px] text-left text-sm">
          <thead className="text-[11px] uppercase tracking-wider text-ink-400">
            <tr>
              {["Code", "Name", "Rating", "Load", "Radius", "Services", "Status"].map((h) => (
                <th key={h} className="px-5 py-3 font-medium">
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-shade/10">
            {providers.map((p) => {
              const load = p.max_jobs ? p.active_jobs / p.max_jobs : 0;
              return (
                <tr key={p.code} className="transition hover:bg-shade/[0.03]">
                  <td className="px-5 py-2.5 font-mono text-xs text-ink-400">{p.code}</td>
                  <td className="px-5 py-2.5 text-ink-200">{p.name}</td>
                  <td className="px-5 py-2.5">
                    <span className="inline-flex items-center gap-1 tabular-nums text-ink-200">
                      <Star className="h-3.5 w-3.5 fill-amber-300 text-amber-700" aria-hidden />
                      {p.rating.toFixed(1)}
                    </span>
                  </td>
                  <td className="px-5 py-2.5">
                    <div className="flex items-center gap-2">
                      <div className="h-1.5 w-16 rounded-full bg-shade/8">
                        <div
                          className="h-1.5 rounded-full bg-gradient-to-r from-brand-400 to-brand-600"
                          style={{ width: `${Math.round(load * 100)}%` }}
                        />
                      </div>
                      <span className="font-mono text-xs text-ink-400">
                        {p.active_jobs}/{p.max_jobs}
                      </span>
                    </div>
                  </td>
                  <td className="px-5 py-2.5 tabular-nums text-ink-300">{p.service_radius_km} km</td>
                  <td className="px-5 py-2.5">
                    <div className="flex flex-wrap gap-1">
                      {p.services.map((s) => (
                        <span key={s} className="rounded-md bg-shade/5 px-1.5 py-0.5 text-[11px] capitalize text-ink-300">
                          {humanize(s)}
                        </span>
                      ))}
                    </div>
                  </td>
                  <td className="px-5 py-2.5">
                    <Badge tone={!p.available ? "negative" : p.active_jobs >= p.max_jobs ? "warning" : "positive"} dot>
                      {!p.available ? "unavailable" : p.active_jobs >= p.max_jobs ? "full" : "ready"}
                    </Badge>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      ) : (
        <EmptyState icon={Truck}>No providers loaded.</EmptyState>
      )}
    </Panel>
  );
}
