"use client";

import { CircleAlert, Server, Settings2 } from "lucide-react";
import { useEffect, useState } from "react";

import { Badge, Panel } from "@/components/ui/primitives";
import { API_BASE_URL } from "@/lib/config";
import type { LivenessResponse, ReadinessResponse } from "@/types/health";

const POLL_MS = 5000;

const FEATURE_LABELS: Record<string, string> = { ai: "AI copilot & call reviews" };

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

export function SystemPanel() {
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
    void refresh();
    const timer = window.setInterval(() => void refresh(), POLL_MS);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, []);

  if (state.kind === "loading") return <p className="text-sm text-ink-400">Checking backend…</p>;
  if (state.kind === "unreachable") {
    return (
      <div role="alert" className="glass flex items-start gap-3 rounded-2xl p-5 text-sm text-alert-600">
        <CircleAlert className="mt-0.5 h-4 w-4 shrink-0" />
        <div>
          <p className="font-medium">Backend unreachable at {API_BASE_URL}</p>
          <p className="mt-1 text-ink-300">{state.message}. Start it with docker compose up -d.</p>
        </div>
      </div>
    );
  }

  const { live, ready } = state;
  return (
    <div className="grid gap-5 lg:grid-cols-2">
      <Panel
        title="Backend"
        icon={Server}
        actions={<Badge tone={ready.status === "ready" ? "positive" : "negative"} dot>{ready.status === "ready" ? "Ready" : "Not ready"}</Badge>}
      >
        <p className="px-5 pt-4 text-sm text-ink-400">
          {live.service} v{live.version} · {live.environment}
          {live.demo_mode && " · simulated providers"}
        </p>
        <ul className="divide-y divide-shade/10 px-5 py-2 text-sm">
          {Object.entries(ready.checks).map(([name, check]) => (
            <li key={name} className="flex items-center justify-between py-3">
              <span className="capitalize text-ink-200">{name}</span>
              <span className="flex items-center gap-3">
                {check.latency_ms !== undefined && <span className="font-mono text-xs text-ink-400">{check.latency_ms} ms</span>}
                <Badge tone={check.status === "up" ? "positive" : "negative"} dot>
                  {check.status === "up" ? "Up" : (check.error ?? "Down")}
                </Badge>
              </span>
            </li>
          ))}
        </ul>
      </Panel>
      <Panel title="Features" icon={Settings2}>
        <ul className="divide-y divide-shade/10 px-5 py-2 text-sm">
          {Object.entries(ready.features).map(([name, feature]) => (
            <li key={name} className="flex items-center justify-between gap-4 py-3">
              <span className="capitalize text-ink-200">{FEATURE_LABELS[name] ?? name}</span>
              {!feature.enabled ? (
                <Badge>Disabled</Badge>
              ) : feature.configured ? (
                <Badge tone="positive" dot>Configured</Badge>
              ) : (
                <span className="text-right text-xs text-amber-700">Missing {feature.missing.join(", ")}</span>
              )}
            </li>
          ))}
        </ul>
      </Panel>
    </div>
  );
}
