import { SystemStatus } from "@/components/system-status";

export default function Home() {
  return (
    <main className="mx-auto w-full max-w-2xl px-6 py-12">
      <p className="text-sm font-medium text-orange-600">Phase 0 · Foundation</p>
      <h1 className="mt-1 text-3xl font-semibold tracking-tight">RescueRoute AI</h1>
      <p className="mt-2 text-zinc-600 dark:text-zinc-400">One phone call. Real assistance. No waiting on hold.</p>
      <p className="mt-4 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950/40 dark:text-amber-200">
        Hackathon demo. Service providers, prices and dispatch are simulated.
      </p>
      <div className="mt-8">
        <SystemStatus />
      </div>
    </main>
  );
}
