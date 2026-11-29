// Browser DSP for the capture path. Pure functions and small classes with no DOM
// APIs, so the same module runs in an AudioWorkletGlobalScope and under node --test.
// push() and process() run every render quantum, so they reuse their buffers.

// Low-pass FIR: a Blackman-windowed sinc with unity gain at DC.
// `cutoff` is in cycles per sample (0 to 0.5); `taps` should be odd.
function lowPass(cutoff, taps) {
  const h = new Float32Array(taps);
  const mid = (taps - 1) / 2;
  let sum = 0;
  for (let k = 0; k < taps; k++) {
    const t = k - mid;
    const sinc = t === 0 ? 2 * cutoff : Math.sin(2 * Math.PI * cutoff * t) / (Math.PI * t);
    const w =
      0.42 -
      0.5 * Math.cos((2 * Math.PI * k) / (taps - 1)) +
      0.08 * Math.cos((4 * Math.PI * k) / (taps - 1));
    h[k] = sinc * w;
    sum += h[k];
  }
  for (let k = 0; k < taps; k++) h[k] /= sum;
  return h;
}

// Streaming sample-rate reducer: an anti-aliasing low-pass at 0.4 x toRate, then
// linear interpolation between the filtered samples either side of each output
// instant. State carries across push() calls, so blocks of any size can be fed.
export class Downsampler {
  constructor(fromRate, toRate = 16000) {
    if (!(toRate > 0 && fromRate >= toRate)) {
      throw new RangeError(`Downsampler needs fromRate >= toRate > 0, got ${fromRate} -> ${toRate}`);
    }
    this.step = fromRate / toRate;
    // Blackman transition width is about 5.5 / taps cycles per sample; aim for
    // roughly 0.15 x toRate so 7.5 kHz is well into the stopband at 16 kHz.
    const taps = 2 * Math.ceil(18 * this.step) + 1;
    this.h = lowPass((0.4 * toRate) / fromRate, taps);
    // Input history. buf[0..len) holds recent samples; it starts with taps - 1
    // zeros so the first outputs see silence before the stream began.
    this.buf = new Float32Array(taps + 1024);
    this.len = taps - 1;
    // Next output instant, as a (fractional) index into buf.
    this.pos = taps - 1;
    this.out = new Float32Array(Math.ceil(1024 / this.step) + 2);
  }

  // Causal FIR output at buf index i (needs i >= taps - 1).
  filtered(i) {
    const h = this.h;
    const buf = this.buf;
    let acc = 0;
    for (let k = 0; k < h.length; k++) acc += h[k] * buf[i - k];
    return acc;
  }

  push(input) {
    if (this.len + input.length > this.buf.length) {
      const grown = new Float32Array(this.len + input.length + 1024);
      grown.set(this.buf.subarray(0, this.len));
      this.buf = grown;
    }
    this.buf.set(input, this.len);
    this.len += input.length;

    const maxOut = Math.ceil(this.len / this.step) + 2;
    if (this.out.length < maxOut) this.out = new Float32Array(maxOut);
    const out = this.out;
    let n = 0;
    let pos = this.pos;
    // Interpolating at pos needs the filtered samples at floor(pos) and floor(pos) + 1.
    while (pos < this.len - 1) {
      const i = Math.floor(pos);
      const frac = pos - i;
      const a = this.filtered(i);
      out[n++] = frac === 0 ? a : a + frac * (this.filtered(i + 1) - a);
      pos += this.step;
    }

    // Drop history the next output no longer needs.
    const drop = Math.floor(pos) - (this.h.length - 1);
    if (drop > 0) {
      this.buf.copyWithin(0, drop, this.len);
      this.len -= drop;
      pos -= drop;
    }
    this.pos = pos;
    return out.slice(0, n);
  }
}

export function floatToInt16(x) {
  const out = new Int16Array(x.length);
  for (let i = 0; i < x.length; i++) {
    const v = x[i] > 1 ? 1 : x[i] < -1 ? -1 : x[i];
    out[i] = v < 0 ? v * 32768 : v * 32767;
  }
  return out;
}

export function int16ToFloat(x) {
  const out = new Float32Array(x.length);
  for (let i = 0; i < x.length; i++) out[i] = x[i] / 32768;
  return out;
}

export function rms(x) {
  if (x.length === 0) return 0;
  let s = 0;
  for (let i = 0; i < x.length; i++) s += x[i] * x[i];
  return Math.sqrt(s / x.length);
}

function meanSquare(x) {
  let s = 0;
  for (let i = 0; i < x.length; i++) s += x[i] * x[i];
  return x.length ? s / x.length : 0;
}

const SILENT_REF = 1e-6;
// Gate constants. The coupling c estimates (echo energy at the mic) / (agent energy).
// - LEARN_BELOW: c is updated only on frames below 2x the expected echo, i.e. frames
//   that look like echo alone. Updating on every attenuated frame let a caller's
//   energy pull c upward until the caller was learned as echo and locked out.
// - TALK_OVER: a frame passes when the mic carries 2.5x (+4 dB) the expected echo.
//   With the 300 ms / 80 ms-delay test signals, echo-only frames stay attenuated by
//   30 dB for any factor in about (2.1, 3.25), and a caller 6 dB over the echo
//   passes on every frame; 2.5 sits mid-way. At exactly 2 the learning and passing
//   thresholds meet: once c dips (e.g. at a burst onset, before the delayed echo
//   arrives), the echo frames that would raise it again pass instead, and leak.
const LEARN_BELOW = 2;
const TALK_OVER = 2.5;
const ATTENUATION = 0.0316; // -30 dB

// Echo gate for when the browser's echo cancellation lets the agent's voice back
// into the mic. While the agent is audible, a mic frame holding nothing beyond the
// expected echo is attenuated; a frame where the caller talks over it passes.
// mic and ref are equal-length frames, time-aligned on the same clock.
export class EchoGate {
  constructor({ frameSize = 512, sampleRate = 16000 } = {}) {
    // Reference energies over the last ~320 ms (10 frames at the defaults), to
    // allow for the delay between playing a sound and the mic hearing it.
    this.history = new Float64Array(Math.max(1, Math.round((0.32 * sampleRate) / frameSize)));
    this.next = 0;
    this.coupling = 1.0;
    this.out = new Float32Array(frameSize);
    this._attenuating = false;
  }

  get attenuating() {
    return this._attenuating;
  }

  // Returns the output frame. The returned array is reused by the next call.
  process(mic, ref) {
    this.history[this.next] = meanSquare(ref);
    this.next = (this.next + 1) % this.history.length;
    let refE = 0;
    for (let i = 0; i < this.history.length; i++) if (this.history[i] > refE) refE = this.history[i];
    const micE = meanSquare(mic);

    if (this.out.length !== mic.length) this.out = new Float32Array(mic.length);
    const out = this.out;

    if (refE <= SILENT_REF) {
      this._attenuating = false;
      out.set(mic);
      return out;
    }
    const expected = this.coupling * refE;
    // Learn the coupling only from frames that look like echo alone, so a caller
    // speaking over the agent can't ratchet c up and lock themselves out.
    if (micE < LEARN_BELOW * expected) {
      this.coupling = 0.95 * this.coupling + 0.05 * (micE / refE);
    }
    if (micE > TALK_OVER * expected) {
      this._attenuating = false;
      out.set(mic);
      return out;
    }
    this._attenuating = true;
    for (let i = 0; i < mic.length; i++) out[i] = mic[i] * ATTENUATION;
    return out;
  }
}
