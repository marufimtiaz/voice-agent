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

  // Returns the output samples for this input. The returned array is a view of
  // a buffer the next call reuses: copy it out before pushing again.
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
    return out.subarray(0, n);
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
// Warm-up. c starts at 1, so before anything has been measured no echo quieter
// than the agent's own signal passes. At 5% a frame, though, it takes 2-4 s of
// agent audio to come down to a real echo path, let alone what's left of it after
// a canceller, and meanwhile a caller quieter than the playback can't barge in. So
// for the first WARMUP_S of agent audio, c is also held to at most WARMUP_MARGIN
// times the largest mic/ref ratio over the last history window (~320 ms, the
// longest echo delay the gate allows for). That waits for a full window of agent
// audio, so the echo of the first sound has arrived before c can drop, and it
// counts every frame, not just the ones learned from, so a loud echo frame keeps c
// up instead of being left out and passing. With the margin, a caller needs ~+6 dB
// over the loudest recent echo. Only for warm-up: later, a quiet stretch can leave
// every ratio in the window below the learned c, and pulling c down to them lets
// the odd echo frame through.
const WARMUP_S = 2;
const WARMUP_MARGIN = 1.5;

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
    // mic/ref ratios over the same window, and agent frames left of warm-up
    // (see WARMUP_S).
    this.ratios = new Float64Array(this.history.length);
    this.warmupFrames = Math.round((WARMUP_S * sampleRate) / frameSize);
    this.warmupLeft = this.warmupFrames;
    this.out = new Float32Array(frameSize);
    this._attenuating = false;
  }

  get attenuating() {
    return this._attenuating;
  }

  // Forgets the learned coupling and the reference history and warms up again,
  // as if new. For when what's in front of the gate changes (a switch of echo
  // canceller): a coupling learned on a small residual would make the full echo
  // look like talk-over, and the gate only relearns from frames that look like
  // echo alone.
  reset() {
    this.history.fill(0);
    this.next = 0;
    this.coupling = 1.0;
    this.ratios.fill(0);
    this.warmupLeft = this.warmupFrames;
    this._attenuating = false;
  }

  // Returns the output frame. The returned array is reused by the next call.
  process(mic, ref) {
    const nowE = meanSquare(ref);
    this.history[this.next] = nowE;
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
    if (this.warmupLeft > 0 && nowE > SILENT_REF) this.warmUp(micE / refE); // as for learning, below
    const expected = this.coupling * refE;
    // Learn the coupling only from frames that look like echo alone, so a caller
    // speaking over the agent can't ratchet c up and lock themselves out. And
    // only while the agent is sounding now: in a pause, refE still holds the
    // last 320 ms but the mic has gone quiet, and learning those near-zero
    // ratios drags c down until the echo of the next sentence passes.
    if (nowE > SILENT_REF && micE < LEARN_BELOW * expected) {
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

  // One agent frame of warm-up (see WARMUP_S): once a full window of ratios
  // is in, c comes down to WARMUP_MARGIN times the largest of them if it's
  // above that.
  warmUp(ratio) {
    const n = this.ratios.length;
    const seen = this.warmupFrames - this.warmupLeft;
    this.ratios[seen % n] = ratio;
    this.warmupLeft--;
    if (seen + 1 < n) return;
    let top = 0;
    for (let i = 0; i < n; i++) if (this.ratios[i] > top) top = this.ratios[i];
    if (WARMUP_MARGIN * top < this.coupling) this.coupling = WARMUP_MARGIN * top;
  }
}

// ---------------------------------------------------------------------------
// Echo cancellation (M2): an FFT, a coarse delay estimator and a frequency-domain
// adaptive filter, all at 16 kHz after downsampling.

const fftTables = new Map();

// Bit-reversal permutation and twiddles for an n-point FFT, built once per size.
function fftTable(n) {
  let t = fftTables.get(n);
  if (t) return t;
  const bits = Math.log2(n);
  const rev = new Uint32Array(n);
  for (let i = 0; i < n; i++) {
    let r = 0;
    for (let b = 0; b < bits; b++) r |= ((i >>> b) & 1) << (bits - 1 - b);
    rev[i] = r;
  }
  const cos = new Float64Array(n / 2);
  const sin = new Float64Array(n / 2);
  for (let k = 0; k < n / 2; k++) {
    cos[k] = Math.cos((2 * Math.PI * k) / n);
    sin[k] = Math.sin((2 * Math.PI * k) / n);
  }
  t = { rev, cos, sin };
  fftTables.set(n, t);
  return t;
}

// In-place radix-2 complex FFT. The length must be a power of two. The inverse
// divides by n, so fft(re, im) then fft(re, im, true) returns the input.
export function fft(re, im, inverse = false) {
  const n = re.length;
  if (n < 2 || (n & (n - 1)) !== 0 || im.length !== n) {
    throw new RangeError(`fft needs two equal power-of-two lengths, got ${n} and ${im.length}`);
  }
  const { rev, cos, sin } = fftTable(n);
  for (let i = 0; i < n; i++) {
    const j = rev[i];
    if (j > i) {
      let t = re[i];
      re[i] = re[j];
      re[j] = t;
      t = im[i];
      im[i] = im[j];
      im[j] = t;
    }
  }
  const sign = inverse ? 1 : -1;
  for (let size = 2; size <= n; size <<= 1) {
    const half = size >>> 1;
    const step = n / size;
    for (let start = 0; start < n; start += size) {
      for (let j = 0, k = 0; j < half; j++, k += step) {
        const wr = cos[k];
        const wi = sign * sin[k];
        const a = start + j;
        const b = a + half;
        const tr = re[b] * wr - im[b] * wi;
        const ti = re[b] * wi + im[b] * wr;
        re[b] = re[a] - tr;
        im[b] = im[a] - ti;
        re[a] += tr;
        im[a] += ti;
      }
    }
  }
  if (inverse) {
    for (let i = 0; i < n; i++) {
      re[i] /= n;
      im[i] /= n;
    }
  }
}

// Delay-estimator constants. Envelopes are 10 ms frames; the correlation looks at
// the last 2 s and is redone every 500 ms. The first estimate comes once the
// history covers the longest lag plus 250 ms of overlap (0.75 s at 500 ms), not
// the full 1 s: a Bluetooth-length delay can't be cancelled until it's known, so
// every quarter second counts. A peak below MIN_CORRELATION (e.g. the agent is
// silent) gives no estimate, and so does an ambiguous one (see ambiguous()).
const ENVELOPE_MS = 10;
const HISTORY_MS = 2000;
const ESTIMATE_EVERY_MS = 500;
const MIN_CORRELATION = 0.3;
const AMBIGUITY_MARGIN = 0.1; // a rival peak this close to the best: no estimate
const PEAK_LOBE_FRAMES = 3; // lags this close to the best belong to its peak

// Coarse delay from the reference (what we played) to the mic (where its echo
// arrives): the lag that maximises the correlation of their 10 ms energy
// envelopes, refined by a parabola through the peak, as the median of the last 3
// estimates. delaySamples is 0 until the first estimate.
export class DelayEstimator {
  constructor({ sampleRate = 16000, maxDelayMs = 500 } = {}) {
    this.hop = Math.round((sampleRate * ENVELOPE_MS) / 1000);
    this.maxLag = Math.round(maxDelayMs / ENVELOPE_MS);
    this.size = Math.round(HISTORY_MS / ENVELOPE_MS);
    this.every = Math.round(ESTIMATE_EVERY_MS / ENVELOPE_MS);
    this.minFrames = Math.min(this.size, this.maxLag + Math.round(this.every / 2));
    // Ring buffers of envelope values, and linear copies for the correlation.
    this.micEnv = new Float64Array(this.size);
    this.refEnv = new Float64Array(this.size);
    this.m = new Float64Array(this.size);
    this.r = new Float64Array(this.size);
    this.corr = new Float64Array(this.maxLag + 1);
    this.head = 0;
    this.count = 0;
    this.sinceEstimate = 0;
    this.micAcc = 0;
    this.refAcc = 0;
    this.accN = 0;
    this.estimates = new Float64Array(3);
    this.nEstimates = 0;
    this._delay = 0;
  }

  get delaySamples() {
    return this._delay;
  }

  push(mic, ref) {
    for (let i = 0; i < mic.length; i++) {
      this.micAcc += mic[i] * mic[i];
      this.refAcc += ref[i] * ref[i];
      if (++this.accN === this.hop) this.storeFrame();
    }
  }

  storeFrame() {
    this.micEnv[this.head] = Math.sqrt(this.micAcc / this.hop);
    this.refEnv[this.head] = Math.sqrt(this.refAcc / this.hop);
    this.head = (this.head + 1) % this.size;
    this.micAcc = 0;
    this.refAcc = 0;
    this.accN = 0;
    if (this.count < this.size) this.count++;
    if (++this.sinceEstimate >= this.every && this.count >= this.minFrames) {
      this.sinceEstimate = 0;
      this.estimate();
    }
  }

  estimate() {
    const n = this.count;
    const m = this.m;
    const r = this.r;
    for (let i = 0, j = (this.head - n + this.size) % this.size; i < n; i++, j = (j + 1) % this.size) {
      m[i] = this.micEnv[j];
      r[i] = this.refEnv[j];
    }
    // Pearson correlation of m[t] with r[t - lag] over their overlap.
    let best = -1;
    let bestLag = 0;
    for (let lag = 0; lag <= this.maxLag; lag++) {
      let sm = 0;
      let sr = 0;
      let smm = 0;
      let srr = 0;
      let smr = 0;
      for (let t = lag; t < n; t++) {
        const a = m[t];
        const b = r[t - lag];
        sm += a;
        sr += b;
        smm += a * a;
        srr += b * b;
        smr += a * b;
      }
      const k = n - lag;
      const vm = smm - (sm * sm) / k;
      const vr = srr - (sr * sr) / k;
      const c = vm > 0 && vr > 0 ? (smr - (sm * sr) / k) / Math.sqrt(vm * vr) : 0;
      this.corr[lag] = c;
      if (c > best) {
        best = c;
        bestLag = lag;
      }
    }
    if (best < MIN_CORRELATION) return;
    if (this.ambiguous(bestLag, best)) return;
    let frac = 0;
    if (bestLag > 0 && bestLag < this.maxLag) {
      const a = this.corr[bestLag - 1];
      const c = this.corr[bestLag + 1];
      const denom = a - 2 * best + c;
      if (denom < 0) frac = (0.5 * (a - c)) / denom;
    }
    this.estimates[this.nEstimates % 3] = (bestLag + frac) * this.hop;
    this.nEstimates++;
    this._delay = Math.round(median3(this.estimates, Math.min(this.nEstimates, 3)));
  }

  // True when another peak of the correlation, outside the best one's lobe, comes
  // within AMBIGUITY_MARGIN of it. Rhythmic speech (syllables at a steady rate)
  // gives a second peak one syllable period away, and with little history it can
  // edge out the true one; better no estimate than a wrong realignment.
  ambiguous(bestLag, best) {
    const c = this.corr;
    for (let lag = 1; lag < this.maxLag; lag++) {
      if (Math.abs(lag - bestLag) <= PEAK_LOBE_FRAMES) continue;
      if (c[lag] >= c[lag - 1] && c[lag] >= c[lag + 1] && c[lag] > best - AMBIGUITY_MARGIN) return true;
    }
    return false;
  }
}

function median3(x, n) {
  if (n === 1) return x[0];
  if (n === 2) return (x[0] + x[1]) / 2;
  return Math.max(Math.min(x[0], x[1]), Math.min(Math.max(x[0], x[1]), x[2]));
}

// Echo-canceller constants.
const MU = 0.5; // NLMS step, divided per bin by the reference power across all partitions
const PROPORTION_FLOOR = 0.1; // smallest share of the step a partition gets, re the largest
const DOUBLE_TALK = 2; // error above 2x the expected residual echo: the caller is talking
const DOUBLE_TALK_TIMEOUT_S = 1; // that long without adapting: assume the room changed
const RESIDUAL_SMOOTHING = 0.1;
// Residual/echo ratio (-10 dB) at which the filter counts as converged and double
// talk starts to freeze it. At -6 dB the block-to-block spread of a half-trained
// filter crossed the 2x line often enough to stall it (ERLE 14-17 dB at 2 s on
// some seeds of the test room).
const TRUSTED_BELOW = 0.1;
const BETA = 1.5; // residual-echo suppression strength
const GAIN_FLOOR = 0.1;
const GAIN_SMOOTHING = 0.5;
const ESTIMATOR_MAX_DELAY_MS = 500;
// The reference is delayed so the echo's direct path lands HEADROOM_MS into the
// filter, and realigned when a new estimate falls outside [ALIGN_MIN, ALIGN_MAX].
const HEADROOM_MS = 32;
const ALIGN_MIN_MS = 16;
const ALIGN_MAX_MS = 96;
const ERLE_WINDOW_S = 1;
// The readout goes to null (a dash) after this long with no block to measure
// (the agent silent, or every block taken for double talk)...
const ERLE_STALE_S = 1;
// ...and as soon as adaptation has been frozen by double talk this long, since
// a frozen filter may be one that no longer fits the room.
const ERLE_FREEZE_HOLD_S = 0.5;

// Acoustic echo canceller: a partitioned-block frequency-domain NLMS filter
// (overlap-save, the multidelay kind Speex's MDF uses) on a coarsely pre-delayed
// reference, then a residual-echo suppressor.
// - mic and ref are the same length and on the same clock; any length works.
// - The output lags the input by `latency` samples (two blocks: one to fill a
//   block, one for the suppressor's overlap-add).
// - Double talk is Geigel-style on block energies: once the filter has converged,
//   a block whose error exceeds 2x the expected residual echo freezes adaptation
//   (with a 1 s timeout, below).
// - The suppressor's gain per bin is max(0.1, 1 - 1.5 R/|E|^2), smoothed, where
//   R = residual ratio x |Y|^2 estimates the echo left after the filter.
//
// Where this departs from the plan's first sketch, and why (each was measured on
// the synthetic room in tests/js/aec.test.mjs):
// - Step size: mu = 0.5 / (newest partition's power) diverged (ERLE -76 dB within
//   32 blocks): summed over 16 partitions the effective step is 8, far outside
//   NLMS's stable range of 0 to 2. Dividing by the
//   reference power across all partitions keeps it stable, also in the gaps
//   between syllables, and Speex-style proportionate shares speed up the loud,
//   early part of the path.
// - Suppressor: with the raw echo estimate |Y|^2 in place of R it ate the caller
//   too (output 4 dB low when the caller is as loud as the echo). Scaling by the
//   residual ratio, as Speex does, leaves the caller within half a dB.
// - Double talk: compared against the raw echo estimate, a caller as loud as the
//   echo never crosses 2x, so the filter adapted on them. It compares against the
//   expected residual echo instead. That rule would freeze an empty filter
//   forever (Y = 0 makes every block look like double talk), so it only applies
//   once the filter is trusted (residual below -10 dB). 1 s without adapting
//   resets the residual estimate to 1, so the rule loosens to "error above 2x the
//   whole echo estimate": a path that got 6 dB quieter or louder (the visitor
//   changed the volume) passes it and the filter relearns in ~2-3 s, while a
//   caller 6 dB over the echo still doesn't. Left at its converged value, the
//   residual let one adapting block per timeout through, and recovery took ~10 s.
//   Dropping trust instead (back to no detection at all) let a long double talk
//   train the filter on the caller: in one measured case the linear ERLE took
//   ~4 s to come back after the caller stopped, vs ~2.5 s.
// - Readout: erleDb is the linear filter's ERLE (mic vs filter error, before the
//   suppressor), not mic vs output: the suppressor also removes non-echo, so
//   mic vs output overstated it by ~10 dB, beyond what the echo-to-noise ratio
//   allows. totalReductionDb keeps mic vs output for tests.
// - `latency` isn't in the plan's interface: callers need it to line the output
//   up with the input.
export class EchoCanceller {
  constructor({ sampleRate = 16000, frameSize = 256, tailMs = 250 } = {}) {
    if (frameSize < 2 || (frameSize & (frameSize - 1)) !== 0) {
      throw new RangeError(`EchoCanceller needs a power-of-two frameSize, got ${frameSize}`);
    }
    const N = frameSize;
    const M = 2 * N;
    this.N = N;
    this.M = M;
    this.P = Math.ceil((tailMs * sampleRate) / 1000 / N);
    this.sampleRate = sampleRate;
    const ms = (v) => Math.round((v * sampleRate) / 1000);
    this.headroom = ms(HEADROOM_MS);
    this.alignMin = ms(ALIGN_MIN_MS);
    this.alignMax = ms(ALIGN_MAX_MS);
    this.eps = this.P * M * SILENT_REF;
    this.dtTimeout = Math.round((DOUBLE_TALK_TIMEOUT_S * sampleRate) / N);
    this.erleStale = Math.round((ERLE_STALE_S * sampleRate) / N);
    this.erleFreezeHold = Math.round((ERLE_FREEZE_HOLD_S * sampleRate) / N);

    this.refLine = new Float32Array(ms(ESTIMATOR_MAX_DELAY_MS) + N);
    this.micBlock = new Float32Array(N);
    this.refBlock = new Float32Array(N);
    this.refPrev = new Float32Array(N);
    // Reference spectra, newest at xHead; partition p is (xHead + p) % P.
    this.Xre = [];
    this.Xim = [];
    this.Wre = [];
    this.Wim = [];
    for (let p = 0; p < this.P; p++) {
      this.Xre.push(new Float64Array(M));
      this.Xim.push(new Float64Array(M));
      this.Wre.push(new Float64Array(M));
      this.Wim.push(new Float64Array(M));
    }
    this.refEnergy = new Float64Array(this.P);
    this.power = new Float64Array(M); // scratch: reference power per bin, all partitions
    this.mu = new Float64Array(M);
    this.share = new Float64Array(this.P);
    this.re = new Float64Array(M);
    this.im = new Float64Array(M);
    this.re2 = new Float64Array(M);
    this.im2 = new Float64Array(M);
    this.y = new Float32Array(N);
    this.e = new Float32Array(N);
    this.yPrev = new Float32Array(N);
    this.ePrev = new Float32Array(N);
    this.gain = new Float64Array(N + 1);
    this.olaTail = new Float64Array(N);
    // Periodic sqrt-Hann: analysis x synthesis windows sum to 1 at 50% overlap.
    this.win = new Float64Array(M);
    for (let j = 0; j < M; j++) this.win[j] = Math.sin((Math.PI * j) / M);
    this.outRing = new Float32Array(4 * N);
    this.out = new Float32Array(128);
    const erleBlocks = Math.round((ERLE_WINDOW_S * sampleRate) / N);
    this.erleMic = new Float64Array(erleBlocks);
    this.erleOut = new Float64Array(erleBlocks);
    this.linMic = new Float64Array(erleBlocks);
    this.linErr = new Float64Array(erleBlocks);
    this.reset();
  }

  get latency() {
    return 2 * this.N;
  }

  // The adaptive filter's echo return loss enhancement in dB: mic energy over
  // the filter's error energy (before the residual suppressor), over the last
  // second of measured blocks. A block is measured when the agent is audible and
  // double talk isn't detected; until the filter is first trusted, double talk
  // can't be detected, so a caller talking then is measured too. null (shown as
  // a dash) before the first measured block, for a second after the last one,
  // once double talk has frozen the filter for half a second, and after the
  // filter is reset or realigned.
  get erleDb() {
    return this._erle;
  }

  // Mic over output energy (filter and suppressor together) on the same blocks,
  // for tests; unlike erleDb it keeps its last value. null before the first.
  get totalReductionDb() {
    return this._total;
  }

  reset() {
    this.estimator = new DelayEstimator({
      sampleRate: this.sampleRate,
      maxDelayMs: ESTIMATOR_MAX_DELAY_MS,
    });
    this.preDelay = 0;
    this.refLine.fill(0);
    this.lineW = 0;
    this.fill = 0;
    this.refPrev.fill(0);
    for (let p = 0; p < this.P; p++) {
      this.Xre[p].fill(0);
      this.Xim[p].fill(0);
    }
    this.xHead = 0;
    this.refEnergy.fill(0);
    this.resetFilter();
    this.yPrev.fill(0);
    this.ePrev.fill(0);
    this.gain.fill(1);
    this.olaTail.fill(0);
    // N zeros are queued ahead of the first block's output, which is the
    // overlap-add of the block before it; see process().
    this.outRing.fill(0);
    this.outR = 0;
    this.outW = this.N;
    this.prevMicE = 0;
    this.prevCounts = false;
    this._total = null;
  }

  resetFilter() {
    for (let p = 0; p < this.P; p++) {
      this.Wre[p].fill(0);
      this.Wim[p].fill(0);
    }
    this.residual = 1;
    this.trusted = false;
    this.dtRun = 0;
    // The ERLE windows restart with the filter: blocks measured on the old one
    // say nothing about the new one.
    this.erleN = 0;
    this.erleHead = 0;
    this.clearLinearErle();
  }

  clearLinearErle() {
    this.linN = 0;
    this.linHead = 0;
    this.linIdle = 0;
    this._erle = null;
  }

  // Returns the output for this input. The returned array is reused by the next call.
  process(mic, ref) {
    this.estimator.push(mic, ref);
    this.align();
    if (this.out.length < mic.length) this.out = new Float32Array(mic.length);
    const out = this.out;
    const line = this.refLine;
    const cap = line.length;
    const ring = this.outRing;
    for (let i = 0; i < mic.length; i++) {
      line[this.lineW] = ref[i];
      this.refBlock[this.fill] = line[(this.lineW - this.preDelay + cap) % cap];
      this.lineW = (this.lineW + 1) % cap;
      this.micBlock[this.fill] = mic[i];
      if (++this.fill === this.N) {
        this.processBlock();
        this.fill = 0;
      }
      out[i] = ring[this.outR];
      this.outR = (this.outR + 1) % ring.length;
    }
    return out.subarray(0, mic.length);
  }

  // Re-delays the reference when the echo's estimated delay leaves the window the
  // filter covers well, and starts the filter over.
  align() {
    const est = this.estimator.delaySamples;
    const ahead = est - this.preDelay;
    const target = Math.max(0, est - this.headroom);
    if ((ahead < this.alignMin || ahead > this.alignMax) && target !== this.preDelay) {
      this.preDelay = target;
      this.resetFilter();
    }
  }

  processBlock() {
    const { N, M, P, re, im } = this;

    // Newest reference partition: the FFT of the last two reference blocks.
    this.xHead = (this.xHead + P - 1) % P;
    const Xr0 = this.Xre[this.xHead];
    const Xi0 = this.Xim[this.xHead];
    Xr0.set(this.refPrev, 0);
    Xr0.set(this.refBlock, N);
    Xi0.fill(0);
    fft(Xr0, Xi0);
    this.refPrev.set(this.refBlock);
    this.refEnergy[this.xHead] = meanSquare(this.refBlock);
    let refActive = false;
    for (let p = 0; p < P; p++) if (this.refEnergy[p] > SILENT_REF) refActive = true;

    // Echo estimate: sum of W_p X_p, back to time; the last N samples are valid.
    re.fill(0);
    im.fill(0);
    for (let p = 0; p < P; p++) {
      const q = (this.xHead + p) % P;
      const Xr = this.Xre[q];
      const Xi = this.Xim[q];
      const Wr = this.Wre[p];
      const Wi = this.Wim[p];
      for (let k = 0; k < M; k++) {
        re[k] += Wr[k] * Xr[k] - Wi[k] * Xi[k];
        im[k] += Wr[k] * Xi[k] + Wi[k] * Xr[k];
      }
    }
    fft(re, im, true);
    let micE = 0;
    let yE = 0;
    let errE = 0;
    for (let j = 0; j < N; j++) {
      const m = this.micBlock[j];
      const yj = re[N + j];
      this.y[j] = yj;
      this.e[j] = m - yj;
      micE += m * m;
      yE += yj * yj;
      errE += (m - yj) * (m - yj);
    }

    let doubleTalk = false;
    if (refActive) {
      doubleTalk = this.trusted && errE > DOUBLE_TALK * this.residual * yE;
      if (!doubleTalk) {
        this.adapt();
        const ratio = yE > 0 ? Math.min(1, errE / yE) : 1;
        this.residual += RESIDUAL_SMOOTHING * (ratio - this.residual);
        if (this.residual < TRUSTED_BELOW) this.trusted = true;
        this.dtRun = 0;
      } else if (++this.dtRun >= this.dtTimeout) {
        // Frozen this long: perhaps the room changed rather than a caller
        // talking. Loosen the rule (see the class comment); trust stays.
        this.residual = 1;
        this.dtRun = 0;
      }
    }

    const counts = refActive && !doubleTalk;
    if (counts) this.updateLinearErle(micE, errE);
    else if (++this.linIdle >= this.erleStale || this.dtRun >= this.erleFreezeHold) this.clearLinearErle();

    const outE = this.suppress();
    // The block just emitted is the previous mic block.
    if (this.prevCounts) this.updateErle(this.prevMicE, outE);
    this.prevCounts = counts;
    this.prevMicE = micE;
  }

  updateLinearErle(micE, errE) {
    const len = this.linMic.length;
    this.linMic[this.linHead] = micE;
    this.linErr[this.linHead] = errE;
    this.linHead = (this.linHead + 1) % len;
    if (this.linN < len) this.linN++;
    this.linIdle = 0;
    let m = 0;
    let e = 0;
    for (let i = 0; i < this.linN; i++) {
      m += this.linMic[i];
      e += this.linErr[i];
    }
    if (m > 0) this._erle = 10 * Math.log10(m / Math.max(e, 1e-20));
  }

  // Constrained NLMS update of every partition from the error block.
  adapt() {
    const { N, M, P, re, im, power, mu } = this;
    const Er = this.re2;
    const Ei = this.im2;
    // The step is normalised by the power of everything the filter sees in each
    // bin: all P partitions, not just the newest. In a gap between syllables the
    // newest block is quiet while older partitions still carry speech.
    power.fill(0);
    for (let p = 0; p < P; p++) {
      const Xr = this.Xre[p];
      const Xi = this.Xim[p];
      for (let k = 0; k < M; k++) power[k] += Xr[k] * Xr[k] + Xi[k] * Xi[k];
    }
    for (let k = 0; k < M; k++) mu[k] = MU / (power[k] + this.eps);
    Er.fill(0, 0, N);
    for (let j = 0; j < N; j++) Er[N + j] = this.e[j];
    Ei.fill(0);
    fft(Er, Ei);
    this.updateShares();
    for (let p = 0; p < P; p++) {
      const q = (this.xHead + p) % P;
      const Xr = this.Xre[q];
      const Xi = this.Xim[q];
      const share = this.share[p];
      // Gradient conj(X) E, scaled per bin and partition...
      for (let k = 0; k < M; k++) {
        const g = share * mu[k];
        re[k] = g * (Xr[k] * Er[k] + Xi[k] * Ei[k]);
        im[k] = g * (Xr[k] * Ei[k] - Xi[k] * Er[k]);
      }
      // ...constrained to the first N taps, so the update stays a linear convolution.
      fft(re, im, true);
      re.fill(0, N);
      im.fill(0);
      fft(re, im);
      const Wr = this.Wre[p];
      const Wi = this.Wim[p];
      for (let k = 0; k < M; k++) {
        Wr[k] += re[k];
        Wi[k] += im[k];
      }
    }
  }

  // Proportionate step sizes (as in Speex's MDF): each partition's share of the
  // step follows the size of its weights, so the early, loud part of the echo path
  // converges faster than the quiet tail. A floor of PROPORTION_FLOOR x the largest
  // keeps every partition learning. Shares average 1, so the total step is MU.
  updateShares() {
    const { P, M, share } = this;
    let max = 0;
    let sum = 0;
    for (let p = 0; p < P; p++) {
      const Wr = this.Wre[p];
      const Wi = this.Wim[p];
      let s = 0;
      for (let k = 0; k < M; k++) s += Wr[k] * Wr[k] + Wi[k] * Wi[k];
      share[p] = Math.sqrt(s);
      if (share[p] > max) max = share[p];
    }
    for (let p = 0; p < P; p++) {
      share[p] += PROPORTION_FLOOR * max + 1e-12;
      sum += share[p];
    }
    for (let p = 0; p < P; p++) share[p] *= P / sum;
  }

  // Residual-echo suppression by weighted overlap-add over the last two blocks.
  // Emits one block of output into the ring and returns its energy.
  suppress() {
    const { N, M, re, im, win, gain } = this;
    // One FFT carries both real frames: error in re, echo estimate in im.
    for (let j = 0; j < N; j++) {
      re[j] = this.ePrev[j] * win[j];
      im[j] = this.yPrev[j] * win[j];
      re[N + j] = this.e[j] * win[N + j];
      im[N + j] = this.y[j] * win[N + j];
    }
    this.ePrev.set(this.e);
    this.yPrev.set(this.y);
    fft(re, im);
    const Or = this.re2;
    const Oi = this.im2;
    const leak = BETA * this.residual;
    for (let k = 0; k <= N; k++) {
      const c = (M - k) % M;
      const er = 0.5 * (re[k] + re[c]);
      const ei = 0.5 * (im[k] - im[c]);
      const yr = 0.5 * (im[k] + im[c]);
      const yi = 0.5 * (re[c] - re[k]);
      const e2 = er * er + ei * ei;
      let g = e2 > 0 ? 1 - (leak * (yr * yr + yi * yi)) / e2 : 1;
      if (g < GAIN_FLOOR) g = GAIN_FLOOR;
      g = GAIN_SMOOTHING * gain[k] + (1 - GAIN_SMOOTHING) * g;
      gain[k] = g;
      Or[k] = g * er;
      Oi[k] = g * ei;
      Or[c] = g * er;
      Oi[c] = -g * ei;
    }
    Oi[0] = 0;
    Oi[N] = 0;
    fft(Or, Oi, true);
    const ring = this.outRing;
    let outE = 0;
    for (let j = 0; j < N; j++) {
      const v = this.olaTail[j] + Or[j] * win[j];
      this.olaTail[j] = Or[N + j] * win[N + j];
      ring[this.outW] = v;
      this.outW = (this.outW + 1) % ring.length;
      outE += v * v;
    }
    return outE;
  }

  updateErle(micE, outE) {
    const len = this.erleMic.length;
    this.erleMic[this.erleHead] = micE;
    this.erleOut[this.erleHead] = outE;
    this.erleHead = (this.erleHead + 1) % len;
    if (this.erleN < len) this.erleN++;
    let m = 0;
    let o = 0;
    for (let i = 0; i < this.erleN; i++) {
      m += this.erleMic[i];
      o += this.erleOut[i];
    }
    if (m > 0) this._total = 10 * Math.log10(m / Math.max(o, 1e-20));
  }
}
