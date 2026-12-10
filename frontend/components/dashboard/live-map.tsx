"use client";

// Leaflet reads `window` when imported: load this module with next/dynamic and `ssr: false`.
import "leaflet/dist/leaflet.css";

import { Fragment, useEffect } from "react";
import { CircleMarker, MapContainer, Polyline, Popup, TileLayer, Tooltip, useMap } from "react-leaflet";

import type { MapJob, MapProvider } from "@/types/operations";

const BREAKDOWN = "#dc2626";
const ASSIGNED = "#ea580c";
const IDLE = "#475569";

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
  className = "h-[34rem]",
}: {
  providers: MapProvider[];
  jobs: MapJob[];
  center: [number, number];
  className?: string;
}) {
  const busy = new Set(jobs.map((job) => job.provider.code));
  const jobPoints = jobs.flatMap((job) => [
    [job.provider.latitude, job.provider.longitude] as [number, number],
    ...(job.breakdown ? [[job.breakdown.latitude, job.breakdown.longitude] as [number, number]] : []),
  ]);
  const points = jobPoints.length ? jobPoints : providers.map((p) => [p.latitude, p.longitude] as [number, number]);
  const signature = jobs.length ? jobs.map((job) => job.reference).join(",") : `providers:${providers.length}`;
  return (
    <MapContainer center={center} zoom={9} scrollWheelZoom className={`${className} w-full rounded-xl`}>
      <FitToJobs points={points} signature={signature} />
      <TileLayer
        attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
        url="https://tile.openstreetmap.org/{z}/{x}/{y}.png"
        // The OSM tile usage policy requires a Referer; without one the servers return "Access blocked" tiles.
        referrerPolicy="strict-origin-when-cross-origin"
        maxZoom={19}
      />
      {providers
        .filter((provider) => !busy.has(provider.code))
        .map((provider) => (
          <CircleMarker
            key={provider.code}
            center={[provider.latitude, provider.longitude]}
            radius={4}
            pathOptions={{ color: IDLE, fillColor: IDLE, fillOpacity: provider.available ? 0.7 : 0.15, weight: 1 }}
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
            <CircleMarker center={from} radius={7} pathOptions={{ color: ASSIGNED, fillColor: ASSIGNED, fillOpacity: 0.9 }}>
              <Tooltip>
                {job.provider.name} → {job.reference} ({job.status.replaceAll("_", " ").toLowerCase()})
              </Tooltip>
            </CircleMarker>
            {job.breakdown && (
              <>
                <CircleMarker
                  center={[job.breakdown.latitude, job.breakdown.longitude]}
                  radius={8}
                  pathOptions={{ color: BREAKDOWN, fillColor: BREAKDOWN, fillOpacity: 0.9 }}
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
