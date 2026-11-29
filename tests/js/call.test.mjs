import test from 'node:test';
import assert from 'node:assert/strict';

import { decodePcm, encodePcm, micErrorReason } from '../../src/voice_agent/static/js/call.js';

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
