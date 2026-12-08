"use client";

// Leaflet reads `window` when imported: load this module with next/dynamic and `ssr: false`.
import "leaflet/dist/leaflet.css";

import { Fragment, useEffect } from "react";
import { CircleMarker, MapContainer, Polyline, Popup, TileLayer, Tooltip, useMap } from "react-leaflet";

export type MapProvider = {
  code: string;
  name: string;
  latitude: number;
  longitude: number;
  available: boolean;
  active_jobs: number;
  max_jobs: number;
};
export type MapJob = {
  reference: string;
  status: string;
  service: string;
  eta_minutes: number;
  breakdown: { latitude: number; longitude: number } | null;
  provider: { code: string; name: string; latitude: number; longitude: number };
};

const BREAKDOWN = "#dc2626";
const ASSIGNED = "#ea580c";
const IDLE = "#71717a";

// Fit the viewport to the active jobs whenever the set of jobs changes (all providers when there are none).
function FitToJobs({ points, signature }: { points: [number, number][]; signature: string }) {
  const map = useMap();
  useEffect(() => {
    if (points.length) map.fitBounds(points, { padding: [40, 40], maxZoom: 12 });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- refit only when the job set changes, not on every refresh
  }, [map, signature]);
  return null;
}

export default function LiveMap({
  providers,
  jobs,
  center,
}: {
  providers: MapProvider[];
  jobs: MapJob[];
  center: [number, number];
}) {
  const busy = new Set(jobs.map((job) => job.provider.code));
  const jobPoints = jobs.flatMap((job) => [
    [job.provider.latitude, job.provider.longitude] as [number, number],
    ...(job.breakdown ? [[job.breakdown.latitude, job.breakdown.longitude] as [number, number]] : []),
  ]);
  const points = jobPoints.length
    ? jobPoints
    : providers.map((p) => [p.latitude, p.longitude] as [number, number]);
  const signature = jobs.length ? jobs.map((job) => job.reference).join(",") : `providers:${providers.length}`;
  return (
    <MapContainer center={center} zoom={9} scrollWheelZoom className="h-[32rem] w-full rounded-xl">
      <FitToJobs points={points} signature={signature} />
      <TileLayer
        attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
        url="https://tile.openstreetmap.org/{z}/{x}/{y}.png"
      />
      {providers
        .filter((provider) => !busy.has(provider.code))
        .map((provider) => (
          <CircleMarker
            key={provider.code}
            center={[provider.latitude, provider.longitude]}
            radius={4}
            pathOptions={{ color: IDLE, fillOpacity: provider.available ? 0.6 : 0.15, weight: 1 }}
          >
            <Tooltip>
              {provider.name} · {provider.active_jobs}/{provider.max_jobs} jobs
              {provider.available ? "" : " · unavailable"}
            </Tooltip>
          </CircleMarker>
        ))}
      {jobs.map((job) => {
        const from: [number, number] = [job.provider.latitude, job.provider.longitude];
        return (
          <Fragment key={job.reference}>
            <CircleMarker center={from} radius={7} pathOptions={{ color: ASSIGNED, fillOpacity: 0.9 }}>
              <Tooltip>
                {job.provider.name} → {job.reference} ({job.status.replaceAll("_", " ").toLowerCase()})
              </Tooltip>
            </CircleMarker>
            {job.breakdown && (
              <>
                <CircleMarker
                  center={[job.breakdown.latitude, job.breakdown.longitude]}
                  radius={8}
                  pathOptions={{ color: BREAKDOWN, fillOpacity: 0.9 }}
                >
                  <Tooltip>
                    {job.reference} · {job.service.replaceAll("_", " ")} · ETA {job.eta_minutes} min
                  </Tooltip>
                  <Popup>
                    <strong>{job.reference}</strong>
                    <br />
                    {job.service.replaceAll("_", " ")} · {job.status.replaceAll("_", " ").toLowerCase()}
                    <br />
                    {job.provider.name}, quoted ETA {job.eta_minutes} min
                    <br />
                    Confirmed location, shown to about 100 m
                  </Popup>
                </CircleMarker>
                <Polyline
                  positions={[from, [job.breakdown.latitude, job.breakdown.longitude]]}
                  pathOptions={{ color: ASSIGNED, dashArray: "6 6", weight: 2 }}
                />
              </>
            )}
          </Fragment>
        );
      })}
    </MapContainer>
  );
}
