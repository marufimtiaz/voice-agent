import test from 'node:test';
import assert from 'node:assert/strict';

import {
  dayHeading,
  formatDb,
  formatClock,
  formatMs,
  stateLabel,
  toolMeta,
  weekdayName,
} from '../../src/voice_agent/static/js/render.js';
import { initialState } from '../../src/voice_agent/static/js/state.js';

test('readouts_show_ms_under_a_second_and_seconds_above', () => {
  assert.equal(formatMs(null), '—');
  assert.equal(formatMs(212.4), '212 ms');
  assert.equal(formatMs(999), '999 ms');
  assert.equal(formatMs(1400), '1.4 s');
  assert.equal(formatMs(12345), '12.3 s');
});

test('erle_readout_is_whole_db_or_a_dash', () => {
  assert.equal(formatDb(null), '— dB');
  assert.equal(formatDb(23.46), '23 dB');
  assert.equal(formatDb(-1.6), '-2 dB');
});

test('timer_is_mm_ss', () => {
  assert.equal(formatClock(0), '00:00');
  assert.equal(formatClock(61_999), '01:01');
  assert.equal(formatClock(3_600_000), '60:00');
});

test('state_label_follows_page_then_agent_state', () => {
  const s = initialState();
  assert.deepEqual(stateLabel(s), { key: 'idle', text: 'Ready' });
  assert.deepEqual(stateLabel({ ...s, page: 'connecting' }), { key: 'connecting', text: 'Connecting…' });
  assert.deepEqual(stateLabel({ ...s, page: 'in_call' }), { key: 'listening', text: 'Listening' });
  assert.deepEqual(stateLabel({ ...s, page: 'in_call', turnActive: true }), { key: 'thinking', text: 'Thinking' });
  assert.deepEqual(
    stateLabel({ ...s, page: 'in_call', turnActive: true, playing: true }),
    { key: 'speaking', text: 'Receptionist speaking' },
  );
  assert.deepEqual(stateLabel({ ...s, page: 'ended' }), { key: 'ended', text: 'Call ended' });
  assert.equal(stateLabel({ ...s, page: 'error' }).key, 'error');
});

test('day_heading_and_weekday_ignore_the_local_timezone', () => {
  assert.equal(weekdayName('2026-11-29'), 'Sunday');
  assert.equal(dayHeading('2026-11-30'), 'Monday 30 November');
});

test('tool_meta_names_the_slot_from_focus_never_patient_args', () => {
  const ev = {
    name: 'book_appointment',
    args: { patient_name: 'Ann Lee', phone: '555', doctor_name: 'dr smith' },
    focus: { date: '2026-11-30', doctor: 'Dr. Smith', time: '10:00' },
  };
  assert.equal(toolMeta(ev), 'Dr. Smith · Mon 10:00');
  assert.equal(toolMeta({ ...ev, focus: { date: '2026-11-30', doctor: null, time: null } }), 'Mon 30 Nov');
  assert.equal(toolMeta({ ...ev, focus: { date: '2026-11-30', doctor: 'Dr. Smith', time: null } }), 'Dr. Smith · Mon 30 Nov');
  assert.equal(toolMeta({ ...ev, focus: null }), '');
});
