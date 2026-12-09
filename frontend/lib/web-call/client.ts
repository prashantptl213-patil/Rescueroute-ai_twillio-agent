/**
 * A browser call to the RescueRoute agent.
 *
 * The browser plays the part Twilio plays on a phone call: it streams the microphone as
 * 8 kHz μ-law in 20 ms frames, plays the agent's audio, echoes playback marks, and honours
 * "clear" when the caller interrupts. The backend therefore runs the exact same agent for
 * browser and phone calls. Browser calls also receive the live transcript and tool progress.
 */

import { API_BASE_URL } from "@/lib/config";

export type CallPhase = "idle" | "requesting" | "connecting" | "live" | "ended" | "error";

export type TranscriptLine = { id: number; role: "caller" | "agent" | "system"; text: string };

export type ToolProgress = { tool: string; status: string; stage: string; at: number };

export type CallHandlers = {
  onPhase: (phase: CallPhase, detail?: string) => void;
  onTranscript: (line: TranscriptLine) => void;
  onProgress: (progress: ToolProgress) => void;
  onLevels: (levels: { caller: number; agent: number }) => void;
};

type Admission = { call_sid: string; token: string; path: string; max_seconds: number };

const WORKLET_URL = "/audio/web-call-worklet.js";

function randomHex(bytes: number): string {
  const values = crypto.getRandomValues(new Uint8Array(bytes));
  return Array.from(values, (v) => v.toString(16).padStart(2, "0")).join("");
}

function toBase64(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}

function fromBase64(payload: string): Uint8Array {
  const binary = atob(payload);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

function websocketUrl(path: string): string {
  const base = new URL(API_BASE_URL);
  base.protocol = base.protocol === "https:" ? "wss:" : "ws:";
  base.pathname = path;
  return base.toString();
}

export class WebCallClient {
  private socket: WebSocket | null = null;
  private context: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private capture: AudioWorkletNode | null = null;
  private playback: AudioWorkletNode | null = null;
  private streamSid = "MZ" + randomHex(16);
  private lineId = 0;
  private callerLevel = 0;
  private agentLevel = 0;
  private levelTimer: number | undefined;
  private finished = false;
  maxSeconds = 300;

  constructor(private readonly handlers: CallHandlers) {}

  async start(accessCode?: string): Promise<void> {
    this.handlers.onPhase("requesting");
    try {
      // Ask for the microphone first: without it there is no call to admit.
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
    } catch {
      this.fail("Microphone access was blocked. Allow the microphone for this site and try again.");
      return;
    }

    let admission: Admission;
    try {
      const response = await fetch(`${API_BASE_URL}/api/web-calls`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ access_code: accessCode || null }),
      });
      if (!response.ok) {
        const body = (await response.json().catch(() => ({}))) as { detail?: string };
        this.fail(body.detail ?? `The call could not be started (${response.status}).`);
        return;
      }
      admission = (await response.json()) as Admission;
    } catch {
      this.fail("The RescueRoute backend is not reachable. Is it running?");
      return;
    }
    this.maxSeconds = admission.max_seconds;
    this.handlers.onPhase("connecting");

    try {
      await this.startAudio();
    } catch {
      this.fail("This browser could not start audio processing. Try a current Chrome, Edge or Firefox.");
      return;
    }
    this.openSocket(admission);
  }

  setMuted(muted: boolean): void {
    this.capture?.port.postMessage({ type: "mute", value: muted });
  }

  hangUp(): void {
    if (this.socket?.readyState === WebSocket.OPEN) {
      this.send({ event: "stop", streamSid: this.streamSid, stop: { reason: "caller_hangup" } });
      // Give the server a moment to wrap up; it answers with "ended" and closes.
      window.setTimeout(() => this.finish("ended"), 1500);
    } else {
      this.finish("ended");
    }
  }

  private async startAudio(): Promise<void> {
    const context = new AudioContext({ latencyHint: "interactive" });
    this.context = context;
    await context.audioWorklet.addModule(WORKLET_URL);
    if (context.state === "suspended") await context.resume();

    const microphone = context.createMediaStreamSource(this.stream as MediaStream);
    this.capture = new AudioWorkletNode(context, "rr-capture", { numberOfInputs: 1, numberOfOutputs: 1 });
    // The capture node must be pulled by the graph to run; a muted gain keeps it silent.
    const sink = context.createGain();
    sink.gain.value = 0;
    microphone.connect(this.capture).connect(sink).connect(context.destination);

    this.playback = new AudioWorkletNode(context, "rr-playback", {
      numberOfInputs: 0,
      numberOfOutputs: 1,
      outputChannelCount: [1],
    });
    this.playback.connect(context.destination);

    this.capture.port.onmessage = (event: MessageEvent) => {
      const data = event.data as { type: string; frame: Uint8Array; level: number };
      if (data.type !== "frame") return;
      this.callerLevel = data.level;
      if (this.socket?.readyState === WebSocket.OPEN) {
        this.send({
          event: "media",
          streamSid: this.streamSid,
          media: { track: "inbound", payload: toBase64(data.frame) },
        });
      }
    };
    this.playback.port.onmessage = (event: MessageEvent) => {
      const data = event.data as { type: string; name?: string; level?: number };
      if (data.type === "mark" && data.name) {
        this.send({ event: "mark", streamSid: this.streamSid, mark: { name: data.name } });
      } else if (data.type === "level" && typeof data.level === "number") {
        this.agentLevel = data.level;
        // Speakers leak into the microphone without headphones: turn the microphone down while the agent talks,
        // so the agent does not interrupt itself. A caller speaking up still gets through.
        this.capture?.port.postMessage({ type: "gain", value: data.level > 0.02 ? 0.45 : 1 });
      }
    };
    this.levelTimer = window.setInterval(() => {
      this.handlers.onLevels({ caller: this.callerLevel, agent: this.agentLevel });
    }, 50);
  }

  private openSocket(admission: Admission): void {
    const socket = new WebSocket(websocketUrl(admission.path));
    this.socket = socket;
    socket.onopen = () => {
      this.send({ event: "connected", protocol: "Call", version: "1.0.0" });
      this.send({
        event: "start",
        sequenceNumber: "1",
        streamSid: this.streamSid,
        start: {
          streamSid: this.streamSid,
          callSid: admission.call_sid,
          accountSid: "web",
          tracks: ["inbound"],
          mediaFormat: { encoding: "audio/x-mulaw", sampleRate: 8000, channels: 1 },
          customParameters: { token: admission.token },
        },
      });
      this.handlers.onPhase("live");
    };
    socket.onmessage = (event: MessageEvent<string>) => this.onServerMessage(event.data);
    socket.onerror = () => {
      if (!this.finished) this.fail("The connection to the agent failed.");
    };
    socket.onclose = () => {
      if (!this.finished) this.finish("ended");
    };
  }

  private onServerMessage(raw: string): void {
    let message: Record<string, unknown>;
    try {
      message = JSON.parse(raw) as Record<string, unknown>;
    } catch {
      return;
    }
    switch (message.event) {
      case "media": {
        const media = message.media as { payload?: string } | undefined;
        if (media?.payload) {
          const payload = fromBase64(media.payload);
          this.playback?.port.postMessage({ type: "audio", payload }, [payload.buffer]);
        }
        break;
      }
      case "mark": {
        const mark = message.mark as { name?: string } | undefined;
        if (mark?.name) this.playback?.port.postMessage({ type: "mark", name: mark.name });
        break;
      }
      case "clear":
        this.playback?.port.postMessage({ type: "clear" });
        break;
      case "transcript":
        this.lineId += 1;
        this.handlers.onTranscript({
          id: this.lineId,
          role: message.role as TranscriptLine["role"],
          text: String(message.text ?? ""),
        });
        break;
      case "progress":
        this.handlers.onProgress({
          tool: String(message.tool),
          status: String(message.status),
          stage: String(message.stage),
          at: Date.now(),
        });
        break;
      case "ended": {
        const text = typeof message.message === "string" ? message.message : undefined;
        if (text) {
          this.lineId += 1;
          this.handlers.onTranscript({ id: this.lineId, role: "system", text });
        }
        // Let the last words finish playing before the audio is torn down.
        window.setTimeout(() => this.finish("ended", text), 800);
        break;
      }
    }
  }

  private send(message: Record<string, unknown>): void {
    if (this.socket?.readyState === WebSocket.OPEN) this.socket.send(JSON.stringify(message));
  }

  private fail(detail: string): void {
    this.finish("error", detail);
  }

  private finish(phase: "ended" | "error", detail?: string): void {
    if (this.finished) return;
    this.finished = true;
    window.clearInterval(this.levelTimer);
    this.socket?.close();
    this.stream?.getTracks().forEach((track) => track.stop());
    void this.context?.close().catch(() => undefined);
    this.handlers.onLevels({ caller: 0, agent: 0 });
    this.handlers.onPhase(phase, detail);
  }
}
