import test from 'node:test';
import assert from 'node:assert/strict';

import {
  Downsampler,
  EchoGate,
  floatToInt16,
  int16ToFloat,
  rms,
} from '../../src/voice_agent/static/js/dsp.js';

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

// Uniform white noise with the given RMS.
function noise(n, level, seed) {
  const rand = prng(seed);
  const out = new Float32Array(n);
  const amp = level * Math.sqrt(3);
  for (let i = 0; i < n; i++) out[i] = (rand() * 2 - 1) * amp;
  return out;
}

function sine(n, freq, rate, amp = 0.5) {
  const out = new Float32Array(n);
  for (let i = 0; i < n; i++) out[i] = amp * Math.sin((2 * Math.PI * freq * i) / rate);
  return out;
}

function downsampleInBlocks(signal, fromRate, block = 128) {
  const ds = new Downsampler(fromRate, 16000);
  const parts = [];
  // push() reuses its result buffer, so each block's output is copied out.
  for (let i = 0; i < signal.length; i += block) parts.push(ds.push(signal.subarray(i, i + block)).slice());
  const out = new Float32Array(parts.reduce((n, p) => n + p.length, 0));
  let o = 0;
  for (const p of parts) {
    out.set(p, o);
    o += p.length;
  }
  return out;
}

function energy(x) {
  let s = 0;
  for (let i = 0; i < x.length; i++) s += x[i] * x[i];
  return s;
}

test('test_downsampler_length_48k_to_16k', () => {
  const out = downsampleInBlocks(noise(48000, 0.1, 1), 48000);
  assert.ok(Math.abs(out.length - 16000) <= 1, `got ${out.length} samples`);
});

test('test_downsampler_length_44_1k_to_16k', () => {
  const out = downsampleInBlocks(noise(44100, 0.1, 2), 44100);
  assert.ok(Math.abs(out.length - 16000) <= 1, `got ${out.length} samples`);
});

test('test_downsampler_keeps_a_1khz_tone_and_removes_a_7_5khz_tone', () => {
  // Skip the first 0.1 s of output, where the filter is still filling.
  const settled = (x) => x.subarray(1600);

  const low = sine(48000, 1000, 48000);
  const lowOut = settled(downsampleInBlocks(low, 48000));
  const lowRatio = rms(lowOut) / rms(low);
  assert.ok(Math.abs(lowRatio - 1) <= 0.1, `1 kHz kept ${lowRatio.toFixed(3)} of its RMS`);

  const high = sine(48000, 7500, 48000);
  const highOut = settled(downsampleInBlocks(high, 48000));
  const highRatio = rms(highOut) / rms(high);
  assert.ok(highRatio < 0.1, `7.5 kHz kept ${highRatio.toFixed(3)} of its RMS`);
});

test('test_float_to_int16_clips', () => {
  const out = floatToInt16(new Float32Array([1.5, -2, 0.5]));
  assert.ok(out instanceof Int16Array);
  assert.equal(out[0], 32767);
  assert.ok(out[1] === -32768 || out[1] === -32767, `got ${out[1]}`);
  assert.ok(out[2] >= 16383 && out[2] <= 16384, `got ${out[2]}`);
});

test('test_int16_to_float_divides_by_32768', () => {
  const out = int16ToFloat(new Int16Array([-32768, 0, 16384]));
  assert.ok(out instanceof Float32Array);
  assert.deepEqual(Array.from(out), [-1, 0, 0.5]);
});

test('test_rms', () => {
  assert.equal(rms(new Float32Array([3, -3, 3, -3])), 3);
  assert.equal(rms(new Float32Array(0)), 0);
});

// --- Echo gate --------------------------------------------------------------

const RATE = 16000;
const FRAME = 512;
const FRAMES = Math.ceil((3 * RATE) / FRAME); // 3 s
const N = FRAMES * FRAME;
const ECHO_DELAY = 0.08 * RATE; // 80 ms
const ECHO_GAIN = 0.4;
const REF_LEVEL = 0.1;

// Speech-like agent audio: noise bursts, 300 ms on, 300 ms off.
function agentBursts() {
  const ref = noise(N, REF_LEVEL, 10);
  const half = 0.3 * RATE;
  for (let i = 0; i < N; i++) if (Math.floor(i / half) % 2 === 1) ref[i] = 0;
  return ref;
}

// The microphone hears the agent 80 ms late at 0.4x, plus a noise floor 50 dB below.
function echoOf(ref) {
  const floor = noise(N, ECHO_GAIN * REF_LEVEL * 10 ** (-50 / 20), 11);
  const mic = new Float32Array(N);
  for (let i = 0; i < N; i++) {
    mic[i] = (i >= ECHO_DELAY ? ECHO_GAIN * ref[i - ECHO_DELAY] : 0) + floor[i];
  }
  return mic;
}

// Runs the gate frame by frame; returns the output and, per frame, whether it passed unchanged.
function runGate(mic, ref) {
  const gate = new EchoGate({ frameSize: FRAME, sampleRate: RATE });
  const out = new Float32Array(N);
  const passed = [];
  for (let f = 0; f < FRAMES; f++) {
    const m = mic.subarray(f * FRAME, (f + 1) * FRAME);
    const o = gate.process(m, ref.subarray(f * FRAME, (f + 1) * FRAME));
    out.set(o, f * FRAME);
    const same = o.every((v, i) => v === m[i]);
    assert.equal(gate.attenuating, !same, `frame ${f}: attenuating flag disagrees with output`);
    passed.push(same);
  }
  return { out, passed };
}

test('test_echo_only_is_attenuated_after_warmup', () => {
  const ref = agentBursts();
  const mic = echoOf(ref);
  const { out } = runGate(mic, ref);

  const from = Math.ceil(RATE / FRAME) * FRAME; // first frame boundary after 1 s
  const reductionDb =
    10 * Math.log10(energy(mic.subarray(from)) / energy(out.subarray(from)));
  assert.ok(reductionDb >= 25, `echo reduced by only ${reductionDb.toFixed(1)} dB`);
});

test('test_near_end_speech_over_echo_passes', () => {
  const ref = agentBursts();
  const mic = echoOf(ref);
  // An independent caller clearly talking over the agent: 6 dB above the echo's
  // RMS during agent speech.
  const caller = noise(N, ECHO_GAIN * REF_LEVEL * 10 ** (6 / 20), 12);
  const start = 1.5 * RATE;
  const end = 2.5 * RATE;
  for (let i = start; i < end; i++) mic[i] += caller[i];

  const { passed } = runGate(mic, ref);
  const window = [];
  for (let f = 0; f < FRAMES; f++) {
    if (f * FRAME >= start && (f + 1) * FRAME <= end) window.push(passed[f]);
  }
  const share = window.filter(Boolean).length / window.length;
  assert.ok(share >= 0.8, `only ${(share * 100).toFixed(0)}% of caller frames passed`);
});

// Share of the frames wholly inside [start, end) samples that passed.
function passedShare(passed, start, end) {
  const window = [];
  for (let f = 0; f < FRAMES; f++) {
    if (f * FRAME >= start && (f + 1) * FRAME <= end) window.push(passed[f]);
  }
  return window.filter(Boolean).length / window.length;
}

test('test_caller_barging_in_early_in_the_first_reply_passes', () => {
  // The same caller as above, but half a second into the agent's first reply,
  // while the gate is still learning the echo path. A coupling that starts at
  // 1 and creeps down at 5% a frame mutes them by 30 dB for 2-4 s.
  const ref = agentBursts();
  const mic = echoOf(ref);
  const caller = noise(N, ECHO_GAIN * REF_LEVEL * 10 ** (6 / 20), 12);
  const start = 0.5 * RATE;
  const end = 1.1 * RATE;
  for (let i = start; i < end; i++) mic[i] += caller[i];

  const { passed } = runGate(mic, ref);
  const share = passedShare(passed, start, end);
  assert.ok(share >= 0.8, `only ${(share * 100).toFixed(0)}% of caller frames passed`);
});

test('test_echo_alone_never_passes_in_the_first_second', () => {
  // Learning faster must not let the raw echo through before the gate has
  // measured it: that is the agent cutting itself off on its first reply.
  for (const gain of [ECHO_GAIN, 1]) {
    const ref = agentBursts();
    const mic = echoOf(ref).map((v) => (v * gain) / ECHO_GAIN);
    const { passed } = runGate(mic, ref);
    const share = passedShare(passed, 0, RATE);
    assert.equal(share, 0, `echo at ${gain}x: ${(share * 100).toFixed(0)}% of frames passed`);
  }
});

test('test_gate_passes_everything_when_agent_silent', () => {
  const mic = noise(N, 0.05, 20);
  const ref = new Float32Array(N);
  const { out, passed } = runGate(mic, ref);
  assert.deepEqual(Array.from(out), Array.from(mic));
  assert.ok(passed.every(Boolean));
});

test('echo_gate_reset_forgets_coupling_and_reference_history', () => {
  const gate = new EchoGate({ frameSize: 512, sampleRate: 16000 });
  const ref = new Float32Array(512).fill(0.1);
  const quiet = new Float32Array(512).fill(0.0001);
  for (let i = 0; i < 200; i++) gate.process(quiet, ref);
  assert.ok(gate.coupling < 0.01);
  gate.reset();
  assert.equal(gate.coupling, 1);
  assert.ok(gate.history.every((v) => v === 0));
  // With no reference history, a frame with silent reference passes untouched.
  const out = gate.process(new Float32Array(512).fill(0.2), new Float32Array(512));
  assert.equal(out[0], new Float32Array([0.2])[0]);
});

test('downsampler_push_reuses_its_output_buffer', () => {
  // It runs every render quantum on the audio thread: no allocation per call.
  const ds = new Downsampler(48000, 16000);
  const block = new Float32Array(128).fill(0.25);
  const a = ds.push(block);
  const b = ds.push(block);
  assert.ok(a.length > 0 && b.length > 0);
  assert.equal(a.buffer, b.buffer);
});
