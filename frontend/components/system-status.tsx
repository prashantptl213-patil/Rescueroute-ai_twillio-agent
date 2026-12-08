"use client";

import { useEffect, useState } from "react";

import { API_BASE_URL } from "@/lib/config";
import type { LivenessResponse, ReadinessResponse } from "@/types/health";

const POLL_MS = 5000;

type State =
  | { kind: "loading" }
  | { kind: "unreachable"; message: string }
  | { kind: "loaded"; live: LivenessResponse; ready: ReadinessResponse };

async function fetchJson<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, { signal, cache: "no-store" });
  // /health/ready answers 503 with a valid body when a dependency is down.
  if (!response.ok && response.status !== 503) throw new Error(`HTTP ${response.status} from ${path}`);
  return (await response.json()) as T;
}

function Badge({ ok, label }: { ok: boolean; label: string }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium ${
        ok
          ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300"
          : "bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-300"
      }`}
    >
      <span aria-hidden className={`h-1.5 w-1.5 rounded-full ${ok ? "bg-emerald-500" : "bg-red-500"}`} />
      {label}
    </span>
  );
}

export function SystemStatus() {
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    const controller = new AbortController();

    async function refresh() {
      try {
        const [live, ready] = await Promise.all([
          fetchJson<LivenessResponse>("/health", controller.signal),
          fetchJson<ReadinessResponse>("/health/ready", controller.signal),
        ]);
        setState({ kind: "loaded", live, ready });
      } catch (error) {
        if (controller.signal.aborted) return;
        setState({ kind: "unreachable", message: error instanceof Error ? error.message : "Unknown error" });
      }
    }

    refresh();
    const timer = setInterval(refresh, POLL_MS);
    return () => {
      controller.abort();
      clearInterval(timer);
    };
  }, []);

  if (state.kind === "loading") {
    return <p className="text-sm text-zinc-500" role="status">Checking backend…</p>;
  }

  if (state.kind === "unreachable") {
    return (
      <div role="alert" className="rounded-lg border border-red-300 bg-red-50 p-4 text-sm text-red-800 dark:border-red-800 dark:bg-red-950/40 dark:text-red-300">
        <p className="font-medium">Backend unreachable at {API_BASE_URL}</p>
        <p className="mt-1">{state.message}. Start it with <code>docker compose up -d</code> or uvicorn.</p>
      </div>
    );
  }

  const { live, ready } = state;
  return (
    <div className="space-y-6">
      <section aria-labelledby="deps" className="rounded-lg border border-zinc-200 p-4 dark:border-zinc-800">
        <div className="flex items-center justify-between">
          <h2 id="deps" className="font-semibold">Backend</h2>
          <Badge ok={ready.status === "ready"} label={ready.status === "ready" ? "Ready" : "Not ready"} />
        </div>
        <p className="mt-1 text-sm text-zinc-500">
          {live.service} v{live.version} · {live.environment}
          {live.demo_mode && " · demo mode (simulated providers)"}
        </p>
        <ul className="mt-3 divide-y divide-zinc-100 text-sm dark:divide-zinc-800">
          {Object.entries(ready.checks).map(([name, check]) => (
            <li key={name} className="flex items-center justify-between py-2">
              <span className="capitalize">{name}</span>
              <span className="flex items-center gap-3">
                {check.latency_ms !== undefined && <span className="text-zinc-500">{check.latency_ms} ms</span>}
                <Badge ok={check.status === "up"} label={check.status === "up" ? "Up" : check.error ?? "Down"} />
              </span>
            </li>
          ))}
        </ul>
      </section>

      <section aria-labelledby="features" className="rounded-lg border border-zinc-200 p-4 dark:border-zinc-800">
        <h2 id="features" className="font-semibold">Configuration</h2>
        <ul className="mt-3 divide-y divide-zinc-100 text-sm dark:divide-zinc-800">
          {Object.entries(ready.features).map(([name, feature]) => (
            <li key={name} className="flex items-center justify-between py-2">
              <span className="capitalize">{name}</span>
              {!feature.enabled ? (
                <span className="text-zinc-500">Disabled</span>
              ) : feature.configured ? (
                <Badge ok label="Configured" />
              ) : (
                <span className="text-right text-amber-700 dark:text-amber-400">Missing {feature.missing.join(", ")}</span>
              )}
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
