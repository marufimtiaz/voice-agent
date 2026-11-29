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
