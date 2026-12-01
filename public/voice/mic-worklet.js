// Mic capture: context rate (44.1/48 kHz) → 16 kHz mono Int16 PCM, posted in ~100 ms chunks.
class MicWorklet extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = sampleRate / 16000; // input samples per output sample
    this.pos = 0; // fractional read position into the current input block
    this.acc = 0; // running sum for averaging (simple low-pass)
    this.n = 0;
    this.out = new Int16Array(1600);
    this.len = 0;
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      this.acc += ch[i];
      this.n++;
      this.pos += 1;
      if (this.pos >= this.step) {
        this.pos -= this.step;
        const s = Math.max(-1, Math.min(1, this.acc / this.n));
        this.acc = 0;
        this.n = 0;
        this.out[this.len++] = s < 0 ? s * 0x8000 : s * 0x7fff;
        if (this.len === this.out.length) {
          const chunk = this.out.slice(0);
          this.port.postMessage(chunk.buffer, [chunk.buffer]);
          this.len = 0;
        }
      }
    }
    return true;
  }
}
registerProcessor("mic-worklet", MicWorklet);
