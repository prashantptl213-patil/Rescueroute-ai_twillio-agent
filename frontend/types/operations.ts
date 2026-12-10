/** Shapes returned by the operator API (backend/app/api/dashboard.py and bookings.py). */

export type ListResponse<T> = { items: T[]; count: number };
export type Counts = Record<string, number>;

export type Call = {
  call_sid: string;
  caller: string;
  direction: string | null;
  status: string | null;
  stage: string | null;
  started_at: string | null;
  ended_at: string | null;
  end_reason: string | null;
  active: boolean;
};
export type TranscriptEntry = { role: string; text: string; at: string | null };
export type CheckResult = "yes" | "no" | "not_applicable";

export type CallReview = {
  summary: string;
  outcome: string;
  sentiment: "positive" | "neutral" | "frustrated" | "distressed";
  quality_score: number;
  caller_need: string | null;
  sentiment_reason: string | null;
  checks: Record<string, CheckResult>;
  issues: string[];
  follow_up: string | null;
  provider: string;
  model: string;
  reviewed_at: string | null;
};

export type CallDetail = Call & { transcript: TranscriptEntry[]; review: CallReview | null };

export type Booking = {
  reference: string;
  status: string;
  service: string;
  provider_name: string;
  price: number;
  currency: string;
  eta_minutes: number;
  caller: string;
  created_at: string;
  simulated: boolean;
};
export type BookingDetail = Booking & {
  allowed_next: string[];
  history: { from: string | null; to: string; by: string; note: string | null; at: string }[];
};

export type Notification = {
  id: string;
  kind: string;
  status: string;
  recipient: string;
  error_code: string | null;
  call_sid: string | null;
  booking_reference: string | null;
  created_at: string;
  updated_at: string;
};

export type Handoff = { call_sid: string | null; summary: string | null; created_at: string };

export type MapProvider = {
  code: string;
  name: string;
  latitude: number;
  longitude: number;
  available: boolean;
  active_jobs: number;
  max_jobs: number;
};
export type Provider = MapProvider & {
  rating: number;
  service_radius_km: number;
  services: string[];
  simulated: boolean;
};
export type MapJob = {
  reference: string;
  status: string;
  service: string;
  eta_minutes: number;
  breakdown: { latitude: number; longitude: number } | null;
  provider: { code: string; name: string; latitude: number; longitude: number };
};

export type Analytics = {
  calls: {
    total: number;
    by_status: Counts;
    by_end_reason: Counts;
    average_duration_seconds: number | null;
    booking_conversion: number | null;
  };
  bookings: {
    total: number;
    by_status: Counts;
    by_service: Counts;
    average_eta_minutes: number | null;
    average_price: number | null;
  };
  notifications: { by_status: Counts };
  handoffs: number;
  voice: {
    calls_measured: number;
    response_latency_median_ms: number | null;
    response_latency_p95_ms: number | null;
    first_audio_ms: number | null;
    interruptions_per_call: number | null;
    interruption_clear_ms: number | null;
    gemini_connect_ms: number | null;
  };
  reviews: { reviewed: number; average_quality: number | null; by_sentiment: Counts; by_outcome: Counts };
  tools: { tool: string; calls: number; failures: number; average_ms: number }[];
  providers: { total: number; available: number };
};

export type DashboardEvent = { type: string; ts: number; [key: string]: unknown };

export type ConnectionState = "disconnected" | "connecting" | "live" | "reconnecting";

export type AIStatus = {
  provider: string | null;
  model: string | null;
  copilot: boolean;
  call_review: boolean;
  setting: string;
};

export type CopilotStep = {
  tool: string;
  input: Record<string, unknown>;
  status: "ok" | "error" | "approved" | "rejected" | "awaiting_approval";
  summary: string;
};

export type CopilotResponse = {
  conversation_id: string;
  reply: string;
  error: string | null;
  steps: CopilotStep[];
  pending_action: { id: string; tool: string; input: Record<string, unknown>; description: string } | null;
  provider: string;
  model: string;
};
