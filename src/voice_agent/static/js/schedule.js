// Pure schedule maths for the grid: no DOM, no globals.
import { bookedKey } from './state.js';

const STEP = 15;

function toMinutes(hhmm) {
  const [h, m] = hhmm.split(':').map(Number);
  return h * 60 + m;
}

function toHHMM(min) {
  const h = String(Math.floor(min / 60)).padStart(2, '0');
  const m = String(min % 60).padStart(2, '0');
  return `${h}:${m}`;
}

// The start of the 15-minute slot a time falls in: '10:10' -> '10:00'. The
// model can ask about a time off the quarter hour (the tool then says
// invalid_time), and the grid still shows which slot that was.
function slotStart(hhmm) {
  return toHHMM(Math.floor(toMinutes(hhmm) / STEP) * STEP);
}

function inHours(doctor, time) {
  if (!doctor.hours) return false;
  const t = toMinutes(time);
  return t >= toMinutes(doctor.hours[0]) && t < toMinutes(doctor.hours[1]);
}

// Union of every doctor's working hours in 15-minute steps; [] if nobody works.
export function buildRows(day) {
  const working = day.doctors.filter((d) => d.hours);
  if (!working.length) return [];
  const start = Math.min(...working.map((d) => toMinutes(d.hours[0])));
  const end = Math.max(...working.map((d) => toMinutes(d.hours[1])));
  const rows = [];
  for (let t = start; t < end; t += STEP) rows.push(toHHMM(t));
  return rows;
}

// A row time as the book shows it, without a leading zero: '09:30' -> '9:30'.
export function clockLabel(hhmm) {
  return hhmm.replace(/^0(?=\d:)/, '');
}

// The text for a doctor's not-working cell at this row, or null. Only the
// first row of each not-working run gets one: the first row of the day for a
// doctor who is off, the first row before they start, and their end time.
export function offLabel(day, doctorName, time) {
  const doctor = day.doctors.find((d) => d.name === doctorName);
  const firstRow = buildRows(day)[0];
  if (!doctor?.hours) return time === firstRow ? 'Not working today' : null;
  const [start, end] = doctor.hours;
  if (time === firstRow && toMinutes(time) < toMinutes(start)) return `Starts at ${clockLabel(start)}`;
  if (time === end) return `Not working after ${clockLabel(end)}`;
  return null;
}

// Priority: off, then new (booked this call), then checking (current focus), then taken.
// 'new' needs the booking in the fetched day too: one made this call and then
// cancelled or moved shows as free once the day is refetched.
export function slotState(day, doctorName, time, { focus = null, bookedNow = [] } = {}) {
  const doctor = day.doctors.find((d) => d.name === doctorName);
  if (!doctor || !inHours(doctor, time)) return 'off';
  if (doctor.booked.includes(time) && bookedNow.includes(bookedKey(day.date, doctorName, time))) {
    return 'new';
  }
  if (
    focus &&
    focus.date === day.date &&
    focus.doctor === doctorName &&
    focus.time &&
    slotStart(focus.time) === time
  ) {
    return 'checking';
  }
  return doctor.booked.includes(time) ? 'taken' : 'free';
}

// True when the focus falls in a slot drawn as a cell of its own: a slot the
// focused doctor works that day. Otherwise (no time, or the doctor is off then)
// the grid outlines the doctor's column header instead.
export function focusInGrid(day, focus) {
  if (!focus?.time || focus.date !== day.date) return false;
  return slotState(day, focus.doctor, slotStart(focus.time)) !== 'off';
}

export function addDays(iso, n) {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

// The first day from startIso (inclusive) on which any doctor works.
export async function firstWorkingDay(fetchDay, startIso, maxDays = 7) {
  let day;
  for (let i = 0; i < maxDays; i++) {
    day = await fetchDay(addDays(startIso, i));
    if (day.doctors.some((d) => d.hours)) return day;
  }
  return day;
}

// Where to set a scroller's scrollTop so a cell is in view, or null if it
// already is. cellTop is the cell's offset within the scroller's content,
// viewTop the current scrollTop; a sticky header covers the top headerHeight
// px of the view. A cell that has to move lands a third of the way down the
// visible body.
export function scrollTargetFor(cellTop, cellHeight, viewTop, viewHeight, headerHeight) {
  const visibleTop = viewTop + headerHeight;
  const visibleBottom = viewTop + viewHeight;
  if (cellTop >= visibleTop && cellTop + cellHeight <= visibleBottom) return null;
  return Math.max(0, cellTop - headerHeight - (viewHeight - headerHeight) / 3);
}
