import { Bot, Mic } from "lucide-react";

import type { CallPhase } from "@/lib/web-call/client";
import { cn } from "@/lib/utils";

/** An orb that breathes with the conversation: orange when the agent speaks, green when the caller does. */
export function VoiceOrb({ phase, levels }: { phase: CallPhase; levels: { caller: number; agent: number } }) {
  const live = phase === "live";
  const agent = Math.min(1, levels.agent * 9);
  const caller = Math.min(1, levels.caller * 9);
  const speaker = agent > caller ? "agent" : caller > 0.08 ? "caller" : "idle";
  const energy = Math.max(agent, caller);

  return (
    <div className="relative grid h-64 w-64 place-items-center sm:h-72 sm:w-72">
      {/* Halo rings */}
      {live && (
        <>
          <span className="absolute inset-6 rounded-full border border-brand-500/30 animate-pulse-ring" />
          <span
            className="absolute inset-6 rounded-full border border-brand-500/20 animate-pulse-ring"
            style={{ animationDelay: "1.2s" }}
          />
        </>
      )}
      <div
        className={cn(
          "absolute inset-10 rounded-full blur-2xl transition-colors duration-500",
          speaker === "caller" ? "bg-signal-500/35" : live ? "bg-brand-500/35" : "bg-white/5",
        )}
        style={{ transform: `scale(${1 + energy * 0.35})`, transition: "transform 90ms linear, background-color 400ms" }}
      />
      {/* Core */}
      <div
        className={cn(
          "relative grid h-40 w-40 place-items-center rounded-full ring-1 transition-all duration-300 sm:h-44 sm:w-44",
          live
            ? "bg-gradient-to-br from-ink-700 via-ink-850 to-ink-950 ring-white/15 shadow-[0_0_80px_-10px_rgba(255,106,31,0.55)]"
            : "bg-ink-900 ring-white/10",
        )}
        style={{ transform: `scale(${1 + energy * 0.08})`, transition: "transform 90ms linear" }}
      >
        <div className="absolute inset-0 rounded-full bg-[conic-gradient(from_0deg,transparent,rgba(255,138,76,0.35),transparent_40%)] opacity-70 animate-spin-slow" />
        <div className="absolute inset-[3px] rounded-full bg-ink-900/95" />
        <div className="relative flex flex-col items-center gap-2">
          {speaker === "caller" ? (
            <Mic className="h-9 w-9 text-signal-400" aria-hidden />
          ) : (
            <Bot className={cn("h-9 w-9", live ? "text-brand-300" : "text-ink-400")} aria-hidden />
          )}
          {/* Equaliser bars */}
          <div className="flex h-6 items-end gap-1" aria-hidden>
            {[0.6, 1, 0.75, 0.9, 0.5].map((weight, i) => (
              <span
                key={i}
                className={cn("w-1 rounded-full", speaker === "caller" ? "bg-signal-400" : "bg-brand-400")}
                style={{
                  height: `${Math.max(3, Math.round(24 * energy * weight + (live ? 3 : 0)))}px`,
                  transition: "height 80ms linear",
                }}
              />
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
