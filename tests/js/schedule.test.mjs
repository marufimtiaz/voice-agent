import test from 'node:test';
import assert from 'node:assert/strict';

import { buildRows, firstWorkingDay, slotState } from '../../src/voice_agent/static/js/schedule.js';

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
