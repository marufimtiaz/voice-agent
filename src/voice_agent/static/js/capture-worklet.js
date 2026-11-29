// Microphone capture worklet. inputs[0] is the mic, inputs[1] the echo reference
// (the playback bus). Both are downsampled to targetRate and posted as
// little-endian Int16 PCM in frameSize frames.
//
// Two modes, switched by a {type: 'mode', aec} message (or processorOptions.aec):
// - 'ours': our EchoCanceller removes the echo first (the mic is captured with
//   the browser's echo cancellation off), then the echo gate catches what's
//   left. Posts {type: 'erle', db} (the filter's linear ERLE, null when there's
//   nothing to measure) at most every ERLE_INTERVAL_S.
// - 'browser': the browser cancels the echo; only the gate runs (M1).
import { Downsampler, EchoCanceller, EchoGate, floatToInt16, rms } from './dsp.js';

const LEVEL_INTERVAL_S = 0.05;
const ERLE_INTERVAL_S = 0.25;
const AEC_BLOCK = 256;

class CaptureProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const { targetRate = 16000, frameSize = 512, aec = 'ours' } = options?.processorOptions ?? {};
    this.frameSize = frameSize;
    this.micDown = new Downsampler(sampleRate, targetRate);
    this.refDown = new Downsampler(sampleRate, targetRate);
    this.gate = new EchoGate({ frameSize, sampleRate: targetRate });
    this.aec = new EchoCanceller({ sampleRate: targetRate, frameSize: AEC_BLOCK });
    // The canceller's output lags its input; the gate gets the reference
    // delayed to match.
    this.refDelay = new Float32Array(this.aec.latency);
    this.refDelayAt = 0;
    this.micFrame = new Float32Array(frameSize);
    this.refFrame = new Float32Array(frameSize);
    this.filled = 0;
    this.silence = new Float32Array(128);
    this.lastLevel = -Infinity;
    this.lastErle = -Infinity;
    this.setMode(aec);
    this.port.onmessage = ({ data }) => {
      if (data?.type === 'mode') this.setMode(data.aec);
    };
  }

  setMode(aec) {
    const ours = aec !== 'browser';
    if (ours === this.ours) return;
    const first = this.ours === undefined;
    this.ours = ours;
    // The gate's coupling was learned on what the old mode left of the echo
    // (our canceller's residual is ~30 dB below the browser-cancelled echo):
    // start it over, or the louder echo passes as talk-over.
    if (!first) this.gate.reset();
    if (ours) {
      // Whatever the filter learned last time is stale: the echo path, and the
      // browser's processing in front of it, have changed since.
      this.aec.reset();
      this.refDelay.fill(0);
      this.lastErle = -Infinity;
    }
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
    let m = this.micDown.push(mic);
    let r = this.refDown.push(ref);
    if (this.ours) {
      // The canceller works in AEC_BLOCK blocks internally and returns as many
      // samples as it's given, `latency` behind.
      m = this.aec.process(m, r);
      r = this.delayRef(r);
      this.postErle();
    }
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

  // Replaces each sample of r (in place) with the one from `latency` samples ago.
  delayRef(r) {
    const line = this.refDelay;
    for (let i = 0; i < r.length; i++) {
      const v = line[this.refDelayAt];
      line[this.refDelayAt] = r[i];
      r[i] = v;
      this.refDelayAt = (this.refDelayAt + 1) % line.length;
    }
    return r;
  }

  postErle() {
    if (currentTime - this.lastErle < ERLE_INTERVAL_S) return;
    this.lastErle = currentTime;
    this.port.postMessage({ type: 'erle', db: this.aec.erleDb });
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
