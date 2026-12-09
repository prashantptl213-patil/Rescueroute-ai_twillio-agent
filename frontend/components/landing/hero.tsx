import { ArrowRight, AudioLines, LayoutDashboard, ShieldCheck, Zap } from "lucide-react";
import Link from "next/link";

import { buttonStyles } from "@/components/ui/primitives";

const HIGHLIGHTS = [
  { icon: AudioLines, text: "Speech-to-speech, interruptible" },
  { icon: ShieldCheck, text: "Server-enforced consent" },
  { icon: Zap, text: "Real tools, real maps" },
];

export function Hero() {
  return (
    <section className="relative overflow-hidden">
      <div className="bg-grid pointer-events-none absolute inset-0 [mask-image:radial-gradient(ellipse_at_top,black_30%,transparent_70%)]" />
      <div className="pointer-events-none absolute left-1/2 top-[-12rem] h-[34rem] w-[60rem] -translate-x-1/2 rounded-full bg-brand-500/20 blur-[120px]" />
      <div className="pointer-events-none absolute right-[-10rem] top-40 h-72 w-72 rounded-full bg-sky-400/10 blur-3xl animate-float" />

      <div className="relative mx-auto max-w-7xl px-5 pb-20 pt-20 sm:px-8 sm:pt-28">
        <div className="mx-auto max-w-4xl text-center">
          <p className="mx-auto inline-flex animate-fade-up items-center gap-2 rounded-full border border-shade/10 bg-shade/5 px-4 py-1.5 text-xs font-medium text-ink-300">
            <span className="h-1.5 w-1.5 rounded-full bg-signal-400 shadow-[0_0_10px_rgba(52,211,153,0.9)]" />
            Gemini Live · Twilio Media Streams · FastAPI · Next.js
          </p>
          <h1
            className="mt-7 animate-fade-up text-4xl font-semibold leading-[1.05] tracking-tight text-ink-50 sm:text-6xl lg:text-7xl"
            style={{ animationDelay: "80ms" }}
          >
            The AI dispatcher that <span className="text-gradient">answers every breakdown call.</span>
          </h1>
          <p
            className="mx-auto mt-6 max-w-2xl animate-fade-up text-lg leading-relaxed text-ink-300"
            style={{ animationDelay: "160ms" }}
          >
            RescueRoute is a real-time voice agent for roadside assistance. It checks the caller is safe, understands
            the problem, pins the location on a real map, matches and ranks providers, quotes a price and arrival time,
            and books — only after the caller says yes.
          </p>
          <div
            className="mt-10 flex animate-fade-up flex-col items-center justify-center gap-3 sm:flex-row"
            style={{ animationDelay: "240ms" }}
          >
            <Link href="#demo" className={`${buttonStyles.primary} px-7 py-3 text-base`}>
              Talk to the agent <ArrowRight className="h-4 w-4" aria-hidden />
            </Link>
            <Link href="/dashboard" className={`${buttonStyles.secondary} px-7 py-3 text-base`}>
              <LayoutDashboard className="h-4 w-4" aria-hidden /> Operations dashboard
            </Link>
          </div>
          <ul
            className="mt-10 flex animate-fade-up flex-wrap items-center justify-center gap-x-8 gap-y-3 text-sm text-ink-400"
            style={{ animationDelay: "320ms" }}
          >
            {HIGHLIGHTS.map(({ icon: Icon, text }) => (
              <li key={text} className="flex items-center gap-2">
                <Icon className="h-4 w-4 text-brand-600" aria-hidden /> {text}
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
}
