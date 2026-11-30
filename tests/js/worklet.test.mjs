import test from 'node:test';
import assert from 'node:assert/strict';

import { int16ToFloat, rms } from '../../src/voice_agent/static/js/dsp.js';

const SAMPLE_RATE = 48000;
const BLOCK = 128;

// Stub the AudioWorkletGlobalScope globals, then load the worklet once.
let Processor;
globalThis.sampleRate = SAMPLE_RATE;
globalThis.currentTime = 0;
globalThis.AudioWorkletProcessor = class {
  constructor() {
    this.port = { posted: [], postMessage: (msg) => this.port.posted.push(msg) };
  }
};
globalThis.registerProcessor = (name, cls) => {
  assert.equal(name, 'capture');
  Processor = cls;
};
await import('../../src/voice_agent/static/js/capture-worklet.js');

function makeProcessor() {
  return new Processor({ processorOptions: { targetRate: 16000, frameSize: 512 } });
}

function tone(freq, seconds, amp = 0.5) {
  const x = new Float32Array(Math.round(seconds * SAMPLE_RATE));
  for (let i = 0; i < x.length; i++) x[i] = amp * Math.sin((2 * Math.PI * freq * i) / SAMPLE_RATE);
  return x;
}

// Feed signals through process() in 128-frame blocks. ref may be null (no input).
function run(proc, mic, ref) {
  for (let off = 0; off + BLOCK <= mic.length; off += BLOCK) {
    globalThis.currentTime = off / SAMPLE_RATE;
    const inputs = [
      [mic.subarray(off, off + BLOCK)],
      ref ? [ref.subarray(off, off + BLOCK)] : [],
    ];
    assert.equal(proc.process(inputs, [[new Float32Array(BLOCK)]]), true);
  }
  return proc.port.posted.filter((m) => m.type === 'frame');
}

test('worklet posts 512-sample int16 frames', () => {
  const proc = makeProcessor();
  const frames = run(proc, tone(440, 1), tone(300, 1));
  assert.equal(frames.length, 31);
  for (const f of frames) assert.equal(f.pcm.byteLength, 1024);
});

test('worklet treats a missing reference as silence', () => {
  const proc = makeProcessor();
  const frames = run(proc, tone(440, 1, 0.5), null);
  assert.equal(frames.length, 31);
  // Skip the first frame (filter warm-up); the tone must pass unattenuated.
  const level = rms(int16ToFloat(new Int16Array(frames[10].pcm)));
  assert.ok(Math.abs(level - 0.5 / Math.SQRT2) < 0.02, `rms ${level}`);
});

test('worklet reports levels at most every 50 ms', () => {
  const proc = makeProcessor();
  run(proc, tone(440, 1), null);
  const levels = proc.port.posted.filter((m) => m.type === 'level');
  assert.ok(levels.length > 0 && levels.length <= 20, `levels ${levels.length}`);
  assert.ok(levels.every((l) => l.mic >= 0 && l.ref === 0));
});

test('worklet treats an empty mic input as silence and keeps producing frames', () => {
  const proc = makeProcessor();
  const ref = tone(300, 1);
  for (let off = 0; off + BLOCK <= ref.length; off += BLOCK) {
    globalThis.currentTime = off / SAMPLE_RATE;
    const inputs = [[], [ref.subarray(off, off + BLOCK)]];
    assert.equal(proc.process(inputs, [[new Float32Array(BLOCK)]]), true);
  }
  assert.equal(proc.port.posted.filter((m) => m.type === 'frame').length, 31);
  // Both inputs empty still advance the stream.
  const p2 = makeProcessor();
  for (let i = 0; i < 64; i++) p2.process([[], []], [[new Float32Array(BLOCK)]]);
  assert.equal(p2.port.posted.filter((m) => m.type === 'frame').length, 5);
});

// ---------- Echo cancellation mode ----------

// Deterministic PRNG (mulberry32), as in aec.test.mjs.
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

// Speech-like noise at 48 kHz: low-pass-tilted noise in syllables of 80-330 ms
// with random loudness and some pauses, so the delay estimator has an envelope
// to lock on to.
function speechLike(seconds, level, seed) {
  const rand = prng(seed);
  const n = Math.round(seconds * SAMPLE_RATE);
  const out = new Float32Array(n);
  let i = 0;
  let tilt = 0;
  while (i < n) {
    const len = Math.round((0.08 + 0.25 * rand()) * SAMPLE_RATE);
    const amp = rand() < 0.15 ? 0 : 0.3 + 0.7 * rand();
    for (let k = 0; k < len && i < n; k++) {
      tilt = 0.9 * tilt + (rand() * 2 - 1);
      out[i++] = amp * Math.sin((Math.PI * k) / len) * tilt;
    }
  }
  const scale = level / Math.sqrt(meanSquare(out));
  for (let k = 0; k < n; k++) out[k] *= scale;
  return out;
}

// The speaker heard at the mic: a direct path 60 ms late and a few reflections.
const ECHO_PATH = [
  [0.06, 0.5],
  [0.071, -0.2],
  [0.083, 0.12],
  [0.102, -0.07],
  [0.13, 0.04],
];

function echoOf(ref) {
  const mic = new Float32Array(ref.length);
  for (const [delay, gain] of ECHO_PATH) {
    const d = Math.round(delay * SAMPLE_RATE);
    for (let t = d; t < ref.length; t++) mic[t] += gain * ref[t - d];
  }
  return mic;
}

function setMode(proc, aec) {
  proc.port.onmessage({ data: { type: 'mode', aec } });
}

// Mean square of the frames' samples from `fromSec` on (frames are 32 ms at 16 kHz).
function frameEnergy(frames, fromSec) {
  const first = Math.ceil((fromSec * 16000) / 512);
  let s = 0;
  let n = 0;
  for (const f of frames.slice(first)) {
    const x = int16ToFloat(new Int16Array(f.pcm));
    for (let i = 0; i < x.length; i++) s += x[i] * x[i];
    n += x.length;
  }
  return s / n;
}

test('test_worklet_ours_mode_reduces_echo', () => {
  const ref = speechLike(4, 0.1, 1);
  const mic = echoOf(ref);
  const proc = makeProcessor();
  setMode(proc, 'ours');
  const frames = run(proc, mic, ref);
  const micE = meanSquare(mic, 2 * SAMPLE_RATE);
  const outE = frameEnergy(frames, 2);
  const db = 10 * Math.log10(micE / outE);
  assert.ok(db >= 18, `echo reduced by ${db.toFixed(1)} dB`);
});

test('test_worklet_ours_mode_passes_a_quiet_caller_over_the_echo', () => {
  // The case our canceller is for: on speakers, a caller 10 dB below the echo.
  // The gate alone (browser mode, here with no browser canceller in front) can't
  // separate them: it passes the echo along with the caller, or attenuates both.
  // With the echo cancelled first, what's left is the caller.
  const ref = speechLike(5, 0.1, 2);
  const echo = echoOf(ref);
  const from = 3 * SAMPLE_RATE;
  const caller = new Float32Array(ref.length);
  caller.set(speechLike(2, Math.sqrt(meanSquare(echo, from) / 10), 3), from);
  const mic = echo.map((v, i) => v + caller[i]);
  const callerE = meanSquare(caller, from);

  const levelDb = (mode) => {
    const proc = makeProcessor();
    setMode(proc, mode);
    const frames = run(proc, mic, ref);
    return 10 * Math.log10(frameEnergy(frames, 3.1) / callerE);
  };
  const ours = levelDb('ours');
  const browser = levelDb('browser');
  assert.ok(Math.abs(ours) < 3, `ours: output ${ours.toFixed(1)} dB re the caller`);
  assert.ok(Math.abs(browser) > 6, `browser: output ${browser.toFixed(1)} dB re the caller`);
});

// Runs a fresh processor in `mode` over mic/ref, noting per frame whether the
// gate let it through while the agent was audible.
function runWatchingTheGate(mode, mic, ref) {
  const proc = makeProcessor();
  setMode(proc, mode);
  const passed = [];
  const process = proc.gate.process.bind(proc.gate);
  proc.gate.process = (m, r) => {
    const out = process(m, r);
    passed.push(!proc.gate.attenuating && proc.gate.history.some((e) => e > 1e-6));
    return out;
  };
  return { frames: run(proc, mic, ref), passed };
}

for (const [start, callerDb] of [
  [0.5, 6],
  [0.75, 0],
]) {
  test(`test_worklet_ours_mode_lets_a_caller_barge_in_${start}s_into_the_first_reply_${callerDb}db`, () => {
    // The agent's first reply in a call, on speakers. Before the gate has
    // measured the echo it assumes the worst, but once our canceller has it
    // under control the caller must get through, not only 2-4 s in.
    const ref = speechLike(start + 0.6, 0.1, 6);
    const echo = echoOf(ref);
    const from = Math.round(start * SAMPLE_RATE);
    const caller = new Float32Array(ref.length);
    caller.set(speechLike(0.6, Math.sqrt(meanSquare(echo) * 10 ** (callerDb / 10)), 7), from);
    const mic = echo.map((v, i) => v + caller[i]);

    const { frames } = runWatchingTheGate('ours', mic, ref);
    const db = 10 * Math.log10(frameEnergy(frames, start + 0.05) / meanSquare(caller, from + 0.05 * SAMPLE_RATE));
    assert.ok(db > -10, `the caller came out at ${db.toFixed(1)} dB`);
  });
}

test('test_worklet_ours_mode_keeps_echo_alone_out_in_the_first_second', () => {
  // The other side of it: in the first second our filter is still converging,
  // and none of the echo may pass as the caller talking over the agent, even
  // with the speaker as loud at the mic as the agent's own signal.
  for (const gain of [1, 2]) {
    const ref = speechLike(1, 0.1, 8);
    const mic = echoOf(ref).map((v) => v * gain);
    const { frames, passed } = runWatchingTheGate('ours', mic, ref);
    assert.equal(passed.filter(Boolean).length, 0, `echo at ${gain}x: frames passed`);
    const db = 10 * Math.log10(meanSquare(mic, 0.1 * SAMPLE_RATE) / frameEnergy(frames, 0.1));
    assert.ok(db >= 30, `echo at ${gain}x reduced by ${db.toFixed(1)} dB`);
  }
});

test('test_worklet_posts_erle_in_ours_mode_only', () => {
  const ref = speechLike(3, 0.1, 4);
  const mic = echoOf(ref);

  const browser = makeProcessor();
  setMode(browser, 'browser');
  run(browser, mic, ref);
  assert.equal(browser.port.posted.filter((m) => m.type === 'erle').length, 0);

  const ours = makeProcessor();
  setMode(ours, 'ours');
  run(ours, mic, ref);
  const erle = ours.port.posted.filter((m) => m.type === 'erle');
  // At most one every 250 ms: no more than 12 in 3 s.
  assert.ok(erle.length > 0 && erle.length <= 12, `erle posts ${erle.length}`);
  const last = erle[erle.length - 1].db;
  assert.ok(typeof last === 'number' && last > 10, `last erle ${last}`);

  // Switching back to the browser's canceller stops the posts.
  const before = ours.port.posted.length;
  setMode(ours, 'browser');
  run(ours, mic, ref);
  assert.equal(ours.port.posted.slice(before).filter((m) => m.type === 'erle').length, 0);
});

// Feeds mic/ref from `fromSec` to `toSec` (continuing a run), returning the frames posted meanwhile.
function runSpan(proc, mic, ref, fromSec, toSec) {
  const before = proc.port.posted.length;
  const start = Math.round(fromSec * SAMPLE_RATE);
  const stop = Math.round(toSec * SAMPLE_RATE);
  for (let off = start; off + BLOCK <= stop; off += BLOCK) {
    globalThis.currentTime = off / SAMPLE_RATE;
    proc.process([[mic.subarray(off, off + BLOCK)], [ref.subarray(off, off + BLOCK)]], [[new Float32Array(BLOCK)]]);
  }
  return proc.port.posted.slice(before).filter((m) => m.type === 'frame');
}

// Echo removed (dB) by the frames posted from `fromSec` to `toSec`, given that
// `frames` started at `baseSec`.
function reductionDb(mic, frames, baseSec, fromSec, toSec) {
  const first = Math.ceil(((fromSec - baseSec) * 16000) / 512);
  const last = Math.floor(((toSec - baseSec) * 16000) / 512);
  let s = 0;
  let n = 0;
  for (const f of frames.slice(first, last)) {
    const x = int16ToFloat(new Int16Array(f.pcm));
    for (let i = 0; i < x.length; i++) s += x[i] * x[i];
    n += x.length;
  }
  return 10 * Math.log10(meanSquare(mic, fromSec * SAMPLE_RATE, toSec * SAMPLE_RATE) / (s / n));
}

test('test_worklet_switching_ours_to_browser_mid_reply_keeps_the_gate_working', () => {
  // The worst case of this switch: the gate learned its coupling on our
  // canceller's tiny residual, then the raw echo arrives at full level (a
  // browser canceller that removes little). Without a reset the gate takes all
  // of it for the caller talking over the agent and passes it: 0.3 dB here.
  // Reset, it does what a fresh gate does with raw echo. (The gate alone can't
  // remove 20 dB of raw echo; M1 relies on a browser canceller in front, and
  // call.js only switches the worklet once the mic has it on.)
  const ref = speechLike(7, 0.1, 5);
  const mic = echoOf(ref);
  const proc = makeProcessor();
  setMode(proc, 'ours');
  runSpan(proc, mic, ref, 0, 4);
  setMode(proc, 'browser');
  const frames = runSpan(proc, mic, ref, 4, 7);
  const db = reductionDb(mic, frames, 4, 4.5, 7);
  assert.ok(db >= 5, `echo after the switch reduced by ${db.toFixed(1)} dB`);
});

test('test_worklet_switching_browser_to_ours_mid_reply_keeps_the_echo_out', () => {
  // In 'browser' mode the mic hears the echo 20 dB down (the browser's canceller);
  // after the switch it hears all of it while our filter starts from scratch.
  // A coupling learned on the quiet echo would pass the loud one as talk-over;
  // reset, the gate holds it while the filter converges (8 dB without the reset).
  const ref = speechLike(7, 0.1, 5);
  const raw = echoOf(ref);
  const mic = raw.map((v, i) => (i < 4 * SAMPLE_RATE ? 0.1 * v : v));
  const proc = makeProcessor();
  setMode(proc, 'browser');
  runSpan(proc, mic, ref, 0, 4);
  setMode(proc, 'ours');
  const frames = runSpan(proc, mic, ref, 4, 7);
  const db = reductionDb(mic, frames, 4, 4, 5);
  assert.ok(db >= 20, `echo in the first second after the switch reduced by ${db.toFixed(1)} dB`);
});

test('test_worklet_resets_the_gate_on_a_real_mode_change_only', () => {
  const proc = makeProcessor();
  setMode(proc, 'ours');
  proc.gate.coupling = 1e-3;
  setMode(proc, 'ours'); // no change: keep what it learned
  assert.equal(proc.gate.coupling, 1e-3);
  setMode(proc, 'browser');
  assert.equal(proc.gate.coupling, 1);
  proc.gate.coupling = 0.2;
  setMode(proc, 'ours');
  assert.equal(proc.gate.coupling, 1);
});

// Runs `from` for 4 s of an agent reply (well past the gate's warm-up), switches
// to `to`, and returns the level (dB) of a caller as loud as the raw echo, who
// starts `after` s after the switch, in what's posted from 50 ms into their
// talk. In 'browser' mode the browser's canceller takes the echo 20 dB down; in
// 'ours' the mic hears all of it.
function callerLevelAfterSwitch(from, to, after) {
  const at = 4;
  const ref = speechLike(at + after + 0.6, 0.1, 9);
  const raw = echoOf(ref);
  const start = Math.round((at + after) * SAMPLE_RATE);
  const caller = new Float32Array(ref.length);
  caller.set(speechLike(0.6, Math.sqrt(meanSquare(raw)), 10), start);
  const echoGain = (mode) => (mode === 'browser' ? 0.1 : 1);
  const mic = raw.map((v, i) => echoGain(i < at * SAMPLE_RATE ? from : to) * v + caller[i]);
  const proc = makeProcessor();
  setMode(proc, from);
  runSpan(proc, mic, ref, 0, at);
  setMode(proc, to);
  const frames = runSpan(proc, mic, ref, at, ref.length / SAMPLE_RATE);
  return 10 * Math.log10(frameEnergy(frames, after + 0.05) / meanSquare(caller, start + 0.05 * SAMPLE_RATE));
}

for (const [from, to, after] of [
  ['browser', 'ours', 0.75],
  ['ours', 'browser', 0.5],
]) {
  test(`test_worklet_lets_a_caller_barge_in_${after}s_after_a_switch_from_${from}_to_${to}`, () => {
    // A switch of canceller resets the gate, so it assumes the worst again. Its
    // warm-up must start over too: spent at the start of the call, it would leave
    // the coupling at 1 to come down slowly, and a caller talking over the agent
    // in the seconds after the switch would be held 30 dB down.
    const db = callerLevelAfterSwitch(from, to, after);
    assert.ok(db > -10, `the caller came out at ${db.toFixed(1)} dB`);
  });
}
