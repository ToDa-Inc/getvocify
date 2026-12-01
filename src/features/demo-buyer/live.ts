/**
 * The demo buyer as a live voice (Gemini Live, speech to speech): it listens to the browser mic, answers out loud (the
 * desktop island hears it as the other side of the call) and can be interrupted. The backend locks the prompt, model
 * and voice into a short-lived token (POST /demo/buyers/{id}/live); this talks to Gemini's websocket with it directly.
 */
import { api } from "@/shared/lib/api-client";

export type LiveState = "idle" | "connecting" | "ready" | "listening" | "speaking" | "error" | "ended";
export type LiveLine = { role: "buyer" | "seller"; text: string; final: boolean };

const LIVE_URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContentConstrained";
const OUT_RATE = 24000;

type ServerContent = {
  modelTurn?: { parts?: { inlineData?: { mimeType?: string; data?: string } }[] };
  inputTranscription?: { text?: string };
  outputTranscription?: { text?: string };
  interrupted?: boolean;
  turnComplete?: boolean;
};

function toBase64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf);
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

function fromBase64(b64: string): Int16Array {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return new Int16Array(bytes.buffer);
}

export class LiveBuyer {
  private ws: WebSocket | null = null;
  private state: LiveState = "idle";
  private closing = false;
  private out: AudioContext | null = null;
  private playhead = 0;
  private sources = new Set<AudioBufferSourceNode>();
  private mic: { ctx: AudioContext; stream: MediaStream } | null = null;
  private sellerText = "";
  private buyerText = "";
  private turnDone = true;

  constructor(
    private buyerId: string,
    private cb: { onState: (s: LiveState) => void; onLine: (l: LiveLine) => void; onError: (m: string) => void },
  ) {}

  private set(s: LiveState) {
    if (this.state === s) return;
    this.state = s;
    this.cb.onState(s);
  }

  /** Must run from a click (the mic prompt and starting audio need one). */
  async start(): Promise<void> {
    this.closing = false;
    this.set("connecting");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 } });
      const ctx = new AudioContext();
      await ctx.audioWorklet.addModule("/voice/mic-worklet.js");
      const node = new AudioWorkletNode(ctx, "mic-worklet");
      const silent = ctx.createGain();
      silent.gain.value = 0;
      ctx.createMediaStreamSource(stream).connect(node).connect(silent).connect(ctx.destination);
      node.port.onmessage = (e: MessageEvent<ArrayBuffer>) => this.onMic(e.data);
      this.mic = { ctx, stream };
      this.out ??= new AudioContext({ sampleRate: OUT_RATE });
      await Promise.all([ctx.resume(), this.out.resume()]);

      const { token, model } = await api.post<{ token: string; model: string }>(`/demo/buyers/${encodeURIComponent(this.buyerId)}/live`, {});
      const ws = new WebSocket(`${LIVE_URL}?access_token=${encodeURIComponent(token)}`);
      this.ws = ws;
      ws.onopen = () => ws.send(JSON.stringify({ setup: { model: `models/${model}` } }));
      ws.onmessage = (event) => void this.onMessage(event.data);
      ws.onerror = () => this.fail("No se pudo conectar la voz");
      ws.onclose = (event) => {
        this.ws = null;
        if (this.closing) this.set("ended");
        else this.fail(`La voz se cortó (${event.code}${event.reason ? `: ${event.reason}` : ""})`);
      };
    } catch (e) {
      this.fail(e instanceof Error ? e.message : String(e));
    }
  }

  stop() {
    this.closing = true;
    this.ws?.close();
    this.ws = null;
    this.stopPlayback();
    this.mic?.stream.getTracks().forEach((t) => t.stop());
    void this.mic?.ctx.close();
    this.mic = null;
    this.set("ended");
  }

  /** Steers the buyer's next turn ("bring up the deadlines now"): said in their own words, never read out. */
  nudge(text: string) {
    this.send({ clientContent: { turns: [{ role: "user", parts: [{ text: `(Stage direction, do not say it: ${text})` }] }], turnComplete: true } });
  }

  private send(message: unknown) {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(message));
  }

  private fail(msg: string) {
    if (this.state === "error") return;
    this.set("error");
    this.cb.onError(msg);
  }

  private onMic(buf: ArrayBuffer) {
    if (this.state === "connecting" || !this.ws) return;
    const pcm = new Int16Array(buf);
    let sum = 0;
    for (let i = 0; i < pcm.length; i += 4) sum += Math.abs(pcm[i]);
    const level = Math.min(1, (sum / (pcm.length / 4) / 32768) * 6);
    const talking = this.sources.size > 0;
    // While the buyer talks, only a clearly louder voice gets through, so its own echo cannot interrupt it.
    if (talking && level < 0.2) return;
    if (level > 0.08 && !talking) this.set("listening");
    this.send({ realtimeInput: { audio: { data: toBase64(buf), mimeType: "audio/pcm;rate=16000" } } });
  }

  private async onMessage(data: unknown) {
    const raw = typeof data === "string" ? data : data instanceof Blob ? await data.text() : "";
    let message: { setupComplete?: unknown; serverContent?: ServerContent };
    try {
      message = JSON.parse(raw);
    } catch {
      return;
    }
    if (message.setupComplete) {
      this.set("ready");
      return;
    }
    const sc = message.serverContent;
    if (!sc) return;
    for (const part of sc.modelTurn?.parts ?? []) {
      if (part.inlineData?.data && part.inlineData.mimeType?.startsWith("audio/")) this.play(part.inlineData.data);
    }
    if (sc.inputTranscription?.text) {
      this.sellerText += sc.inputTranscription.text;
      this.cb.onLine({ role: "seller", text: this.sellerText.trim(), final: false });
    }
    if (sc.outputTranscription?.text) {
      this.flushSeller();
      this.buyerText += sc.outputTranscription.text;
      this.cb.onLine({ role: "buyer", text: this.buyerText.trim(), final: false });
    }
    if (sc.interrupted) this.stopPlayback();
    if (sc.turnComplete) {
      this.flushSeller();
      if (this.buyerText.trim()) this.cb.onLine({ role: "buyer", text: this.buyerText.trim(), final: true });
      this.buyerText = "";
      this.turnDone = true;
      if (this.sources.size === 0) this.set("ready");
    } else if (sc.modelTurn) {
      this.turnDone = false;
    }
  }

  private flushSeller() {
    if (!this.sellerText.trim()) return;
    this.cb.onLine({ role: "seller", text: this.sellerText.trim(), final: true });
    this.sellerText = "";
  }

  private play(b64: string) {
    if (!this.out) return;
    const pcm = fromBase64(b64);
    const buf = this.out.createBuffer(1, pcm.length, OUT_RATE);
    const ch = buf.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 32768;
    const src = this.out.createBufferSource();
    src.buffer = buf;
    src.connect(this.out.destination);
    this.playhead = Math.max(this.playhead, this.out.currentTime + 0.03);
    src.start(this.playhead);
    this.playhead += buf.duration;
    this.sources.add(src);
    src.onended = () => {
      this.sources.delete(src);
      if (this.sources.size === 0 && this.turnDone && this.state === "speaking") this.set("ready");
    };
    this.set("speaking");
  }

  private stopPlayback() {
    for (const s of this.sources) {
      try {
        s.stop();
      } catch {
        /* already stopped */
      }
    }
    this.sources.clear();
    this.playhead = 0;
  }
}
