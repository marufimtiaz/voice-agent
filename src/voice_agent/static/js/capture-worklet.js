// Microphone capture worklet. inputs[0] is the mic, inputs[1] the echo reference
// (the playback bus). Both are downsampled to targetRate, run through the echo
// gate in frameSize chunks, and posted as little-endian Int16 PCM.
import { Downsampler, EchoGate, floatToInt16, rms } from './dsp.js';

const LEVEL_INTERVAL_S = 0.05;

class CaptureProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const { targetRate = 16000, frameSize = 512 } = options?.processorOptions ?? {};
    this.frameSize = frameSize;
    this.micDown = new Downsampler(sampleRate, targetRate);
    this.refDown = new Downsampler(sampleRate, targetRate);
    this.gate = new EchoGate({ frameSize, sampleRate: targetRate });
    this.micFrame = new Float32Array(frameSize);
    this.refFrame = new Float32Array(frameSize);
    this.filled = 0;
    this.silence = new Float32Array(128);
    this.lastLevel = -Infinity;
  }

  process(inputs) {
    // Either input may be empty (no source connected yet): treat it as silence
    // so the frame stream and the mic/ref alignment never pause.
    let mic = inputs[0]?.[0];
    let ref = inputs[1]?.[0];
    const n = mic?.length || ref?.length || 128;
    if (!mic || mic.length !== n) mic = this.silenceOf(n);
    if (!ref || ref.length !== n) ref = this.silenceOf(n);
    // Same input length and rate, so both downsamplers yield the same count.
    const m = this.micDown.push(mic);
    const r = this.refDown.push(ref);
    for (let i = 0; i < m.length; i++) {
      this.micFrame[this.filled] = m[i];
      this.refFrame[this.filled] = r[i];
      if (++this.filled === this.frameSize) {
        this.filled = 0;
        this.emit();
      }
    }
    return true;
  }

  silenceOf(n) {
    if (this.silence.length !== n) this.silence = new Float32Array(n);
    return this.silence;
  }

  emit() {
    const out = this.gate.process(this.micFrame, this.refFrame);
    const pcm = floatToInt16(out).buffer;
    this.port.postMessage({ type: 'frame', pcm }, [pcm]);
    if (currentTime - this.lastLevel >= LEVEL_INTERVAL_S) {
      this.lastLevel = currentTime;
      this.port.postMessage({ type: 'level', mic: rms(out), ref: rms(this.refFrame) });
    }
  }
}

registerProcessor('capture', CaptureProcessor);
