"use client";

import dynamic from "next/dynamic";

// The dashboard reads browser storage and opens live streams: render it in the browser only.
export const DashboardLoader = dynamic(
  () => import("@/components/dashboard/dashboard-app").then((m) => m.DashboardApp),
  {
    ssr: false,
    loading: () => (
      <div className="grid min-h-screen place-items-center text-sm text-ink-400">Loading dashboard…</div>
    ),
  },
);
