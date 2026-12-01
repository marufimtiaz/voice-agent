// The call page: holds the state, re-renders on every change and keeps the
// appointment book in step with it. call.js feeds dispatch() during a call.
import { Call } from './call.js';
import { initialState, reduce } from './state.js';
import { addDays, firstWorkingDay } from './schedule.js';
import {
  renderAecToggle,
  renderComposer,
  renderLog,
  renderReadouts,
  renderSchedule,
  renderScheduleDate,
  renderScheduleNote,
  renderState,
} from './render.js';
import { Trace } from './traces.js';

const $ = (id) => document.getElementById(id);

const els = {
  callButton: $('callButton'),
  aecToggle: $('aecToggle'),
  log: $('log'),
  composer: $('composer'),
  scheduleDate: $('scheduleDate'),
  scheduleGrid: $('scheduleGrid'),
  prev: $('schedulePrev'),
  next: $('scheduleNext'),
};

const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const token = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

const traces = {
  caller: new Trace($('traceCaller'), token('--caller'), { reducedMotion }),
  agent: new Trace($('traceAgent'), token('--agent'), { reducedMotion }),
};

let state = initialState();
let call = null;
let aecMode = 'ours'; // our echo canceller, or the browser's
const days = new Map(); // date -> /api/schedule payload
let scheduleError = null; // date whose fetch failed

const requests = new Map(); // date -> number of the latest fetch for it

// Fetches a day; `latest` is false if a newer fetch of the same date was sent
// meanwhile. Only the latest is stored: an older response may predate a booking
// or cancellation, and "booked now" depends on what the fetched day says.
async function fetchDay(date) {
  const n = (requests.get(date) ?? 0) + 1;
  requests.set(date, n);
  const res = await fetch(`/api/schedule?date=${encodeURIComponent(date)}`);
  if (!res.ok) throw new Error(`schedule ${date}: HTTP ${res.status}`);
  const day = await res.json();
  const latest = requests.get(date) === n;
  if (latest) days.set(day.date, day);
  return { day, latest };
}

async function loadDay(date) {
  try {
    if (!(await fetchDay(date)).latest) return; // the newer fetch will draw
    if (scheduleError === date) scheduleError = null;
  } catch (err) {
    console.error(err);
    scheduleError = date;
  }
  // The visitor may have moved on while this was in flight.
  if (date === state.scheduleDate) drawSchedule();
}

function drawSchedule() {
  renderScheduleDate(els.scheduleDate, state.scheduleDate);
  const day = days.get(state.scheduleDate);
  if (day) {
    renderSchedule(els.scheduleGrid, day, { focus: state.focus, bookedNow: state.bookedNow });
  } else if (scheduleError && scheduleError === state.scheduleDate) {
    renderScheduleNote(els.scheduleGrid, "Couldn't load the appointment book. Try another day or reload.");
  } else {
    renderScheduleNote(els.scheduleGrid, 'Loading the appointment book…');
  }
}

function render(prev) {
  renderState(state);
  renderReadouts(state);
  if (prev.log !== state.log || prev.error !== state.error) {
    renderLog(els.log, state.log, { error: state.error });
  }

  if (prev.draft !== state.draft || prev.page !== state.page) {
    renderComposer(els.composer, state);
  }

  const dateChanged = prev.scheduleDate !== state.scheduleDate;
  // Always fetch: a cached copy is drawn meanwhile but may be out of date.
  if (state.scheduleDate && (dateChanged || prev.refetch !== state.refetch)) {
    loadDay(state.scheduleDate);
  }
  if (dateChanged || prev.focus !== state.focus || prev.bookedNow !== state.bookedNow) {
    drawSchedule();
  }

  if (state.page === 'in_call' && prev.page !== 'in_call') {
    traces.caller.start();
    traces.agent.start();
  } else if (state.page !== 'in_call' && prev.page === 'in_call') {
    traces.caller.stop();
    traces.agent.stop();
  }
}

function dispatch(action) {
  const prev = state;
  state = reduce(state, action);
  if (state !== prev) render(prev);
}

function todayIso() {
  const now = new Date();
  const mm = String(now.getMonth() + 1).padStart(2, '0');
  const dd = String(now.getDate()).padStart(2, '0');
  return `${now.getFullYear()}-${mm}-${dd}`;
}

function step(n) {
  if (state.scheduleDate) dispatch({ event: 'show_date', date: addDays(state.scheduleDate, n) });
}

function onLevels({ caller, agent }) {
  if (caller != null) traces.caller.push(caller);
  if (agent != null) traces.agent.push(agent);
}

// A switch that couldn't get the mic it needed went back to the old mode.
function onAecMode(mode) {
  aecMode = mode;
  renderAecToggle(els.aecToggle, aecMode);
}

// start() must begin inside this handler: iOS only unlocks audio in a gesture.
els.callButton.addEventListener('click', () => {
  if (state.page === 'connecting' || state.page === 'in_call') {
    call?.end();
    return;
  }
  call = new Call({ dispatch, onLevels, onCut: () => traces.agent.markCut(), onAecMode, aecMode });
  call.start();
});

// Works before a call too: the next call starts with the chosen canceller.
els.aecToggle.addEventListener('click', () => {
  aecMode = aecMode === 'ours' ? 'browser' : 'ours';
  renderAecToggle(els.aecToggle, aecMode);
  call?.setAecMode(aecMode);
});

els.prev.addEventListener('click', () => step(-1));
els.next.addEventListener('click', () => step(1));

window.__voiceAgent = { dispatch };

renderState(state);
renderComposer(els.composer, state);
renderAecToggle(els.aecToggle, aecMode);
firstWorkingDay(async (date) => (await fetchDay(date)).day, todayIso())
  .then((day) => {
    // A tool event may already have moved the schedule; don't override it.
    if (!state.scheduleDate) dispatch({ event: 'show_date', date: day.date });
  })
  .catch((err) => {
    console.error(err);
    els.scheduleDate.textContent = 'Appointment book';
    renderScheduleNote(els.scheduleGrid, "Couldn't load the appointment book. Check the server is running, then reload.");
  });
