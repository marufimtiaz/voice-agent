import test from 'node:test';
import assert from 'node:assert/strict';

import { DelayEstimator, EchoCanceller, fft } from '../../src/voice_agent/static/js/dsp.js';

const RATE = 16000;
// Roughly what the capture worklet hands over per render quantum after 48k -> 16k.
const CHUNK = 43;

// Deterministic PRNG (mulberry32) so the synthetic signals are the same every run.
function prng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function meanSquare(x, from = 0, to = x.length) {
  let s = 0;
  for (let i = from; i < to; i++) s += x[i] * x[i];
  return s / (to - from);
}

// Speech-like noise at the given RMS: low-pass-tilted noise in "syllables" of
// 80-330 ms with random loudness, each fading in and out, and some pauses. The
// irregular envelope is what the delay estimator locks on to.
function speechLike(n, level, seed) {
  const rand = prng(seed);
  const out = new Float32Array(n);
  let i = 0;
  let tilt = 0;
  while (i < n) {
    const len = Math.round((0.08 + 0.25 * rand()) * RATE);
    const amp = rand() < 0.15 ? 0 : 0.3 + 0.7 * rand();
    for (let k = 0; k < len && i < n; k++) {
      tilt = 0.7 * tilt + (rand() * 2 - 1);
      out[i++] = amp * Math.sin((Math.PI * k) / len) * tilt;
    }
  }
  const scale = level / Math.sqrt(meanSquare(out));
  for (let k = 0; k < n; k++) out[k] *= scale;
  return out;
}

// A decaying random impulse response: 60 dB down after `rt` seconds, with the
// given total energy gain.
function roomResponse(rt, gain, seed) {
  const rand = prng(seed);
  const h = new Float32Array(Math.round(rt * RATE));
  for (let k = 0; k < h.length; k++) h[k] = (rand() * 2 - 1) * Math.exp((-6.9 * k) / h.length);
  const scale = gain / Math.sqrt(meanSquare(h) * h.length);
  for (let k = 0; k < h.length; k++) h[k] *= scale;
  return h;
}

// The mic hears ref through h, `delayMs` late, plus noise 50 dB below ref.
function echoAtMic(ref, h, delayMs, seed) {
  const d = Math.round((delayMs * RATE) / 1000);
  const rand = prng(seed);
  const noiseAmp = Math.sqrt(meanSquare(ref)) * 10 ** (-50 / 20) * Math.sqrt(3);
  const mic = new Float32Array(ref.length);
  for (let t = d; t < ref.length; t++) {
    let acc = 0;
    const kMax = Math.min(h.length, t - d + 1);
    for (let k = 0; k < kMax; k++) acc += h[k] * ref[t - d - k];
    mic[t] = acc;
  }
  for (let t = 0; t < mic.length; t++) mic[t] += (rand() * 2 - 1) * noiseAmp;
  return mic;
}

// Feeds the canceller in worklet-sized chunks. Returns the output stream and the
// erleDb readout after each chunk, indexed by the sample count at that point.
function runCanceller(aec, mic, ref) {
  const out = new Float32Array(mic.length);
  const erle = [];
  for (let i = 0; i < mic.length; i += CHUNK) {
    const end = Math.min(i + CHUNK, mic.length);
    out.set(aec.process(mic.subarray(i, end), ref.subarray(i, end)), i);
    erle.push([end, aec.erleDb]);
  }
  return { out, erle };
}

// erleDb at every half second from `fromSec` to the end.
function erleFrom(erle, fromSec) {
  const marks = [];
  for (let t = fromSec * RATE; t <= erle[erle.length - 1][0]; t += RATE / 2) {
    const [, value] = erle.find(([n]) => n >= t);
    marks.push(value);
  }
  return marks;
}

let room;
function sharedRoom() {
  if (!room) {
    const ref = speechLike(6 * RATE, 0.1, 1);
    const h = roomResponse(0.15, 0.5, 2);
    room = { ref, h, mic: echoAtMic(ref, h, 60, 3) };
  }
  return room;
}

test('test_fft_roundtrip_and_impulse', () => {
  const n = 512;
  const re = new Float64Array(n);
  const im = new Float64Array(n);
  re[0] = 1;
  fft(re, im);
  for (let k = 0; k < n; k++) {
    assert.ok(Math.abs(re[k] - 1) < 1e-12 && Math.abs(im[k]) < 1e-12, `bin ${k}: ${re[k]} + ${im[k]}i`);
  }

  const rand = prng(7);
  const x = new Float64Array(n);
  const y = new Float64Array(n);
  for (let i = 0; i < n; i++) {
    x[i] = rand() * 2 - 1;
    y[i] = rand() * 2 - 1;
  }
  re.set(x);
  im.set(y);
  fft(re, im);
  fft(re, im, true);
  for (let i = 0; i < n; i++) {
    assert.ok(Math.abs(re[i] - x[i]) < 1e-9 && Math.abs(im[i] - y[i]) < 1e-9, `sample ${i}`);
  }
});

test('test_delay_estimator_finds_120ms', () => {
  // A plain delay, so 120 ms is unambiguous. Through a reverberant room the
  // envelope peak lands later, by about the energy decay time (some 10 ms at
  // RT 150 ms); the canceller's 32 ms of headroom absorbs that.
  const ref = speechLike(4 * RATE, 0.1, 11);
  const mic = echoAtMic(ref, new Float32Array([0.5]), 120, 13);
  const est = new DelayEstimator({ sampleRate: RATE });
  for (let i = 0; i < ref.length; i += CHUNK) est.push(mic.subarray(i, i + CHUNK), ref.subarray(i, i + CHUNK));
  const ms = (est.delaySamples * 1000) / RATE;
  assert.ok(Math.abs(ms - 120) <= 10, `estimated ${ms.toFixed(1)} ms`);
});

test('test_delay_estimator_through_a_room', () => {
  // Through the RT ~150 ms room the envelope peak is biased late, never early by
  // much: up to 20 ms late is fine, since the canceller pre-delays the reference
  // to 32 ms short of the estimate.
  const ref = speechLike(4 * RATE, 0.1, 11);
  const mic = echoAtMic(ref, roomResponse(0.15, 0.5, 12), 120, 13);
  const est = new DelayEstimator({ sampleRate: RATE });
  for (let i = 0; i < ref.length; i += CHUNK) est.push(mic.subarray(i, i + CHUNK), ref.subarray(i, i + CHUNK));
  const ms = (est.delaySamples * 1000) / RATE;
  assert.ok(ms >= 115 && ms <= 140, `estimated ${ms.toFixed(1)} ms`);
});

test('test_aec_converges_on_a_synthetic_room', () => {
  const { ref, mic } = sharedRoom();
  const { erle } = runCanceller(new EchoCanceller({ sampleRate: RATE }), mic, ref);
  const marks = erleFrom(erle, 2);
  assert.ok(
    marks.every((v) => v !== null && v > 20),
    `erleDb from 2 s: ${marks.map((v) => v?.toFixed(1)).join(', ')}`,
  );
});

test('test_aec_preserves_near_end_speech', () => {
  const { ref, mic } = sharedRoom();
  const from = 3 * RATE;
  const to = 4 * RATE;
  // A caller as loud as the echo at the mic, talking over the agent from 3 s to 4 s.
  const caller = speechLike(to - from, 1, 21);
  const scale = Math.sqrt(meanSquare(mic, from, to) / meanSquare(caller));
  const near = new Float32Array(mic.length);
  for (let i = 0; i < caller.length; i++) near[from + i] = caller[i] * scale;
  const withCaller = mic.map((v, i) => v + near[i]);

  const aec = new EchoCanceller({ sampleRate: RATE });
  const { out } = runCanceller(aec, withCaller, ref);
  const lag = aec.latency;
  let on = 0;
  let oo = 0;
  let nn = 0;
  for (let t = from; t < to; t++) {
    on += out[t + lag] * near[t];
    oo += out[t + lag] * out[t + lag];
    nn += near[t] * near[t];
  }
  const corr = on / Math.sqrt(oo * nn);
  const levelDb = 10 * Math.log10(oo / nn);
  assert.ok(corr > 0.9, `correlation ${corr.toFixed(3)}`);
  assert.ok(Math.abs(levelDb) < 3, `output level ${levelDb.toFixed(2)} dB re the caller`);
});

test('test_aec_ignores_a_rhythmic_false_delay', () => {
  // On this signal the syllables come at a steady ~380 ms, so 0.75 s in the
  // envelopes correlate at 440 ms (0.96) as well as at the true ~70 ms (0.93).
  // The estimator must not realign to the alias and throw the filter away.
  const ref = speechLike(6 * RATE, 0.1, 5001);
  const mic = echoAtMic(ref, roomResponse(0.15, 0.5, 5002), 60, 5003);
  const { erle } = runCanceller(new EchoCanceller({ sampleRate: RATE }), mic, ref);
  const marks = erleFrom(erle, 2);
  assert.ok(
    marks.every((v) => v !== null && v > 20),
    `erleDb from 2 s: ${marks.map((v) => v?.toFixed(1)).join(', ')}`,
  );
});

test('test_aec_handles_bluetooth_delay', () => {
  const { ref, h } = sharedRoom();
  const mic = echoAtMic(ref, h, 300, 31);
  const { erle } = runCanceller(new EchoCanceller({ sampleRate: RATE }), mic, ref);
  // From 3 s, not 2 s: the 256 ms tail can't model a 300 ms path until the first
  // delay estimate (0.75 s), the realigned filter then needs 1-1.5 s of speech,
  // and erleDb averages energy over 1 s, so one unconverged block drags it down.
  const marks = erleFrom(erle, 3);
  assert.ok(
    marks.every((v) => v !== null && v > 18),
    `erleDb from 3 s: ${marks.map((v) => v?.toFixed(1)).join(', ')}`,
  );
});

test('test_aec_is_fast_enough', () => {
  const ref = speechLike(10 * RATE, 0.1, 41);
  const rand = prng(42);
  const mic = ref.map((v) => 0.5 * v + (rand() * 2 - 1) * 1e-4);
  const aec = new EchoCanceller({ sampleRate: RATE });
  const start = performance.now();
  runCanceller(aec, mic, ref);
  const ms = performance.now() - start;
  assert.ok(ms < 2000, `10 s of audio took ${ms.toFixed(0)} ms`);
});
