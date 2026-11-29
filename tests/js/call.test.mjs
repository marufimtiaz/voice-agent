import test from 'node:test';
import assert from 'node:assert/strict';

import { Call, decodePcm, encodePcm, micConstraints, micErrorReason } from '../../src/voice_agent/static/js/call.js';

const named = (name) => Object.assign(new Error(name), { name });

test('mic_error_reasons', () => {
  assert.equal(micErrorReason(named('NotAllowedError')), 'mic_denied');
  assert.equal(micErrorReason(named('SecurityError')), 'mic_denied');
  assert.equal(micErrorReason(named('NotFoundError')), 'no_mic');
  assert.equal(micErrorReason(named('OverconstrainedError')), 'no_mic');
  // No mediaDevices at all (an insecure origin): the browser is blocking the mic.
  assert.equal(micErrorReason(new TypeError('getUserMedia is undefined')), 'mic_denied');
});

test('pcm_base64_round_trip', () => {
  const pcm = new Int16Array([0, 1, -1, 32767, -32768, 1234]);
  const b64 = encodePcm(pcm.buffer);
  // Little-endian Int16, the format the server decodes with numpy.
  assert.equal(b64, Buffer.from(pcm.buffer).toString('base64'));
  const back = decodePcm(b64);
  assert.ok(back instanceof Float32Array);
  assert.deepEqual(Array.from(back), Array.from(pcm, (v) => v / 32768));
});

test('mic_constraints_turn_the_browser_canceller_off_for_ours', () => {
  assert.deepEqual(micConstraints('ours'), {
    audio: { echoCancellation: false, noiseSuppression: true, autoGainControl: true },
  });
  assert.equal(micConstraints('browser').audio.echoCancellation, true);
});

// ---------- setAecMode, against stand-ins for the browser's audio objects ----------

function fakeTrack(settings, applyConstraints) {
  return {
    stopped: false,
    applied: [],
    stop() {
      this.stopped = true;
    },
    getSettings: () => settings,
    async applyConstraints(c) {
      this.applied.push(c);
      return applyConstraints?.call(this, c);
    },
  };
}

const streamOf = (track) => ({ getTracks: () => [track], getAudioTracks: () => [track] });

function fakeCall({ track, getUserMedia }) {
  globalThis.document ??= { getElementById: () => null };
  Object.defineProperty(globalThis, 'navigator', {
    value: { mediaDevices: { getUserMedia } },
    configurable: true,
  });
  const actions = [];
  const call = new Call({ dispatch: (a) => actions.push(a) });
  const posted = [];
  const sources = [];
  call.stream = streamOf(track);
  call.worklet = { port: { postMessage: (m) => posted.push(m) } };
  call.ctx = {
    createMediaStreamSource(stream) {
      const node = {
        stream,
        connected: [],
        disconnected: false,
        connect(...args) {
          this.connected.push(args);
        },
        disconnect() {
          this.disconnected = true;
        },
      };
      sources.push(node);
      return node;
    },
  };
  call.mic = call.ctx.createMediaStreamSource(call.stream);
  return { call, actions, posted, sources };
}

test('set_aec_mode_tells_the_worklet_then_applies_constraints', async () => {
  const settings = { echoCancellation: false };
  const track = fakeTrack(settings, (c) => {
    settings.echoCancellation = c.echoCancellation;
  });
  const { call, actions, posted, sources } = fakeCall({
    track,
    getUserMedia: () => assert.fail('no re-acquire when the constraints apply'),
  });
  assert.equal(call.aecMode, 'ours');

  await call.setAecMode('browser');
  assert.deepEqual(posted, [{ type: 'mode', aec: 'browser' }]);
  assert.deepEqual(track.applied, [micConstraints('browser').audio]);
  // The browser's canceller isn't measured: the readout goes back to a dash.
  assert.deepEqual(actions, [{ event: 'erle', db: null }]);
  assert.equal(sources.length, 1);

  await call.setAecMode('ours');
  assert.deepEqual(posted[1], { type: 'mode', aec: 'ours' });
  assert.equal(track.applied[1].echoCancellation, false);
});

test('set_aec_mode_reacquires_the_mic_when_constraints_fail', async (t) => {
  t.mock.method(console, 'warn', () => {});
  const old = fakeTrack({ echoCancellation: false }, () => {
    throw Object.assign(new Error('nope'), { name: 'OverconstrainedError' });
  });
  const fresh = fakeTrack({ echoCancellation: true });
  const requested = [];
  const { call, sources } = fakeCall({
    track: old,
    getUserMedia: async (c) => {
      requested.push(c);
      return streamOf(fresh);
    },
  });

  await call.setAecMode('browser');
  assert.deepEqual(requested, [micConstraints('browser')]);
  assert.ok(old.stopped, 'the old track is released');
  assert.equal(call.stream.getAudioTracks()[0], fresh);
  // The new mic replaces the old one on the worklet's first input.
  assert.ok(sources[0].disconnected);
  assert.equal(sources[1].stream, call.stream);
  assert.deepEqual(sources[1].connected, [[call.worklet, 0, 0]]);
});

test('set_aec_mode_reacquires_when_the_setting_does_not_change', async () => {
  // Chromium can resolve applyConstraints without touching audio processing.
  const old = fakeTrack({ echoCancellation: false });
  const fresh = fakeTrack({ echoCancellation: true });
  const { call } = fakeCall({ track: old, getUserMedia: async () => streamOf(fresh) });
  await call.setAecMode('browser');
  assert.equal(call.stream.getAudioTracks()[0], fresh);
});

test('start_ends_the_call_when_setting_up_the_graph_throws', async (t) => {
  t.mock.method(console, 'error', () => {});
  const track = fakeTrack({ echoCancellation: false });
  const requested = [];
  Object.defineProperty(globalThis, 'navigator', {
    value: {
      mediaDevices: {
        getUserMedia: async (c) => {
          requested.push(c);
          return streamOf(track);
        },
      },
    },
    configurable: true,
  });
  globalThis.document = {
    getElementById: () => null,
    createElement: () => ({ setAttribute() {}, play: async () => {}, pause() {} }),
  };
  globalThis.AudioContext = class {
    state = 'running';
    audioWorklet = { addModule: async () => {} };
    resume = async () => {};
    close = async () => {};
    createMediaStreamSource() {
      throw new Error('no audio graph here');
    }
  };
  const actions = [];
  const call = new Call({ dispatch: (a) => actions.push(a) });
  try {
    await call.start();
  } finally {
    delete globalThis.AudioContext;
  }
  assert.deepEqual(requested, [micConstraints('ours')]);
  assert.deepEqual(actions.at(-1), { event: 'call', phase: 'error', reason: 'connection_lost' });
  assert.ok(track.stopped, 'the mic is released');
});
