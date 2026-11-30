// One live call: microphone -> capture worklet -> /media-stream, and the agent's
// audio back through a playback bus that also feeds the worklet as the echo
// reference. Everything the page shows goes through dispatch().
import { int16ToFloat, rms } from './dsp.js';
import { lineBusyReason } from './state.js';

const SERVER_RATE = 16000;
const FRAME_SIZE = 512;
const WORKLET_URL = '/static/js/capture-worklet.js';

// getUserMedia failures, as the error reasons in state.js. A missing
// navigator.mediaDevices (an insecure origin) throws a TypeError; start()
// checks for that up front, but a TypeError still means the same thing.
export function micErrorReason(err) {
  if (err instanceof TypeError) return 'insecure';
  switch (err?.name) {
    case 'NotFoundError':
    case 'OverconstrainedError':
      return 'no_mic';
    case 'NotReadableError': // another app holds the device
    case 'AbortError':
      return 'mic_busy';
    default:
      return 'mic_denied';
  }
}

// What the page says when an echo canceller switch can't get the mic it needs.
const SWITCH_FAILED_NOTE = {
  ours: "Couldn't switch to the browser's echo canceller, so ours is still on.",
  browser: "Couldn't switch to our echo canceller, so the browser's is still on.",
};

// Capture constraints for an echo canceller mode. 'browser' keeps all of the
// browser's processing on (M1). 'ours' (our EchoCanceller in the worklet)
// turns the browser's canceller off, since two cancellers fight each other,
// and its gain control and noise suppression with it. In the browser's own
// pipeline those run after its canceller; here they would run before ours, on
// the mic with the full echo in it. Gain control rides the level up and down
// between turns, and noise suppression applies a gain per frequency that keeps
// moving: either way the echo path our linear filter is learning keeps
// changing, which it reads as double talk and stops adapting. Steady
// background noise costs less: the server's VAD and Whisper cope with it.
export function micConstraints(mode) {
  const browser = mode === 'browser';
  return {
    audio: {
      echoCancellation: browser,
      noiseSuppression: browser,
      autoGainControl: browser,
    },
  };
}

// Whether a track's echoCancellation is what `mode` asks for. A browser that
// doesn't report the setting is taken at its word.
function inMode(track, mode) {
  const actual = track?.getSettings?.().echoCancellation;
  return actual === undefined || actual === micConstraints(mode).audio.echoCancellation;
}

// Int16 PCM (host order, little-endian on every target) -> base64.
export function encodePcm(buffer) {
  const bytes = new Uint8Array(buffer);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  }
  return btoa(bin);
}

// base64 Int16LE from the server -> Float32 samples.
export function decodePcm(b64) {
  const bin = atob(b64);
  const view = new DataView(new ArrayBuffer(bin.length));
  for (let i = 0; i < bin.length; i++) view.setUint8(i, bin.charCodeAt(i));
  const pcm = new Int16Array(bin.length >> 1);
  for (let i = 0; i < pcm.length; i++) pcm[i] = view.getInt16(i * 2, true);
  return int16ToFloat(pcm);
}

export class Call {
  // onLevels receives { caller } or { agent }: an RMS level (0..1) each time
  // one is measured. onCut fires when the server cuts the agent off. aecMode is
  // the echo canceller to start with: 'ours' or 'browser' (see setAecMode).
  // onAecMode fires when a switch fails and the mode goes back.
  constructor({ dispatch, onLevels = () => {}, onCut = () => {}, onAecMode = () => {}, aecMode = 'ours' }) {
    this.dispatch = dispatch;
    this.onLevels = onLevels;
    this.onCut = onCut;
    this.onAecMode = onAecMode;
    this.resumeButton = document.getElementById('resumeAudio');
    this.ended = false;
    this.sources = new Set();
    this.nextStartTime = 0;
    this.playing = false;
    this.audioBlocked = false;
    this.meterFrame = null;
    this.aecMode = aecMode; // the mode asked for
    this.micMode = aecMode; // the mode the mic (and so the worklet) is actually in
    this.track = null;
    this.switching = null; // the mic switch under way, if any
    this.resume = this.resume.bind(this);
  }

  // Call straight from the click handler: everything before the getUserMedia
  // await runs inside the user's gesture, which iOS needs to unlock audio.
  async start() {
    this.dispatch({ event: 'call', phase: 'connecting' });

    const ctx = new AudioContext(); // native rate: Firefox won't mix a mic into any other
    this.ctx = ctx;
    const audio = document.createElement('audio');
    audio.autoplay = true;
    audio.setAttribute('playsinline', '');
    // The OS can pause it (an iOS route change or interruption): offer the tap.
    audio.onpause = () => this.onAudioPause();
    this.audio = audio;
    ctx.resume().then(() => this.showResume(), () => {});
    audio.play().catch(() => {}); // no source yet; this only unlocks the element
    ctx.onstatechange = () => this.showResume();
    this.resumeButton?.addEventListener('click', this.resume);

    // Over plain http (other than localhost) there is no navigator.mediaDevices:
    // nothing to allow, the page has to be opened over HTTPS.
    if (globalThis.isSecureContext === false || !navigator.mediaDevices?.getUserMedia) {
      this.end('insecure');
      return;
    }

    const mode = this.aecMode;
    try {
      this.stream = await navigator.mediaDevices.getUserMedia(micConstraints(mode));
    } catch (err) {
      console.warn('getUserMedia failed:', err);
      this.end(micErrorReason(err));
      return;
    }
    if (this.ended) {
      // Hung up while the permission prompt was open.
      this.stream.getTracks().forEach((t) => t.stop());
      return;
    }
    this.micMode = mode;
    this.watchTrack(this.stream.getAudioTracks()[0]);

    try {
      await ctx.audioWorklet.addModule(WORKLET_URL);
    } catch (err) {
      console.error('Loading the capture worklet failed:', err);
      this.end('unreachable');
      return;
    }
    if (this.ended) return;

    try {
      this.buildGraph();
      this.openSocket();
      this.meterAgent();
    } catch (err) {
      console.error('Setting up the call failed:', err);
      this.end('connection_lost');
      return;
    }
    // Switched while the permission prompt was open.
    if (this.aecMode !== mode) this.applyMicMode();
  }

  // Switches between our echo canceller ('ours') and the browser's ('browser').
  // Before a call it only sets the mode the next one starts in.
  async setAecMode(mode) {
    if (this.ended || mode === this.aecMode) return;
    this.aecMode = mode;
    // Only our canceller is measured; with the browser's the readout is a dash.
    if (mode === 'browser') this.dispatch({ event: 'erle', db: null });
    if (this.worklet) await this.applyMicMode();
  }

  // Brings the mic's echoCancellation in line with aecMode, one switch at a
  // time: a click while a switch is under way only changes aecMode, and the
  // running loop goes on to it once the current switch has landed. Running two
  // at once could leave the mic in one mode and the worklet in the other.
  async applyMicMode() {
    if (this.switching) return this.switching;
    this.switching = (async () => {
      try {
        while (!this.ended && this.aecMode !== this.micMode) {
          if (!(await this.switchMicTo(this.aecMode))) break;
        }
      } finally {
        this.switching = null;
      }
    })();
    return this.switching;
  }

  // One switch of the mic to `mode`: applyConstraints if the browser honours
  // it, otherwise a fresh getUserMedia, reconnected to the worklet. Chromium can
  // resolve applyConstraints without changing the processing, so the setting is
  // checked where the browser reports it. The worklet is told only once the mic
  // is in the new mode, so there is never a stretch with no canceller, or with
  // ours adapting to the browser's output. Returns false if the switch failed.
  // A switch already under way is finished even if aecMode has moved on, so
  // micMode always says what the mic is really doing.
  async switchMicTo(mode) {
    const constraints = micConstraints(mode);
    const track = this.stream.getAudioTracks()[0];
    try {
      await track.applyConstraints(constraints.audio);
      if (inMode(track, mode)) {
        if (!this.ended) this.micSwitched(mode);
        return true;
      }
    } catch (err) {
      console.warn('applyConstraints failed, re-acquiring the mic:', err);
    }
    if (this.ended) return false;
    if (mode !== this.aecMode) {
      // Asked to switch back meanwhile: no new mic needed, just undo whatever
      // the constraint change may have half-applied to this one.
      await track.applyConstraints(micConstraints(this.micMode).audio).catch(() => {});
      return true;
    }

    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia(constraints);
    } catch (err) {
      console.warn('Re-acquiring the mic failed:', err);
      this.switchFailed(err);
      return false;
    }
    if (this.ended) {
      stream.getTracks().forEach((t) => t.stop());
      return false;
    }
    if (!inMode(stream.getAudioTracks()[0], mode)) {
      // Chromium gives a second request the device as it is already open,
      // processing and all, so while our old track is live the new one comes
      // back in the old mode. It only reopens the device with new processing
      // once every track on it has stopped.
      stream.getTracks().forEach((t) => t.stop());
      if (mode !== this.aecMode) {
        // Switched back meanwhile: the old mic is in the right mode already.
        await track.applyConstraints(micConstraints(this.micMode).audio).catch(() => {});
        return true;
      }
      this.watchTrack(null); // stopping our own track isn't the mic going away
      this.stream.getTracks().forEach((t) => t.stop());
      try {
        stream = await navigator.mediaDevices.getUserMedia(constraints);
      } catch (err) {
        // The old mic is released by now, so this ends the call.
        console.warn('Reopening the mic failed:', err);
        this.switchFailed(err);
        return false;
      }
      if (this.ended) {
        stream.getTracks().forEach((t) => t.stop());
        return false;
      }
    }
    this.useStream(stream);
    if (!inMode(stream.getAudioTracks()[0], mode)) {
      // Still in the old mode even reopened: carry on in it.
      console.warn(`The mic stays out of ${mode} mode`);
      this.switchFailed();
      return false;
    }
    this.micSwitched(mode);
    return true;
  }

  // Puts a newly opened mic in place of the current one, on the worklet's
  // first input.
  useStream(stream) {
    this.watchTrack(null); // stopping the old track isn't the mic going away
    this.stream.getTracks().forEach((t) => t.stop());
    this.stream = stream;
    this.watchTrack(stream.getAudioTracks()[0]);
    this.mic.disconnect();
    this.mic = this.ctx.createMediaStreamSource(stream);
    this.mic.connect(this.worklet, 0, 0);
  }

  // The mic is in `mode` now: the worklet follows.
  micSwitched(mode) {
    this.micMode = mode;
    this.worklet.port.postMessage({ type: 'mode', aec: mode });
  }

  // A switch couldn't get a mic in the new mode. The old one still works, so
  // the call goes on in the old mode, unless that mic has gone too.
  switchFailed(err) {
    if (this.ended) return;
    if (this.stream.getAudioTracks()[0]?.readyState === 'ended') {
      this.end(micErrorReason(err));
      return;
    }
    const kept = this.micMode;
    // A failed constraint change may have left something half-applied.
    this.stream
      .getAudioTracks()[0]
      ?.applyConstraints(micConstraints(kept).audio)
      .catch(() => {});
    if (this.aecMode === kept) return; // switched back meanwhile: nothing was lost
    this.aecMode = kept;
    if (kept === 'browser') this.dispatch({ event: 'erle', db: null });
    this.onAecMode(kept);
    this.dispatch({ event: 'note', text: SWITCH_FAILED_NOTE[kept] });
  }

  // Ends the call if this mic track ends (unplugged, or taken by another app);
  // null stops watching.
  watchTrack(track) {
    if (this.track) this.track.onended = null;
    this.track = track ?? null;
    if (this.track) this.track.onended = () => this.end('connection_lost');
  }

  onAudioPause() {
    if (this.ended) return;
    this.audioBlocked = true;
    this.showResume();
  }

  buildGraph() {
    const { ctx } = this;
    this.mic = ctx.createMediaStreamSource(this.stream);
    this.worklet = new AudioWorkletNode(ctx, 'capture', {
      numberOfInputs: 2,
      numberOfOutputs: 1,
      outputChannelCount: [1],
      channelCount: 1,
      channelCountMode: 'explicit', // downmix both inputs to mono
      // The mode the mic was opened in; a switch made meanwhile follows in start().
      processorOptions: { targetRate: SERVER_RATE, frameSize: FRAME_SIZE, aec: this.micMode },
    });
    this.worklet.port.onmessage = ({ data }) => this.onWorkletMessage(data);
    this.mic.connect(this.worklet, 0, 0);

    // Playback bus: sources -> gain -> analyser -> <audio>. Playing through a
    // media element lets the browser's and the OS's echo cancellers see it.
    this.bus = ctx.createGain();
    this.analyser = ctx.createAnalyser();
    this.analyser.fftSize = 1024;
    this.out = ctx.createMediaStreamDestination();
    this.bus.connect(this.analyser);
    this.analyser.connect(this.out);
    this.bus.connect(this.worklet, 0, 1); // echo reference
    this.audio.srcObject = this.out.stream;
    this.playAudio();

    // The worklet's output is silent. Routing it through a muted gain to the
    // destination keeps it pulled in browsers that only render nodes reachable
    // from the destination (we can't rule that out for WebKit).
    this.keepAlive = ctx.createGain();
    this.keepAlive.gain.value = 0;
    this.worklet.connect(this.keepAlive);
    this.keepAlive.connect(ctx.destination);
  }

  openSocket() {
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(`${scheme}://${location.host}/media-stream`);
    this.ws = ws;
    let opened = false;
    ws.onopen = () => {
      opened = true;
      ws.send(JSON.stringify({ event: 'start', start: { streamSid: `browser-${Date.now()}` } }));
      this.dispatch({ event: 'call', phase: 'in_call' });
    };
    ws.onerror = () => {
      if (!opened) this.end('unreachable');
    };
    // end() detaches this handler first, so any close that gets here is unexpected.
    ws.onclose = (ev) => this.end(lineBusyReason(ev.code));
    ws.onmessage = (ev) => this.onServerMessage(ev.data);
  }

  onWorkletMessage(data) {
    if (data.type === 'frame') {
      if (this.ws?.readyState === WebSocket.OPEN) {
        this.ws.send(JSON.stringify({ event: 'media', media: { payload: encodePcm(data.pcm) } }));
      }
    } else if (data.type === 'level') {
      this.onLevels({ caller: data.mic });
    } else if (data.type === 'erle' && this.aecMode === 'ours') {
      // (A post already queued when the switch to 'browser' happened is dropped.)
      this.dispatch({ event: 'erle', db: data.db });
    }
  }

  onServerMessage(text) {
    let ev;
    try {
      ev = JSON.parse(text);
    } catch {
      console.warn('Ignoring a message that is not JSON:', text);
      return;
    }
    if (ev.event === 'media') {
      this.schedule(ev.media.payload);
    } else if (ev.event === 'clear') {
      this.stopPlayback();
      this.onCut();
    } else {
      this.dispatch(ev);
    }
  }

  schedule(payload) {
    const samples = decodePcm(payload);
    if (!samples.length || this.ended) return;
    const { ctx } = this;
    const buffer = ctx.createBuffer(1, samples.length, SERVER_RATE);
    buffer.getChannelData(0).set(samples);
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(this.bus);
    source.onended = () => {
      this.sources.delete(source);
      if (!this.sources.size) this.setPlaying(false);
    };
    this.nextStartTime = Math.max(this.nextStartTime, ctx.currentTime);
    source.start(this.nextStartTime);
    this.nextStartTime += buffer.duration;
    this.sources.add(source);
    this.setPlaying(true);
  }

  stopPlayback() {
    for (const source of this.sources) {
      source.onended = null;
      try {
        source.stop();
      } catch {
        // already stopped
      }
      source.disconnect();
    }
    this.sources.clear();
    this.nextStartTime = 0;
    this.setPlaying(false);
  }

  setPlaying(playing) {
    if (playing === this.playing) return;
    this.playing = playing;
    this.dispatch({ event: 'playback', playing });
  }

  meterAgent() {
    const samples = new Float32Array(this.analyser.fftSize);
    const tick = () => {
      this.analyser.getFloatTimeDomainData(samples);
      this.onLevels({ agent: rms(samples) });
      this.meterFrame = requestAnimationFrame(tick);
    };
    this.meterFrame = requestAnimationFrame(tick);
  }

  playAudio() {
    this.audio.play().then(
      () => {
        this.audioBlocked = false;
        this.showResume();
      },
      (err) => {
        // An autoplay policy can still refuse once the stream is attached.
        if (err?.name === 'NotAllowedError') {
          this.audioBlocked = true;
          this.showResume();
        }
      },
    );
  }

  // iOS suspends or interrupts the context (a phone call, Siri, the lock
  // screen); it only comes back on a tap.
  showResume() {
    if (this.ended || !this.resumeButton) return;
    const state = this.ctx.state;
    this.resumeButton.hidden = !(this.audioBlocked || state === 'suspended' || state === 'interrupted');
  }

  resume() {
    this.ctx.resume().then(() => this.showResume(), () => {});
    this.playAudio();
  }

  // Hangs up and releases everything. With a reason (an error key from
  // state.js) the page shows that error; without one the call just ends.
  async end(reason) {
    if (this.ended) return;
    this.ended = true;

    if (this.meterFrame != null) cancelAnimationFrame(this.meterFrame);
    this.meterFrame = null;

    if (this.ws) {
      this.ws.onopen = this.ws.onerror = this.ws.onclose = this.ws.onmessage = null;
      this.ws.close();
    }

    this.watchTrack(null);
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stopPlayback();
    if (this.worklet) {
      this.worklet.port.onmessage = null;
      this.worklet.port.close();
    }
    for (const node of [this.mic, this.worklet, this.bus, this.analyser, this.keepAlive]) {
      node?.disconnect();
    }

    this.audio.onpause = null;
    this.audio.pause();
    this.audio.srcObject = null;

    this.resumeButton?.removeEventListener('click', this.resume);
    if (this.resumeButton) this.resumeButton.hidden = true;

    this.dispatch(reason ? { event: 'call', phase: 'error', reason } : { event: 'call', phase: 'ended' });

    this.ctx.onstatechange = null;
    await this.ctx.close().catch(() => {});
  }
}
