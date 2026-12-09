/**
 * Audio processing for browser calls, on the audio rendering thread.
 *
 * "capture":  microphone (context rate, e.g. 48 kHz) → 8 kHz G.711 μ-law, 20 ms frames (160 bytes),
 *             the same format a telephone call sends through Twilio Media Streams.
 * "playback": 8 kHz μ-law from the agent → context rate, with Twilio's playback semantics:
 *             "mark" messages are reported back once the audio before them has been played,
 *             and "clear" (caller interrupted) drops queued audio and reports the pending marks.
 */

const NARROWBAND_RATE = 8000;
const FRAME_SAMPLES = 160; // 20 ms at 8 kHz

// ---------------------------------------------------------------- G.711 μ-law

const BIAS = 0x84;

const SEGMENT_ENDS = [0x3f, 0x7f, 0xff, 0x1ff, 0x3ff, 0x7ff, 0xfff, 0x1fff];

// The reference G.711 encoder (as in CCITT/Sun g711.c and Python's audioop), on 14-bit magnitudes.
function encodeMulaw(sample) {
  let pcm = Math.round(Math.max(-1, Math.min(1, sample)) * 32767) >> 2;
  let mask = 0xff;
  if (pcm < 0) {
    pcm = -pcm;
    mask = 0x7f;
  }
  if (pcm > 8159) pcm = 8159;
  pcm += BIAS >> 2;
  let segment = 0;
  while (segment < 8 && pcm > SEGMENT_ENDS[segment]) segment += 1;
  if (segment >= 8) return 0x7f ^ mask;
  return ((segment << 4) | ((pcm >> (segment + 1)) & 0x0f)) ^ mask;
}

const MULAW_TABLE = new Float32Array(256);
for (let i = 0; i < 256; i += 1) {
  const u = ~i & 0xff;
  const exponent = (u >> 4) & 0x07;
  const magnitude = (((u & 0x0f) << 3) + BIAS) << exponent;
  MULAW_TABLE[i] = ((u & 0x80 ? BIAS - magnitude : magnitude - BIAS) / 32768);
}

// ---------------------------------------------------------------- capture

class CaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / NARROWBAND_RATE;
    this.position = 0;
    this.sum = 0;
    this.count = 0;
    this.frame = new Uint8Array(FRAME_SAMPLES);
    this.filled = 0;
    this.energy = 0;
    this.muted = false;
    this.gain = 1;
    this.port.onmessage = (event) => {
      if (event.data.type === "mute") this.muted = Boolean(event.data.value);
      if (event.data.type === "gain") this.gain = Number(event.data.value);
    };
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel) return true;
    for (let i = 0; i < channel.length; i += 1) {
      // Averaging each output interval is a simple low-pass that keeps speech clear and prevents aliasing.
      this.sum += channel[i];
      this.count += 1;
      this.position += 1;
      if (this.position >= this.ratio) {
        this.position -= this.ratio;
        const value = this.muted ? 0 : (this.sum / this.count) * this.gain;
        this.sum = 0;
        this.count = 0;
        this.energy += value * value;
        this.frame[this.filled] = encodeMulaw(value);
        this.filled += 1;
        if (this.filled === FRAME_SAMPLES) {
          const level = Math.sqrt(this.energy / FRAME_SAMPLES);
          this.port.postMessage({ type: "frame", frame: this.frame.slice(), level });
          this.filled = 0;
          this.energy = 0;
        }
      }
    }
    return true;
  }
}

// ---------------------------------------------------------------- playback

const BUFFER_SECONDS = 120;

class PlaybackProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buffer = new Float32Array(NARROWBAND_RATE * BUFFER_SECONDS);
    this.written = 0; // absolute 8 kHz sample index of the next sample to write
    this.readAt = 0; // absolute (fractional) 8 kHz read position
    this.step = NARROWBAND_RATE / sampleRate;
    this.marks = []; // { name, at } in written order
    this.energy = 0;
    this.energyCount = 0;
    this.port.onmessage = (event) => this.onMessage(event.data);
  }

  onMessage(message) {
    if (message.type === "audio") {
      const bytes = message.payload;
      const size = this.buffer.length;
      for (let i = 0; i < bytes.length; i += 1) {
        this.buffer[(this.written + i) % size] = MULAW_TABLE[bytes[i]];
      }
      this.written += bytes.length;
      if (this.written - this.readAt > size) this.readAt = this.written - size; // never read overwritten audio
    } else if (message.type === "mark") {
      this.marks.push({ name: message.name, at: this.written });
      this.releaseMarks();
    } else if (message.type === "clear") {
      this.readAt = this.written;
      for (const mark of this.marks) this.port.postMessage({ type: "mark", name: mark.name });
      this.marks = [];
    }
  }

  releaseMarks() {
    while (this.marks.length && this.marks[0].at <= this.readAt) {
      this.port.postMessage({ type: "mark", name: this.marks.shift().name });
    }
  }

  process(_inputs, outputs) {
    const output = outputs[0][0];
    const size = this.buffer.length;
    for (let i = 0; i < output.length; i += 1) {
      const index = Math.floor(this.readAt);
      if (index + 1 >= this.written) {
        output[i] = 0; // nothing queued: silence, and wait for more audio
        continue;
      }
      const frac = this.readAt - index;
      const a = this.buffer[index % size];
      const b = this.buffer[(index + 1) % size];
      const value = a + (b - a) * frac;
      output[i] = value;
      this.energy += value * value;
      this.readAt += this.step;
    }
    for (let c = 1; c < outputs[0].length; c += 1) outputs[0][c].set(output);
    this.energyCount += output.length;
    this.releaseMarks();
    if (this.energyCount >= sampleRate / 25) {
      this.port.postMessage({ type: "level", level: Math.sqrt(this.energy / this.energyCount) });
      this.energy = 0;
      this.energyCount = 0;
    }
    return true;
  }
}

registerProcessor("rr-capture", CaptureProcessor);
registerProcessor("rr-playback", PlaybackProcessor);
