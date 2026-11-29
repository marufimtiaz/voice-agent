import test from 'node:test';
import assert from 'node:assert/strict';

test('dsp module loads', async () => {
  const dsp = await import('../../src/voice_agent/static/js/dsp.js');
  assert.equal(typeof dsp, 'object');
});
