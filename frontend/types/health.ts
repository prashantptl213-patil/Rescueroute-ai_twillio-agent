export type DependencyCheck = {
  status: "up" | "down";
  latency_ms?: number;
  error?: string;
};

export type FeatureStatus = {
  enabled: boolean;
  configured: boolean;
  missing: string[];
};

export type LivenessResponse = {
  status: "ok";
  service: string;
  version: string;
  environment: string;
  demo_mode: boolean;
};

export type ReadinessResponse = {
  status: "ready" | "not_ready";
  checks: Record<string, DependencyCheck>;
  features: Record<string, FeatureStatus>;
};
