import test from 'node:test';
import assert from 'node:assert/strict';

import { Call, decodePcm, encodePcm, micConstraints, micErrorReason } from '../../src/voice_agent/static/js/call.js';

const named = (name) => Object.assign(new Error(name), { name });

test('mic_error_reasons', () => {
  assert.equal(micErrorReason(named('NotAllowedError')), 'mic_denied');
  assert.equal(micErrorReason(named('SecurityError')), 'mic_denied');
  assert.equal(micErrorReason(named('NotFoundError')), 'no_mic');
  assert.equal(micErrorReason(named('OverconstrainedError')), 'no_mic');
  // Another app holds the microphone (common on Windows), or the browser gave up opening it.
  assert.equal(micErrorReason(named('NotReadableError')), 'mic_busy');
  assert.equal(micErrorReason(named('AbortError')), 'mic_busy');
  // No mediaDevices at all: an insecure origin, where only HTTPS helps.
  assert.equal(micErrorReason(new TypeError('getUserMedia is undefined')), 'insecure');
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

test('mic_constraints_turn_the_browser_processing_off_for_ours', () => {
  // Our linear canceller has to see the echo path as it is: the browser's gain
  // control and noise suppression in front of it would keep changing it.
  assert.deepEqual(micConstraints('ours'), {
    audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
  });
  // The browser's canceller comes with the rest of its processing (M1).
  assert.deepEqual(micConstraints('browser'), {
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
});

// ---------- setAecMode, against stand-ins for the browser's audio objects ----------

function fakeTrack(settings, applyConstraints, seq = []) {
  return {
    stopped: false,
    readyState: 'live',
    onended: null,
    applied: [],
    stop() {
      this.stopped = true;
      this.readyState = 'ended';
    },
    getSettings: () => settings,
    async applyConstraints(c) {
      this.applied.push(c);
      seq.push('apply');
      return applyConstraints?.call(this, c);
    },
  };
}

const streamOf = (track) => ({ getTracks: () => [track], getAudioTracks: () => [track] });

function fakeCall({ track, getUserMedia, seq = [] }) {
  globalThis.document ??= { getElementById: () => null };
  Object.defineProperty(globalThis, 'navigator', {
    value: { mediaDevices: { getUserMedia } },
    configurable: true,
  });
  const actions = [];
  const modes = [];
  const call = new Call({ dispatch: (a) => actions.push(a), onAecMode: (m) => modes.push(m) });
  const posted = [];
  const sources = [];
  call.stream = streamOf(track);
  call.worklet = {
    port: {
      postMessage: (m) => {
        posted.push(m);
        seq.push('post');
      },
      close() {},
    },
    disconnect() {},
  };
  call.audio = { pause() {}, srcObject: null };
  call.ctx = {
    state: 'running',
    close: async () => {},
    createMediaStreamSource(stream) {
      const node = {
        stream,
        connected: [],
        disconnected: false,
        connect(...args) {
          this.connected.push(args);
          seq.push('connect');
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
  call.watchTrack(track);
  seq.length = 0;
  return { call, actions, posted, sources, modes };
}

test('set_aec_mode_applies_constraints_then_tells_the_worklet', async () => {
  // The worklet switches only once the mic is in the new mode: switching it
  // first leaves a window with no canceller at all (ours -> browser) or with
  // ours adapting to the browser-cancelled echo (browser -> ours).
  const settings = { echoCancellation: false };
  const seq = [];
  const track = fakeTrack(settings, (c) => {
    settings.echoCancellation = c.echoCancellation;
  }, seq);
  const { call, actions, posted, sources } = fakeCall({
    track,
    seq,
    getUserMedia: () => assert.fail('no re-acquire when the constraints apply'),
  });
  assert.equal(call.aecMode, 'ours');

  await call.setAecMode('browser');
  assert.deepEqual(seq, ['apply', 'post']);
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
  const seq = [];
  const { call, sources, posted } = fakeCall({
    track: old,
    seq,
    getUserMedia: async (c) => {
      requested.push(c);
      return streamOf(fresh);
    },
  });

  await call.setAecMode('browser');
  assert.deepEqual(requested, [micConstraints('browser')]);
  assert.ok(old.stopped, 'the old track is released');
  assert.equal(call.stream.getAudioTracks()[0], fresh);
  // The new mic replaces the old one on the worklet's first input...
  assert.ok(sources[0].disconnected);
  assert.equal(sources[1].stream, call.stream);
  assert.deepEqual(sources[1].connected, [[call.worklet, 0, 0]]);
  // ...and only then is the worklet told.
  assert.deepEqual(seq.slice(-2), ['connect', 'post']);
  assert.deepEqual(posted, [{ type: 'mode', aec: 'browser' }]);
  // The ended watch moves to the new track.
  assert.equal(old.onended, null);
  assert.equal(typeof fresh.onended, 'function');
});

test('a_failed_reacquire_keeps_the_call_and_reverts_the_mode', async (t) => {
  t.mock.method(console, 'warn', () => {});
  const old = fakeTrack({ echoCancellation: false }); // Chromium: the setting doesn't change
  const { call, actions, posted, modes } = fakeCall({
    track: old,
    getUserMedia: async () => {
      throw named('NotReadableError');
    },
  });

  await call.setAecMode('browser');
  assert.equal(call.ended, false, 'the call keeps going');
  assert.ok(!old.stopped, 'the old mic is kept');
  assert.equal(call.stream.getAudioTracks()[0], old);
  assert.equal(call.aecMode, 'ours');
  assert.deepEqual(modes, ['ours'], 'the page toggle goes back');
  assert.ok(!posted.some((m) => m.type === 'mode' && m.aec === 'browser'), 'the worklet never switched');
  assert.ok(!actions.some((a) => a.event === 'call'), 'no error');
  assert.ok(actions.some((a) => a.event === 'note' && /canceller/i.test(a.text)), 'a note in the log');
});

test('a_failed_reacquire_ends_the_call_if_the_old_mic_is_gone_too', async (t) => {
  t.mock.method(console, 'warn', () => {});
  const old = fakeTrack({ echoCancellation: false });
  const { call, actions } = fakeCall({
    track: old,
    getUserMedia: async () => {
      old.readyState = 'ended'; // unplugged meanwhile
      throw named('NotFoundError');
    },
  });

  await call.setAecMode('browser');
  assert.equal(call.ended, true);
  assert.deepEqual(actions.at(-1), { event: 'call', phase: 'error', reason: 'no_mic' });
});

test('the_mic_track_ending_ends_the_call', async () => {
  const track = fakeTrack({ echoCancellation: false });
  const { call, actions } = fakeCall({ track, getUserMedia: async () => assert.fail() });
  track.readyState = 'ended';
  track.onended();
  assert.equal(call.ended, true);
  assert.deepEqual(actions.at(-1), { event: 'call', phase: 'error', reason: 'connection_lost' });
  assert.equal(track.onended, null, 'detached when hanging up');
});

test('the_audio_element_pausing_in_a_call_offers_resume', async () => {
  const button = { hidden: true, addEventListener() {}, removeEventListener() {} };
  globalThis.document = { getElementById: (id) => (id === 'resumeAudio' ? button : null) };
  const call = new Call({ dispatch: () => {} });
  call.ctx = { state: 'running' };
  call.onAudioPause();
  assert.equal(button.hidden, false);
  // Not after the call has ended (end() pauses the element itself).
  button.hidden = true;
  call.ended = true;
  call.onAudioPause();
  assert.equal(button.hidden, true);
  globalThis.document = { getElementById: () => null };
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
  let audio;
  globalThis.document = {
    getElementById: () => null,
    createElement: () =>
      (audio = {
        setAttribute() {},
        play: async () => {},
        pause() {},
        handlers: [],
        set onpause(f) {
          this.handlers.push(f);
        },
      }),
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
  // A paused element offers resume (end() detaches it again).
  assert.equal(typeof audio.handlers[0], 'function');
  assert.equal(audio.handlers.at(-1), null);
});

for (const [name, secure, mediaDevices] of [
  ['an_insecure_origin', false, { getUserMedia: async () => assert.fail('not asked') }],
  ['no_media_devices', true, undefined],
]) {
  test(`start_with_${name}_says_it_needs_https`, async () => {
    Object.defineProperty(globalThis, 'navigator', { value: { mediaDevices }, configurable: true });
    globalThis.isSecureContext = secure;
    globalThis.document = {
      getElementById: () => null,
      createElement: () => ({ setAttribute() {}, play: async () => {}, pause() {} }),
    };
    globalThis.AudioContext = class {
      state = 'running';
      resume = async () => {};
      close = async () => {};
    };
    const actions = [];
    const call = new Call({ dispatch: (a) => actions.push(a) });
    try {
      await call.start();
    } finally {
      delete globalThis.AudioContext;
      delete globalThis.isSecureContext;
    }
    assert.deepEqual(actions.at(-1), { event: 'call', phase: 'error', reason: 'insecure' });
  });
}

// ---------- switching again before a switch has finished ----------

// A track whose applyConstraints resolves only when the test says so.
function gatedTrack(settings) {
  const gates = [];
  const track = fakeTrack(settings, (c) => {
    return new Promise((resolve) => {
      gates.push(() => {
        settings.echoCancellation = c.echoCancellation;
        resolve();
      });
    });
  });
  const tick = () => new Promise((r) => setTimeout(r, 0));
  // Lets every pending applyConstraints through, one at a time, until none are left.
  track.drain = async () => {
    for (let i = 0; i < 10; i++) {
      await tick();
      while (gates.length) gates.shift()();
    }
    await tick();
  };
  return track;
}

const lastMode = (posted) => posted.filter((m) => m.type === 'mode').at(-1)?.aec;

test('switching_back_before_the_first_switch_lands_leaves_the_mic_and_worklet_agreeing', async () => {
  const settings = { echoCancellation: false };
  const track = gatedTrack(settings);
  const { call, posted } = fakeCall({ track, getUserMedia: () => assert.fail('constraints apply') });

  const first = call.setAecMode('browser');
  const second = call.setAecMode('ours'); // clicked again while the first is still applying
  await track.drain();
  await Promise.all([first, second]);

  assert.equal(call.aecMode, 'ours');
  assert.equal(call.micMode, 'ours');
  assert.equal(settings.echoCancellation, false, "the browser's canceller is off again");
  assert.notEqual(lastMode(posted), 'browser');
});

test('three_quick_switches_end_in_the_last_mode_asked_for', async () => {
  const settings = { echoCancellation: false };
  const track = gatedTrack(settings);
  const { call, posted } = fakeCall({ track, getUserMedia: () => assert.fail('constraints apply') });

  const runs = [call.setAecMode('browser'), call.setAecMode('ours'), call.setAecMode('browser')];
  await track.drain();
  await Promise.all(runs);

  assert.equal(call.micMode, 'browser');
  assert.equal(settings.echoCancellation, true);
  assert.equal(lastMode(posted), 'browser');
});

test('switching_back_while_the_mic_is_being_reopened_ends_on_a_mic_in_the_last_mode', async () => {
  // Chromium: applyConstraints never changes the setting, so every switch reopens the mic.
  const first = fakeTrack({ echoCancellation: false });
  const opened = [];
  let release;
  const { call, posted } = fakeCall({
    track: first,
    getUserMedia: async (c) => {
      const track = fakeTrack({ echoCancellation: c.audio.echoCancellation });
      opened.push(track);
      if (opened.length === 1) await new Promise((r) => (release = r));
      return streamOf(track);
    },
  });

  const toBrowser = call.setAecMode('browser');
  await new Promise((r) => setTimeout(r, 0)); // now waiting on the new mic
  const toOurs = call.setAecMode('ours');
  release();
  await Promise.all([toBrowser, toOurs]);

  const live = call.stream.getAudioTracks()[0];
  assert.equal(live.getSettings().echoCancellation, false);
  assert.equal(call.micMode, 'ours');
  assert.equal(lastMode(posted), 'ours');
  assert.equal(opened.filter((t) => !t.stopped).length, 1, 'only one mic left open');
  assert.ok(!first.stopped || live !== first);
});

// ---------- a reopened mic that comes back in the old mode ----------

// Chromium hands a second getUserMedia the device as it is already open, with
// its processing: while any track on it is live, a new track keeps the old
// echoCancellation. Only once every track is stopped does a request reopen it
// with the new setting (unless `stuck`, a device that never changes).
function chromiumMic(first, { stuck = false, failReopen = null } = {}) {
  const live = new Set([first]);
  const opened = [];
  const requests = [];
  const getUserMedia = async (c) => {
    const held = [...live].some((t) => !t.stopped);
    requests.push({ held });
    if (!held && failReopen) throw failReopen;
    const ec = held || stuck ? first.getSettings().echoCancellation : c.audio.echoCancellation;
    const track = strictStop(fakeTrack({ echoCancellation: ec }));
    live.add(track);
    opened.push(track);
    return streamOf(track);
  };
  return { getUserMedia, opened, requests };
}

// A real track's 'ended' doesn't fire on stop(), but a page that leaves the
// watch on would end the call if the browser ever did: be strict.
function strictStop(track) {
  const stop = track.stop;
  track.stop = function () {
    stop.call(this);
    this.onended?.();
  };
  return track;
}

test('a_reopened_mic_still_in_the_old_mode_is_reopened_once_the_old_one_is_released', async (t) => {
  t.mock.method(console, 'warn', () => {});
  const old = strictStop(fakeTrack({ echoCancellation: false })); // applyConstraints changes nothing
  const mic = chromiumMic(old);
  const { call, posted, sources, actions } = fakeCall({ track: old, getUserMedia: mic.getUserMedia });

  await call.setAecMode('browser');
  assert.equal(call.ended, false, 'releasing our own mic is not the mic going away');
  assert.ok(!actions.some((a) => a.event === 'call'));
  assert.deepEqual(mic.requests, [{ held: true }, { held: false }], 'asked again with the device released');
  const live = call.stream.getAudioTracks()[0];
  assert.equal(live, mic.opened[1]);
  assert.equal(live.getSettings().echoCancellation, true);
  assert.ok(old.stopped && mic.opened[0].stopped, 'nothing else left open');
  assert.equal(typeof live.onended, 'function', 'the new mic is watched');
  assert.equal(sources.at(-1).stream, call.stream);
  assert.deepEqual(sources.at(-1).connected, [[call.worklet, 0, 0]]);
  assert.equal(call.micMode, 'browser');
  assert.deepEqual(posted, [{ type: 'mode', aec: 'browser' }]);
});

test('a_mic_that_will_not_change_mode_is_a_failed_switch', async (t) => {
  t.mock.method(console, 'warn', () => {});
  const old = strictStop(fakeTrack({ echoCancellation: false }));
  const mic = chromiumMic(old, { stuck: true });
  const { call, posted, sources, actions, modes } = fakeCall({ track: old, getUserMedia: mic.getUserMedia });

  await call.setAecMode('browser');
  assert.equal(call.ended, false, 'the call keeps going');
  // The worklet never thinks the browser's canceller is on: ours keeps running.
  assert.ok(!posted.some((m) => m.type === 'mode' && m.aec === 'browser'));
  assert.equal(call.micMode, 'ours');
  assert.equal(call.aecMode, 'ours');
  assert.deepEqual(modes, ['ours'], 'the page toggle goes back');
  assert.ok(actions.some((a) => a.event === 'note' && /canceller/i.test(a.text)), 'a note in the log');
  // The call carries on with the reopened mic, the only one left open.
  const live = call.stream.getAudioTracks()[0];
  assert.equal(live.readyState, 'live');
  assert.deepEqual([old, ...mic.opened].filter((t) => !t.stopped), [live]);
  assert.equal(typeof live.onended, 'function');
  assert.equal(sources.at(-1).stream, call.stream);
  assert.deepEqual(sources.at(-1).connected, [[call.worklet, 0, 0]]);
});

test('a_failed_reopen_after_releasing_the_mic_ends_the_call', async (t) => {
  t.mock.method(console, 'warn', () => {});
  const old = strictStop(fakeTrack({ echoCancellation: false }));
  const mic = chromiumMic(old, { failReopen: named('NotReadableError') });
  const { call, actions } = fakeCall({ track: old, getUserMedia: mic.getUserMedia });

  await call.setAecMode('browser');
  assert.equal(call.ended, true, 'no mic left');
  assert.deepEqual(actions.at(-1), { event: 'call', phase: 'error', reason: 'mic_busy' });
  assert.ok(mic.opened.every((t) => t.stopped));
});

test('switching_back_while_a_reopened_mic_comes_back_in_the_old_mode_keeps_the_old_mic', async (t) => {
  t.mock.method(console, 'warn', () => {});
  const old = strictStop(fakeTrack({ echoCancellation: false }));
  const mic = chromiumMic(old);
  let release;
  const { call, posted } = fakeCall({
    track: old,
    getUserMedia: async (c) => {
      await new Promise((r) => (release = r));
      return mic.getUserMedia(c);
    },
  });

  const toBrowser = call.setAecMode('browser');
  await new Promise((r) => setTimeout(r, 0)); // now waiting on the new mic
  const toOurs = call.setAecMode('ours');
  release();
  await Promise.all([toBrowser, toOurs]);

  // The old mic is already in the mode asked for: no reason to release it.
  assert.equal(call.ended, false);
  assert.equal(call.stream.getAudioTracks()[0], old);
  assert.ok(!old.stopped);
  assert.ok(mic.opened.every((t) => t.stopped));
  assert.equal(call.micMode, 'ours');
  assert.notEqual(lastMode(posted), 'browser');
});
