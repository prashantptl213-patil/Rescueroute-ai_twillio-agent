"use client";

import {
  Bot,
  Check,
  CircleAlert,
  LoaderCircle,
  Search,
  SendHorizontal,
  ShieldCheck,
  Sparkles,
  SquarePen,
  User,
  Wrench,
  X,
} from "lucide-react";
import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";

import { Badge, EmptyState, Panel, buttonStyles, inputStyles } from "@/components/ui/primitives";
import type { Operations } from "@/hooks/use-operations";
import { api, errorMessage } from "@/lib/api";
import { cn, humanize } from "@/lib/utils";
import type { AIStatus, CopilotResponse, CopilotStep } from "@/types/operations";

const SUGGESTIONS = [
  "Which bookings are still waiting for a truck?",
  "Summarise today's calls and how they ended.",
  "Which providers have free capacity right now?",
  "Were any callers frustrated or distressed today?",
];

type Message =
  | { id: number; role: "operator"; text: string }
  | { id: number; role: "copilot"; text: string; steps: CopilotStep[]; error: string | null };

type NewMessage = Message extends infer M ? (M extends Message ? Omit<M, "id"> : never) : never;

type Pending = NonNullable<CopilotResponse["pending_action"]>;

// --------------------------------------------------------------------------- small markdown subset

/** Inline `code`, **bold** and *italic*, built as React elements (never as HTML). */
function inline(text: string): ReactNode[] {
  return text.split(/(`[^`]+`|\*\*[^*]+\*\*|\*[^*\s][^*]*\*)/g).map((part, index) => {
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code key={index} className="rounded bg-shade/[0.06] px-1 py-0.5 font-mono text-[0.85em] text-brand-700">
          {part.slice(1, -1)}
        </code>
      );
    }
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return (
        <strong key={index} className="font-semibold text-ink-50">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (/^\*[^*\s][^*]*\*$/.test(part)) return <em key={index}>{part.slice(1, -1)}</em>;
    return <Fragment key={index}>{part}</Fragment>;
  });
}

const BULLET = /^\s*([-*•]|\d+\.)\s+/;

/** Paragraphs, bullet lists (nested ones are flattened), rules and headings, read line by line. */
function RichText({ text }: { text: string }) {
  const blocks: ReactNode[] = [];
  let list: string[] = [];
  let paragraph: string[] = [];
  const flush = () => {
    if (paragraph.length) {
      blocks.push(
        <p key={blocks.length} className="whitespace-pre-wrap">
          {inline(paragraph.join("\n"))}
        </p>,
      );
      paragraph = [];
    }
    if (list.length) {
      blocks.push(
        <ul key={blocks.length} className="list-disc space-y-1 pl-4 marker:text-ink-400">
          {list.map((item, i) => (
            <li key={i}>{inline(item)}</li>
          ))}
        </ul>,
      );
      list = [];
    }
  };
  for (const raw of text.trim().split("\n")) {
    const line = raw.trimEnd();
    if (!line.trim() || /^\s*(-{3,}|\*{3,})\s*$/.test(line)) {
      flush();
    } else if (BULLET.test(line)) {
      if (paragraph.length) {
        const pending = list;
        list = [];
        flush();
        list = pending;
      }
      list.push(line.replace(BULLET, ""));
    } else if (/^#+\s+/.test(line)) {
      flush();
      blocks.push(
        <p key={blocks.length} className="font-semibold text-ink-50">
          {inline(line.replace(/^#+\s+/, ""))}
        </p>,
      );
    } else {
      if (list.length) flush();
      paragraph.push(line);
    }
  }
  flush();
  return <div className="space-y-2">{blocks}</div>;
}

// --------------------------------------------------------------------------- pieces

const STEP_STYLE: Record<CopilotStep["status"], string> = {
  ok: "bg-shade/[0.04] text-ink-300 ring-shade/10",
  error: "bg-alert-400/10 text-alert-600 ring-alert-400/25",
  approved: "bg-signal-500/10 text-signal-600 ring-signal-500/25",
  rejected: "bg-shade/[0.04] text-ink-400 ring-shade/10 line-through",
  awaiting_approval: "bg-amber-400/10 text-amber-800 ring-amber-400/30",
};

function StepChip({ step }: { step: CopilotStep }) {
  const Icon = step.tool === "update_booking_status" ? Wrench : Search;
  return (
    <li
      className={cn("inline-flex max-w-full items-center gap-1.5 rounded-lg px-2 py-1 text-[11px] ring-1", STEP_STYLE[step.status])}
      title={JSON.stringify(step.input)}
    >
      <Icon className="h-3 w-3 shrink-0" aria-hidden />
      <span className="font-mono">{step.tool}</span>
      {step.summary && <span className="truncate opacity-80">· {step.summary}</span>}
      {step.status !== "ok" && <span className="sr-only">({humanize(step.status)})</span>}
    </li>
  );
}

function ApprovalCard({ action, busy, onDecide }: { action: Pending; busy: boolean; onDecide: (approve: boolean) => void }) {
  const fields = Object.entries(action.input).filter(([, value]) => value !== null && value !== "");
  return (
    <div className="rounded-2xl bg-amber-400/[0.08] p-4 ring-1 ring-amber-400/30" role="group" aria-label="Approval needed">
      <p className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-amber-800">
        <ShieldCheck className="h-4 w-4" aria-hidden /> Approval needed
      </p>
      <p className="mt-2 text-sm font-medium text-ink-50">{action.description}</p>
      <dl className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-300">
        {fields.map(([key, value]) => (
          <div key={key} className="flex gap-1">
            <dt className="text-ink-400">{humanize(key)}:</dt>
            <dd className="font-mono">{String(value)}</dd>
          </div>
        ))}
      </dl>
      <div className="mt-4 flex gap-2">
        <button type="button" disabled={busy} onClick={() => onDecide(true)} className={cn(buttonStyles.primary, "px-4 py-2")}>
          {busy ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />} Approve
        </button>
        <button type="button" disabled={busy} onClick={() => onDecide(false)} className={cn(buttonStyles.secondary, "px-4 py-2")}>
          <X className="h-4 w-4" /> Reject
        </button>
      </div>
    </div>
  );
}

// --------------------------------------------------------------------------- panel

/** Chat with an AI agent that can look things up in the database and propose booking changes for approval. */
export function CopilotPanel({ ops }: { ops: Operations }) {
  const [status, setStatus] = useState<AIStatus | null>(null);
  const [statusError, setStatusError] = useState("");
  const [conversation, setConversation] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [pending, setPending] = useState<Pending | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const nextId = useRef(1);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api<AIStatus>("/api/ai/status", ops.token)
      .then(setStatus)
      .catch((reason) => setStatusError(errorMessage(reason, "AI status could not be loaded.")));
  }, [ops.token]);

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, pending, busy]);

  function add(message: NewMessage) {
    setMessages((current) => [...current, { ...message, id: nextId.current++ } as Message]);
  }

  function receive(response: CopilotResponse) {
    setConversation(response.conversation_id);
    setPending(response.pending_action);
    if (response.reply || response.error || response.steps.length) {
      add({ role: "copilot", text: response.reply, steps: response.steps, error: response.error });
    }
    if (response.steps.some((step) => step.status === "approved")) void ops.refresh().catch(() => undefined);
  }

  async function send(text: string) {
    const message = text.trim();
    if (!message || busy || pending) return;
    setDraft("");
    add({ role: "operator", text: message });
    setBusy(true);
    try {
      receive(
        await api<CopilotResponse>("/api/copilot/messages", ops.token, {
          method: "POST",
          body: JSON.stringify({ conversation_id: conversation, message }),
        }),
      );
    } catch (reason) {
      add({ role: "copilot", text: "", steps: [], error: errorMessage(reason, "The copilot could not answer.") });
    } finally {
      setBusy(false);
    }
  }

  async function decide(approve: boolean) {
    if (!pending || !conversation) return;
    setBusy(true);
    try {
      receive(
        await api<CopilotResponse>(`/api/copilot/actions/${encodeURIComponent(pending.id)}`, ops.token, {
          method: "POST",
          body: JSON.stringify({ conversation_id: conversation, approve }),
        }),
      );
    } catch (reason) {
      add({ role: "copilot", text: "", steps: [], error: errorMessage(reason, "The decision could not be sent.") });
      setPending(null);
    } finally {
      setBusy(false);
    }
  }

  function reset() {
    if (conversation) {
      void api(`/api/copilot/conversations/${encodeURIComponent(conversation)}`, ops.token, { method: "DELETE" }).catch(
        () => undefined,
      );
    }
    setConversation(null);
    setMessages([]);
    setPending(null);
    setDraft("");
  }

  if (statusError) {
    return (
      <EmptyState icon={CircleAlert}>
        {statusError}
      </EmptyState>
    );
  }
  if (!status) return <EmptyState icon={Sparkles}>Checking the AI configuration…</EmptyState>;
  if (!status.copilot) {
    return (
      <Panel title="Copilot" icon={Sparkles}>
        <div className="space-y-3 p-6 text-sm text-ink-300">
          <p className="font-medium text-ink-50">The copilot is not configured.</p>
          <p>
            Set <code className="font-mono text-brand-700">ANTHROPIC_API_KEY</code> (Claude) or{" "}
            <code className="font-mono text-brand-700">GOOGLE_API_KEY</code> (Gemini) in <code className="font-mono">.env</code>,
            keep <code className="font-mono">ENABLE_COPILOT=true</code>, and restart the backend.
          </p>
        </div>
      </Panel>
    );
  }

  return (
    <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_18rem]">
      <Panel
        title="Copilot"
        icon={Sparkles}
        actions={
          <span className="flex items-center gap-2">
            <Badge tone="brand">{status.model}</Badge>
            <button type="button" onClick={reset} className={buttonStyles.ghost} disabled={busy}>
              <SquarePen className="h-3.5 w-3.5" /> New chat
            </button>
          </span>
        }
        bodyClassName="flex h-[min(42rem,calc(100vh-13rem))] flex-col"
      >
        <div className="scroll-thin flex-1 space-y-4 overflow-y-auto p-5" aria-live="polite">
          {!messages.length && (
            <div className="mx-auto flex max-w-lg flex-col items-center pt-8 text-center">
              <span className="grid h-12 w-12 place-items-center rounded-2xl bg-brand-500/10 ring-1 ring-brand-500/25">
                <Sparkles className="h-5 w-5 text-brand-600" />
              </span>
              <p className="mt-4 text-base font-semibold text-ink-50">Ask about calls, bookings and providers</p>
              <p className="mt-1 text-sm text-ink-400">
                The copilot looks things up in the live database. It can propose booking changes, which run only after you approve them.
              </p>
              <div className="mt-6 grid w-full gap-2 sm:grid-cols-2">
                {SUGGESTIONS.map((suggestion) => (
                  <button
                    key={suggestion}
                    type="button"
                    onClick={() => void send(suggestion)}
                    className="rounded-xl bg-shade/[0.03] px-3.5 py-2.5 text-left text-sm text-ink-200 ring-1 ring-shade/10 transition hover:bg-brand-500/[0.06] hover:ring-brand-500/25"
                  >
                    {suggestion}
                  </button>
                ))}
              </div>
            </div>
          )}

          {messages.map((message) =>
            message.role === "operator" ? (
              <div key={message.id} className="flex flex-row-reverse gap-3">
                <span className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-sky-400/10 ring-1 ring-sky-400/25">
                  <User className="h-4 w-4 text-sky-600" />
                </span>
                <p className="max-w-[80%] whitespace-pre-wrap rounded-2xl rounded-tr-md bg-sky-400/[0.08] px-4 py-2.5 text-sm text-ink-200 ring-1 ring-sky-400/20">
                  {message.text}
                </p>
              </div>
            ) : (
              <div key={message.id} className="flex gap-3">
                <span className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-brand-500/10 ring-1 ring-brand-500/25">
                  <Bot className="h-4 w-4 text-brand-600" />
                </span>
                <div className="min-w-0 max-w-[85%] space-y-2">
                  {message.steps.length > 0 && (
                    <ul className="flex flex-wrap gap-1.5" aria-label="Tools used">
                      {message.steps.map((step, index) => (
                        <StepChip key={index} step={step} />
                      ))}
                    </ul>
                  )}
                  {message.text && (
                    <div className="rounded-2xl rounded-tl-md bg-shade/[0.04] px-4 py-2.5 text-sm leading-relaxed text-ink-200 ring-1 ring-shade/12">
                      <RichText text={message.text} />
                    </div>
                  )}
                  {message.error && (
                    <p role="alert" className="flex items-start gap-2 rounded-xl bg-alert-400/10 px-3.5 py-2.5 text-sm text-alert-600 ring-1 ring-alert-400/25">
                      <CircleAlert className="mt-0.5 h-4 w-4 shrink-0" /> {message.error}
                    </p>
                  )}
                </div>
              </div>
            ),
          )}

          {pending && (
            <div className="pl-11">
              <ApprovalCard action={pending} busy={busy} onDecide={(approve) => void decide(approve)} />
            </div>
          )}
          {busy && (
            <p className="flex items-center gap-2 pl-11 text-sm text-ink-400">
              <LoaderCircle className="h-4 w-4 animate-spin" /> Working…
            </p>
          )}
          <div ref={bottom} />
        </div>

        <form
          className="flex gap-2 border-t border-shade/10 p-3"
          onSubmit={(event) => {
            event.preventDefault();
            void send(draft);
          }}
        >
          <label htmlFor="copilot-input" className="sr-only">
            Message the copilot
          </label>
          <input
            id="copilot-input"
            value={draft}
            maxLength={2000}
            onChange={(event) => setDraft(event.target.value)}
            placeholder={pending ? "Approve or reject the proposed change first" : "Ask about calls, bookings or providers…"}
            disabled={busy || Boolean(pending)}
            className={inputStyles}
            autoComplete="off"
          />
          <button
            type="submit"
            disabled={busy || Boolean(pending) || !draft.trim()}
            className={cn(buttonStyles.primary, "px-4")}
            aria-label="Send"
          >
            <SendHorizontal className="h-4 w-4" />
          </button>
        </form>
      </Panel>

      <aside className="space-y-4">
        <Panel title="How it works" icon={ShieldCheck}>
          <ul className="space-y-3 p-5 text-sm text-ink-300">
            <li className="flex gap-2">
              <Search className="mt-0.5 h-4 w-4 shrink-0 text-ink-400" />
              <span>Read-only tools run straight away: calls, bookings,
              providers and daily figures.</span>
            </li>
            <li className="flex gap-2">
              <Wrench className="mt-0.5 h-4 w-4 shrink-0 text-ink-400" />
              <span>Booking changes are checked against the booking
              lifecycle, then wait for your approval.</span>
            </li>
            <li className="flex gap-2">
              <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-ink-400" />
              <span>
                Approved changes are logged as <code className="font-mono text-xs">copilot:dashboard</code> in the audit
                trail.
              </span>
            </li>
          </ul>
        </Panel>
        <p className="px-1 text-[11px] leading-relaxed text-ink-400">
          Powered by {status.provider === "claude" ? "Claude" : "Gemini"} ({status.model}). Answers are AI-generated: check
          anything important before acting on it.
        </p>
      </aside>
    </div>
  );
}
