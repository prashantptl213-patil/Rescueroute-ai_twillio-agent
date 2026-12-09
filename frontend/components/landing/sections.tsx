import {
  Activity,
  AudioLines,
  BrainCircuit,
  Database,
  Gauge,
  Layers,
  Lock,
  MapPin,
  MessageSquare,
  Phone,
  Route,
  ShieldCheck,
  Siren,
  Wrench,
} from "lucide-react";
import type { ReactNode } from "react";

import { WebCallPanel } from "@/components/web-call/web-call-panel";

function SectionHeading({ eyebrow, title, children }: { eyebrow: string; title: ReactNode; children?: ReactNode }) {
  return (
    <div className="mx-auto max-w-3xl text-center">
      <p className="text-xs font-semibold uppercase tracking-[0.2em] text-brand-600">{eyebrow}</p>
      <h2 className="mt-3 text-3xl font-semibold tracking-tight text-ink-50 sm:text-4xl">{title}</h2>
      {children && <p className="mt-4 text-base leading-relaxed text-ink-300">{children}</p>}
    </div>
  );
}

export function DemoSection() {
  return (
    <section id="demo" className="relative scroll-mt-20 px-5 py-20 sm:px-8">
      <div className="mx-auto max-w-7xl">
        <SectionHeading eyebrow="Live demo" title="Call it from your browser">
          Press start, allow the microphone and describe a breakdown. You talk to the same agent that answers the phone
          line — same model, same tools, same safety rules — and watch it work in real time.
        </SectionHeading>
        <div className="mt-12">
          <WebCallPanel />
        </div>
      </div>
    </section>
  );
}

const STEPS = [
  {
    icon: Phone,
    title: "A driver calls",
    text: "By phone through Twilio, or from the browser. Audio streams both ways in 20 ms frames.",
  },
  {
    icon: AudioLines,
    title: "Gemini Live listens and speaks",
    text: "A speech-to-speech model hears interruptions directly; playback stops the moment the caller talks.",
  },
  {
    icon: Wrench,
    title: "Tools do the real work",
    text: "Safety triage, geocoding, road routing, provider ranking, quotes and bookings — validated on the server.",
  },
  {
    icon: Activity,
    title: "Operators see everything",
    text: "Transcripts, tool calls, bookings and the simulated dispatch stream live to the dashboard.",
  },
];

export function HowItWorks() {
  return (
    <section id="how-it-works" className="scroll-mt-20 px-5 py-20 sm:px-8">
      <div className="mx-auto max-w-7xl">
        <SectionHeading eyebrow="How it works" title="From “my car won’t start” to a booked job" />
        <ol className="mt-14 grid gap-4 md:grid-cols-2 lg:grid-cols-4">
          {STEPS.map(({ icon: Icon, title, text }, index) => (
            <li key={title} className="glass group relative rounded-2xl p-6 transition hover:-translate-y-1 hover:ring-1 hover:ring-brand-500/30">
              <span className="font-mono text-xs text-ink-400">0{index + 1}</span>
              <span className="mt-4 grid h-11 w-11 place-items-center rounded-xl bg-brand-500/10 ring-1 ring-brand-500/25">
                <Icon className="h-5 w-5 text-brand-600" aria-hidden />
              </span>
              <h3 className="mt-5 font-semibold text-ink-50">{title}</h3>
              <p className="mt-2 text-sm leading-relaxed text-ink-300">{text}</p>
            </li>
          ))}
        </ol>
      </div>
    </section>
  );
}

const FEATURES = [
  {
    icon: Gauge,
    title: "Low-latency voice pipeline",
    text: "μ-law 8 kHz ↔ PCM 16/24 kHz resampling, paced playback with marks, and barge-in that clears queued audio.",
  },
  {
    icon: ShieldCheck,
    title: "Rules the model cannot break",
    text: "No quote before a confirmed location, no booking without the caller’s explicit yes — enforced by the tool layer, not the prompt.",
  },
  {
    icon: Siren,
    title: "Safety first",
    text: "Danger signals (traffic, injuries, fire) stop the workflow and the agent tells the caller to call 911.",
  },
  {
    icon: MapPin,
    title: "Real location intelligence",
    text: "OpenStreetMap geocoding with confirmation, GPS sharing links, service-area checks and OSRM road ETAs.",
  },
  {
    icon: Route,
    title: "Explainable provider ranking",
    text: "Eligibility by service, hours, capacity and radius; weighted scoring on ETA, distance, rating and price.",
  },
  {
    icon: Database,
    title: "Transactional bookings",
    text: "PostgreSQL row locks, idempotency keys and a validated status lifecycle — no double bookings under concurrency.",
  },
  {
    icon: MessageSquare,
    title: "SMS and human handoff",
    text: "Consent-based text confirmations with delivery tracking, and warm transfer to a human with a spoken summary.",
  },
  {
    icon: Lock,
    title: "Production hardening",
    text: "Twilio signature checks, token auth with throttling, rate limits, daily cost budgets, data retention, masked numbers.",
  },
  {
    icon: BrainCircuit,
    title: "Measured, not assumed",
    text: "A 123-scenario evaluation against the real model: corrections, noise, prompt injection, tool failures and more.",
  },
];

export function Engineering() {
  return (
    <section id="engineering" className="scroll-mt-20 px-5 py-20 sm:px-8">
      <div className="mx-auto max-w-7xl">
        <SectionHeading eyebrow="Engineering" title="Built like a production system">
          Every capability below is implemented, tested and documented in the repository.
        </SectionHeading>
        <div className="mt-14 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {FEATURES.map(({ icon: Icon, title, text }) => (
            <article key={title} className="glass rounded-2xl p-6 transition hover:ring-1 hover:ring-shade/15">
              <Icon className="h-5 w-5 text-brand-600" aria-hidden />
              <h3 className="mt-4 font-semibold text-ink-50">{title}</h3>
              <p className="mt-2 text-sm leading-relaxed text-ink-300">{text}</p>
            </article>
          ))}
        </div>
      </div>
    </section>
  );
}

const LAYERS = [
  { label: "Channels", items: ["Phone · Twilio Voice", "Browser · Web Audio"] },
  { label: "Realtime", items: ["FastAPI WebSockets", "Audio bridge & turn-taking", "Gemini Live API"] },
  { label: "Agent", items: ["Workflow state machine", "Tool runner & validation", "Safety & consent rules"] },
  { label: "Services", items: ["Geocoding · Nominatim", "Routing · OSRM", "Matching · Quotes · Dispatch", "SMS · Handoff"] },
  { label: "Data", items: ["PostgreSQL", "Redis (state, events, limits)"] },
  { label: "Operations", items: ["Next.js dashboard", "Server-Sent Events", "Analytics & latency metrics"] },
];

export function Architecture() {
  return (
    <section className="px-5 py-20 sm:px-8">
      <div className="mx-auto max-w-7xl">
        <SectionHeading eyebrow="Architecture" title="One agent, two channels, clean layers" />
        <div className="glass mt-14 rounded-3xl p-6 sm:p-8">
          <div className="grid gap-3 lg:grid-cols-6">
            {LAYERS.map((layer, index) => (
              <div key={layer.label} className="relative">
                <p className="mb-3 flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-ink-400">
                  <Layers className="h-3.5 w-3.5 text-brand-600" aria-hidden /> {layer.label}
                </p>
                <ul className="space-y-2">
                  {layer.items.map((item) => (
                    <li key={item} className="rounded-xl border border-shade/12 bg-ink-900/70 px-3 py-2.5 text-sm text-ink-200">
                      {item}
                    </li>
                  ))}
                </ul>
                {index < LAYERS.length - 1 && (
                  <span className="absolute -right-2 top-1/2 hidden h-px w-4 bg-gradient-to-r from-brand-500/60 to-transparent lg:block" />
                )}
              </div>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}

const STACK = [
  "Python 3.12",
  "FastAPI",
  "Gemini Live API",
  "Twilio Media Streams",
  "PostgreSQL",
  "SQLAlchemy · Alembic",
  "Redis",
  "Next.js 16",
  "React 19",
  "TypeScript",
  "Tailwind CSS 4",
  "Web Audio · AudioWorklet",
  "Leaflet · OpenStreetMap",
  "Docker Compose",
  "GitHub Actions",
  "pytest",
];

export function TechStack() {
  return (
    <section className="px-5 pb-20 sm:px-8">
      <div className="mx-auto max-w-5xl text-center">
        <p className="text-xs font-semibold uppercase tracking-[0.2em] text-ink-400">Tech stack</p>
        <ul className="mt-6 flex flex-wrap justify-center gap-2">
          {STACK.map((item) => (
            <li key={item} className="rounded-full border border-shade/12 bg-shade/[0.03] px-4 py-1.5 text-sm text-ink-300">
              {item}
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}

export { SectionHeading };
