import type { Metadata } from "next";

import { DashboardLoader } from "@/components/dashboard/dashboard-loader";

export const metadata: Metadata = { title: "Operations dashboard" };

export default function DashboardPage() {
  return <DashboardLoader />;
}
