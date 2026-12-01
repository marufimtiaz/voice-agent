import test from 'node:test';
import assert from 'node:assert/strict';

import { buildRows, clockLabel, firstWorkingDay, focusInGrid, offLabel, scrollTargetFor, slotState } from '../../src/voice_agent/static/js/schedule.js';

const day = (date, doctors) => ({ date, slot_minutes: 15, doctors });

const DAY = day('2026-12-01', [
  { name: 'Dr A', specialization: 'GP', hours: ['09:00', '10:00'], booked: ['09:15'] },
  { name: 'Dr B', specialization: 'ENT', hours: ['09:30', '10:30'], booked: [] },
]);

test('rows_are_the_union_of_hours_in_15_minute_steps', () => {
  assert.deepEqual(buildRows(DAY), [
    '09:00', '09:15', '09:30', '09:45', '10:00', '10:15',
  ]);
});

test('test_closed_day_has_no_rows', () => {
  assert.deepEqual(
    buildRows(day('2026-11-29', [{ name: 'Dr A', specialization: 'GP', hours: null, booked: [] }])),
    [],
  );
  assert.deepEqual(buildRows(day('2026-11-29', [])), []);
});

test('test_slot_states', () => {
  const ctx = { focus: null, bookedNow: [] };
  assert.equal(slotState(DAY, 'Dr A', '10:00', ctx), 'off');
  assert.equal(slotState(DAY, 'Dr B', '09:00', ctx), 'off');
  assert.equal(slotState(DAY, 'Dr A', '09:15', ctx), 'taken');
  assert.equal(slotState(DAY, 'Dr A', '09:00', ctx), 'free');

  const focus = { date: '2026-12-01', doctor: 'Dr A', time: '09:00' };
  assert.equal(slotState(DAY, 'Dr A', '09:00', { focus, bookedNow: [] }), 'checking');
  assert.equal(slotState(DAY, 'Dr A', '09:30', { focus, bookedNow: [] }), 'free');
  assert.equal(
    slotState(DAY, 'Dr A', '09:00', { focus: { ...focus, date: '2026-12-02' }, bookedNow: [] }),
    'free',
  );

  // booked during the call: new wins over taken
  const bookedNow = ['2026-12-01|Dr A|09:15'];
  assert.equal(slotState(DAY, 'Dr A', '09:15', { focus: null, bookedNow }), 'new');
});

test('booked_now_shows_only_while_the_database_has_the_booking', () => {
  // Booked this call, then cancelled (or moved away by a reschedule): after the
  // refetch the slot is free in the database, so it's free on the grid too.
  const bookedNow = ['2026-12-01|Dr A|09:00'];
  assert.equal(slotState(DAY, 'Dr A', '09:00', { focus: null, bookedNow }), 'free');
  const focus = { date: '2026-12-01', doctor: 'Dr A', time: '09:00' };
  assert.equal(slotState(DAY, 'Dr A', '09:00', { focus, bookedNow }), 'checking');
});

test('rescheduling_a_slot_booked_this_call_leaves_only_the_new_one_marked', () => {
  // Booked 09:00 this call, then moved to 09:45: both keys are in bookedNow, but
  // the refetched day has only 09:45 booked.
  const moved = day('2026-12-01', [{ name: 'Dr A', hours: ['09:00', '10:00'], booked: ['09:45'] }]);
  const bookedNow = ['2026-12-01|Dr A|09:00', '2026-12-01|Dr A|09:45'];
  assert.equal(slotState(moved, 'Dr A', '09:00', { bookedNow }), 'free');
  assert.equal(slotState(moved, 'Dr A', '09:45', { bookedNow }), 'new');
});

test('focus_on_a_slot_the_doctor_does_not_work_is_not_in_the_grid', () => {
  // Dr B starts at 09:30; 09:00 is a row (Dr A works it) but Dr B's cell is off,
  // so the outline goes on Dr B's column header instead.
  assert.equal(focusInGrid(DAY, { date: '2026-12-01', doctor: 'Dr B', time: '09:00' }), false);
  assert.equal(focusInGrid(DAY, { date: '2026-12-01', doctor: 'Dr B', time: '09:30' }), true);
  assert.equal(focusInGrid(DAY, { date: '2026-12-01', doctor: 'Dr A', time: null }), false);
  assert.equal(focusInGrid(DAY, null), false);
  // A day off: no hours at all.
  const off = day('2026-12-01', [{ name: 'Dr A', hours: ['09:00', '10:00'], booked: [] }, { name: 'Dr C', hours: null, booked: [] }]);
  assert.equal(focusInGrid(off, { date: '2026-12-01', doctor: 'Dr C', time: '09:00' }), false);
});

test('focus_between_quarter_hours_outlines_the_slot_that_contains_it', () => {
  // The model can ask about 09:40; the tool rejects it, but the grid still shows
  // which slot was asked about: the one that starts at 09:30.
  const focus = { date: '2026-12-01', doctor: 'Dr B', time: '09:40' };
  assert.equal(focusInGrid(DAY, focus), true);
  assert.equal(slotState(DAY, 'Dr B', '09:30', { focus }), 'checking');
  assert.equal(slotState(DAY, 'Dr B', '09:45', { focus }), 'free');
  // 10:05 sits in Dr A's 10:00 slot, which Dr A doesn't work: the header gets it.
  assert.equal(focusInGrid(DAY, { date: '2026-12-01', doctor: 'Dr A', time: '10:05' }), false);
  // A taken slot still reads as checked while it's in focus.
  assert.equal(slotState(DAY, 'Dr A', '09:15', { focus: { ...focus, doctor: 'Dr A', time: '09:29' } }), 'checking');
});

test('off_label_marks_the_start_of_each_run', () => {
  // Rows run 09:00 to 10:15. Dr B starts at 09:30; Dr A stops at 10:00.
  assert.equal(offLabel(DAY, 'Dr B', '09:00'), 'Starts at 9:30');
  assert.equal(offLabel(DAY, 'Dr B', '09:15'), null);
  assert.equal(offLabel(DAY, 'Dr A', '10:00'), 'Not working after 10:00');
  assert.equal(offLabel(DAY, 'Dr A', '10:15'), null);
  // Working rows have no label.
  for (const time of ['09:00', '09:15', '09:30', '09:45']) assert.equal(offLabel(DAY, 'Dr A', time), null);
  for (const time of ['09:30', '10:15']) assert.equal(offLabel(DAY, 'Dr B', time), null);
  // A doctor off all day: the label goes on the first row only.
  const withOff = day('2026-12-01', [...DAY.doctors, { name: 'Dr C', specialization: 'Eyes', hours: null, booked: [] }]);
  assert.equal(offLabel(withOff, 'Dr C', '09:00'), 'Not working today');
  for (const time of ['09:15', '09:30', '10:15']) assert.equal(offLabel(withOff, 'Dr C', time), null);
  assert.equal(offLabel(withOff, 'Nobody', '09:00'), 'Not working today');
});

test('clock_label_drops_the_leading_zero', () => {
  assert.equal(clockLabel('09:30'), '9:30');
  assert.equal(clockLabel('12:00'), '12:00');
  assert.equal(clockLabel('00:15'), '0:15');
});

test('test_first_working_day_skips_sunday', async () => {
  const calls = [];
  const fetchDay = async (iso) => {
    calls.push(iso);
    const closed = iso === '2026-11-29' || iso === '2026-11-30';
    return day(iso, [
      { name: 'Dr A', specialization: 'GP', hours: closed ? null : ['09:00', '10:00'], booked: [] },
    ]);
  };
  const found = await firstWorkingDay(fetchDay, '2026-11-29');
  assert.equal(found.date, '2026-12-01');
  assert.deepEqual(calls, ['2026-11-29', '2026-11-30', '2026-12-01']);
});

test('first_working_day_gives_up_after_max_days', async () => {
  let n = 0;
  const fetchDay = async (iso) => {
    n++;
    return day(iso, [{ name: 'Dr A', specialization: 'GP', hours: null, booked: [] }]);
  };
  const found = await firstWorkingDay(fetchDay, '2026-11-29', 3);
  assert.equal(n, 3);
  assert.equal(found.date, '2026-12-01');
});

test('scrollTargetFor leaves a fully visible cell alone', () => {
  // view shows content 100..500, header covers the top 30
  assert.equal(scrollTargetFor(200, 20, 100, 400, 30), null);
});

test('scrollTargetFor scrolls a cell below the view to a third of the way down', () => {
  // visible body height 370, so the cell should sit 123.33 below the header
  const target = scrollTargetFor(900, 20, 100, 400, 30);
  assert.ok(Math.abs(target - (900 - 30 - 370 / 3)) < 1e-9);
});

test('scrollTargetFor treats a cell hidden under the sticky header as out of view', () => {
  assert.notEqual(scrollTargetFor(110, 20, 100, 400, 30), null);
});

test('scrollTargetFor treats a partly clipped cell as out of view', () => {
  assert.notEqual(scrollTargetFor(490, 20, 100, 400, 30), null);
});

test('scrollTargetFor never returns a negative target', () => {
  assert.equal(scrollTargetFor(40, 20, 300, 400, 30), 0);
});
