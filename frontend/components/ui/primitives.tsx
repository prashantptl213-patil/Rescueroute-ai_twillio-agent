import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

const TONES = {
  positive: "bg-signal-500/12 text-signal-600 ring-signal-500/25",
  negative: "bg-alert-400/10 text-alert-600 ring-alert-400/25",
  warning: "bg-amber-400/10 text-amber-700 ring-amber-400/25",
  info: "bg-sky-400/10 text-sky-600 ring-sky-400/25",
  brand: "bg-brand-500/12 text-brand-600 ring-brand-500/30",
  neutral: "bg-shade/5 text-ink-300 ring-shade/10",
} as const;
export type Tone = keyof typeof TONES;

const POSITIVE = ["ready", "live", "delivered", "completed", "active", "up", "ok", "sent", "in-progress", "confirmed"];
const NEGATIVE = ["failed", "undelivered", "cancelled", "canceled", "down", "error", "busy", "no-answer"];
const INFO = ["assigned", "en_route", "arrived", "in_progress", "queued", "ringing"];

export function toneFor(value: string | null | undefined): Tone {
  const v = (value ?? "").toLowerCase();
  if (POSITIVE.includes(v)) return "positive";
  if (NEGATIVE.includes(v)) return "negative";
  if (INFO.includes(v)) return "info";
  return "neutral";
}

export function Badge({ children, tone = "neutral", dot = false }: { children: ReactNode; tone?: Tone; dot?: boolean }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium ring-1 ring-inset",
        TONES[tone],
      )}
    >
      {dot && <span className="h-1.5 w-1.5 rounded-full bg-current" />}
      {children}
    </span>
  );
}

export function StatusBadge({ value }: { value: string | null | undefined }) {
  return (
    <Badge tone={toneFor(value)} dot>
      {(value ?? "unknown").replaceAll("_", " ").toLowerCase()}
    </Badge>
  );
}

export function Panel({
  title,
  icon: Icon,
  actions,
  children,
  className,
  bodyClassName,
}: {
  title?: ReactNode;
  icon?: LucideIcon;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
}) {
  return (
    <section className={cn("glass overflow-hidden rounded-2xl", className)}>
      {title && (
        <header className="flex items-center justify-between gap-3 border-b border-shade/10 px-5 py-3.5">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-ink-50">
            {Icon && <Icon className="h-4 w-4 text-brand-600" aria-hidden />}
            {title}
          </h2>
          {actions}
        </header>
      )}
      <div className={bodyClassName}>{children}</div>
    </section>
  );
}

export function StatCard({
  label,
  value,
  hint,
  icon: Icon,
  accent = false,
}: {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  icon?: LucideIcon;
  accent?: boolean;
}) {
  return (
    <div className={cn("glass relative overflow-hidden rounded-2xl p-5", accent && "ring-1 ring-brand-500/30")}>
      {accent && (
        <div className="pointer-events-none absolute -right-10 -top-10 h-32 w-32 rounded-full bg-brand-500/20 blur-2xl" />
      )}
      <div className="flex items-start justify-between gap-3">
        <p className="text-xs font-medium uppercase tracking-wider text-ink-400">{label}</p>
        {Icon && <Icon className="h-4 w-4 text-ink-400" aria-hidden />}
      </div>
      <p className="mt-3 text-3xl font-semibold tracking-tight text-ink-50 tabular-nums">{value}</p>
      {hint && <p className="mt-1 text-xs text-ink-400">{hint}</p>}
    </div>
  );
}

export function EmptyState({ icon: Icon, children }: { icon?: LucideIcon; children: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-3 px-6 py-14 text-center text-sm text-ink-400">
      {Icon && (
        <span className="grid h-11 w-11 place-items-center rounded-xl bg-shade/5 ring-1 ring-shade/10">
          <Icon className="h-5 w-5" aria-hidden />
        </span>
      )}
      <p className="max-w-sm">{children}</p>
    </div>
  );
}

export const buttonStyles = {
  primary:
    "inline-flex items-center justify-center gap-2 rounded-xl bg-gradient-to-b from-brand-400 to-brand-600 px-5 py-2.5 " +
    "text-sm font-semibold text-white shadow-[0_10px_30px_-10px_rgba(255,106,31,0.7)] transition hover:brightness-110 " +
    "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-400 disabled:opacity-50",
  secondary:
    "inline-flex items-center justify-center gap-2 rounded-xl border border-shade/10 bg-shade/5 px-5 py-2.5 text-sm " +
    "font-semibold text-ink-50 transition hover:bg-shade/10 focus-visible:outline-2 focus-visible:outline-offset-2 " +
    "focus-visible:outline-shade/40 disabled:opacity-50",
  ghost:
    "inline-flex items-center justify-center gap-2 rounded-lg px-3 py-2 text-sm font-medium text-ink-300 transition " +
    "hover:bg-shade/5 hover:text-ink-50 disabled:opacity-50",
  danger:
    "inline-flex items-center justify-center gap-2 rounded-xl bg-alert-400/90 px-5 py-2.5 text-sm font-semibold " +
    "text-white transition hover:bg-alert-400 disabled:opacity-50",
};

export const inputStyles =
  "w-full rounded-xl border border-shade/10 bg-ink-900/80 px-3.5 py-2.5 text-sm text-ink-50 placeholder:text-ink-400 " +
  "outline-none transition focus:border-brand-500/60 focus:ring-2 focus:ring-brand-500/20";
