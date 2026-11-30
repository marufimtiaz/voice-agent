import test from 'node:test';
import assert from 'node:assert/strict';

import {
  HOLDING_LINE,
  agentState,
  initialState,
  lineBusyReason,
  reduce,
} from '../../src/voice_agent/static/js/state.js';

const run = (events, s = initialState()) => events.reduce(reduce, s);

test('agent_state_priority', () => {
  let s = initialState();
  assert.equal(agentState(s), 'listening');
  s = reduce(s, { event: 'turn', phase: 'thinking' });
  assert.equal(agentState(s), 'thinking');
  s = reduce(s, { event: 'playback', playing: true });
  assert.equal(agentState(s), 'speaking');
  s = reduce(s, { event: 'playback', playing: false });
  s = reduce(s, { event: 'turn', phase: 'done' });
  assert.equal(agentState(s), 'listening');
});

test('reduce_is_pure', () => {
  const s = initialState();
  const frozen = JSON.stringify(s);
  const n = reduce(s, { event: 'stt', text: 'hi' });
  assert.notEqual(n, s);
  assert.equal(JSON.stringify(s), frozen);
});

test('stt_and_llm_build_the_log', () => {
  const s = run([
    { event: 'stt', text: 'book me in' },
    { event: 'llm', text: HOLDING_LINE },
    { event: 'llm', text: 'Done.' },
  ]);
  assert.deepEqual(
    s.log.map((e) => [e.kind, e.text]),
    [
      ['caller', 'book me in'],
      ['holding', HOLDING_LINE],
      ['agent', 'Done.'],
    ],
  );
});

test('timing_sets_readouts', () => {
  const s = run([
    { event: 'timing', stage: 'stt', ms: 210 },
    { event: 'timing', stage: 'llm', ms: 640 },
  ]);
  assert.equal(s.readouts.stt, 210);
  assert.equal(s.readouts.llm, 640);
});

test('interrupt_cuts_off_latest_agent_line', () => {
  const s = run([
    { event: 'llm', text: 'First.' },
    { event: 'stt', text: 'wait' },
    { event: 'llm', text: 'Second.' },
    { event: 'interrupt', ms: 120 },
  ]);
  assert.equal(s.log[0].cutOff, undefined);
  assert.equal(s.log[2].cutOff, true);
  assert.equal(s.readouts.stop, 120);
});

test('interrupt_cuts_off_holding_line', () => {
  const s = run([{ event: 'llm', text: HOLDING_LINE }, { event: 'interrupt', ms: 90 }]);
  assert.equal(s.log[0].cutOff, true);
});

const tool = (over = {}) => ({
  event: 'tool',
  name: 'check_availability',
  args: {},
  status: 'available',
  summary: '→ available',
  ms: 30,
  focus: { date: '2026-12-01', doctor: 'Dr A', time: '10:00' },
  changed: false,
  ...over,
});

test('tool_appends_entry_and_sets_focus_and_date', () => {
  const s = run([tool()]);
  assert.equal(s.log[0].kind, 'tool');
  assert.equal(s.log[0].text, '→ available');
  assert.equal(s.log[0].tool.name, 'check_availability');
  assert.deepEqual(s.focus, { date: '2026-12-01', doctor: 'Dr A', time: '10:00' });
  assert.equal(s.scheduleDate, '2026-12-01');
  assert.equal(s.refetch, 0);
});

test('tool_changed_increments_refetch', () => {
  const s = run([tool({ changed: true }), tool({ changed: true })]);
  assert.equal(s.refetch, 2);
});

test('tool_confirmed_and_rescheduled_mark_booked_now', () => {
  let s = run([tool({ status: 'confirmed' })]);
  assert.deepEqual(s.bookedNow, ['2026-12-01|Dr A|10:00']);
  s = run([tool({ status: 'rescheduled', focus: { date: '2026-12-02', doctor: 'Dr B', time: '11:15' } })], s);
  assert.deepEqual(s.bookedNow, ['2026-12-01|Dr A|10:00', '2026-12-02|Dr B|11:15']);
});

test('tool_cancelled_withdraws_booked_now_for_that_slot', () => {
  let s = run([tool({ status: 'confirmed' })]);
  s = run([tool({ name: 'cancel_appointment', status: 'cancelled', changed: true,
    focus: { date: '2026-12-01', doctor: 'Dr B', time: '10:00' } })], s);
  assert.deepEqual(s.bookedNow, ['2026-12-01|Dr A|10:00'], 'another slot: kept');
  s = run([tool({ name: 'cancel_appointment', status: 'cancelled', changed: true })], s);
  assert.deepEqual(s.bookedNow, []);
});

test('tool_confirmed_without_time_or_other_status_does_not_mark', () => {
  const s = run([
    tool({ status: 'confirmed', focus: { date: '2026-12-01', doctor: 'Dr A', time: null } }),
    tool({ status: 'failed' }),
  ]);
  assert.deepEqual(s.bookedNow, []);
});

test('tool_without_focus_keeps_schedule_date_but_clears_focus', () => {
  const s = run([tool(), tool({ focus: null })]);
  assert.equal(s.focus, null);
  assert.equal(s.scheduleDate, '2026-12-01');
});

test('turn_done_clears_focus', () => {
  const s = run([tool(), { event: 'turn', phase: 'done' }]);
  assert.equal(s.focus, null);
});

test('show_date_sets_schedule_date', () => {
  assert.equal(reduce(initialState(), { event: 'show_date', date: '2026-12-05' }).scheduleDate, '2026-12-05');
});

test('call_connecting_clears_but_ended_keeps', () => {
  const busy = run([
    { event: 'stt', text: 'hi' },
    { event: 'timing', stage: 'stt', ms: 5 },
    tool({ status: 'confirmed' }),
  ]);
  const ended = reduce(busy, { event: 'call', phase: 'ended' });
  assert.equal(ended.page, 'ended');
  assert.equal(ended.log.length, 2);
  assert.equal(ended.bookedNow.length, 1);
  assert.equal(ended.readouts.stt, 5);
  const again = reduce(ended, { event: 'call', phase: 'connecting' });
  assert.equal(again.page, 'connecting');
  assert.deepEqual(again.log, []);
  assert.deepEqual(again.bookedNow, []);
  assert.deepEqual(again.readouts, { stt: null, llm: null, stop: null, erle: null });
});

test('call_error_clears_the_checked_slot', () => {
  // The socket is gone, so no turn: done will ever clear the amber outline.
  const busy = run([{ event: 'call', phase: 'in_call' }, tool({ status: 'confirmed' }), tool()]);
  assert.notEqual(busy.focus, null);
  const failed = reduce(busy, { event: 'call', phase: 'error', reason: 'connection_lost' });
  assert.equal(failed.page, 'error');
  assert.equal(failed.focus, null);
  // The conversation and the call's bookings stay on screen, as after a normal end.
  assert.equal(failed.log, busy.log);
  assert.equal(failed.bookedNow, busy.bookedNow);
});

test('call_in_call_sets_page', () => {
  assert.equal(reduce(initialState(), { event: 'call', phase: 'in_call' }).page, 'in_call');
});

test('call_error_reasons_use_exact_copy', () => {
  const copy = {
    mic_denied: 'Microphone access is blocked. Allow it in the address bar, then start the call again.',
    no_mic: 'No microphone found. Connect one and start the call again.',
    line_busy: 'Someone else is on a call right now. Try again in a minute.',
    connection_lost: 'The call dropped. Start it again to reconnect.',
    unreachable: "Can't reach the receptionist server. Check it's running, then try again.",
    insecure:
      'The microphone only works over HTTPS or on localhost. Open the page that way, then start the call again.',
    mic_busy: 'Your microphone is in use by another app. Close it, then start the call again.',
  };
  for (const [reason, text] of Object.entries(copy)) {
    const s = reduce(initialState(), { event: 'call', phase: 'error', reason });
    assert.equal(s.page, 'error');
    assert.equal(s.error, text);
  }
});

test('test_line_busy_close_maps_to_error', () => {
  assert.equal(lineBusyReason(1013), 'line_busy');
  assert.equal(lineBusyReason(1006), 'connection_lost');
  assert.equal(lineBusyReason(1000), 'connection_lost');
});

test('test_erle_action_sets_readout', () => {
  let s = initialState();
  assert.equal(s.readouts.erle, null);
  s = reduce(s, { event: 'erle', db: 23.4 });
  assert.equal(s.readouts.erle, 23.4);
  // Unmeasured (the browser's canceller is on): back to a dash.
  s = reduce(s, { event: 'erle', db: null });
  assert.equal(s.readouts.erle, null);
  // A new call starts unmeasured.
  s = reduce(reduce(s, { event: 'erle', db: 20 }), { event: 'call', phase: 'connecting' });
  assert.equal(s.readouts.erle, null);
});

test('test_note_action_adds_a_note_to_the_log', () => {
  const s = reduce(initialState(), { event: 'note', text: 'Kept our echo canceller.' });
  assert.deepEqual(s.log, [{ kind: 'note', text: 'Kept our echo canceller.' }]);
  assert.equal(s.page, 'idle');
});
