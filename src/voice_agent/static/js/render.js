// DOM rendering for the call page. Every server-sent string goes in through
// textContent, never innerHTML.
import { agentState } from './state.js';
import { buildRows, focusInGrid, scrollTargetFor, slotState } from './schedule.js';

const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const MONTHS = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
];

const AGENT_LABELS = {
  listening: 'Listening',
  thinking: 'Thinking',
  speaking: 'Receptionist speaking',
};

const SLOT_WORDS = { free: 'free', taken: 'taken', off: 'not working', checking: 'being checked', new: 'booked now' };

// Dates are calendar days, so read them in UTC to keep the local zone out of it.
function utcDate(iso) {
  return new Date(`${iso}T00:00:00Z`);
}

export function weekdayName(iso) {
  return WEEKDAYS[utcDate(iso).getUTCDay()];
}

export function dayHeading(iso) {
  const d = utcDate(iso);
  return `${WEEKDAYS[d.getUTCDay()]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`;
}

function shortDay(iso) {
  const d = utcDate(iso);
  return `${WEEKDAYS[d.getUTCDay()].slice(0, 3)} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()].slice(0, 3)}`;
}

export function formatMs(ms) {
  if (ms == null) return '—';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

export function formatDb(db) {
  return db == null ? '— dB' : `${Math.round(db)} dB`;
}

export function formatClock(ms) {
  const total = Math.floor(ms / 1000);
  const mm = String(Math.floor(total / 60)).padStart(2, '0');
  const ss = String(total % 60).padStart(2, '0');
  return `${mm}:${ss}`;
}

export function stateLabel(state) {
  switch (state.page) {
    case 'connecting':
      return { key: 'connecting', text: 'Connecting…' };
    case 'in_call': {
      const key = agentState(state);
      return { key, text: AGENT_LABELS[key] };
    }
    case 'ended':
      return { key: 'ended', text: 'Call ended' };
    case 'error':
      return { key: 'error', text: 'Not connected' };
    default:
      return { key: 'idle', text: 'Ready' };
  }
}

// The tool line's key arguments, taken from the server's canonical focus rather
// than the raw args, which can carry the caller's name and phone.
export function toolMeta(ev) {
  const focus = ev.focus;
  if (!focus?.date) return '';
  const when = focus.time
    ? `${weekdayName(focus.date).slice(0, 3)} ${focus.time}`
    : shortDay(focus.date);
  return focus.doctor ? `${focus.doctor} · ${when}` : when;
}

function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

// ---------- Conversation ----------

function cutTag() {
  return make('span', 'cut-tag', 'cut off');
}

function entryNode(entry) {
  if (entry.kind === 'tool') {
    const ev = entry.tool;
    const node = make('div', 'entry entry-tool');
    node.append(ev.name ?? 'tool');
    const meta = toolMeta(ev);
    if (meta) node.append(' ', make('span', 'tool-meta', meta));
    node.append(make('br'), entry.text);
    if (ev.ms != null) node.append(' ', make('span', 'tool-meta', `· ${formatMs(ev.ms)}`));
    return node;
  }
  if (entry.kind === 'note') return make('div', 'entry entry-note', entry.text);
  if (entry.kind === 'holding') {
    const node = make('div', 'entry entry-holding', entry.text);
    if (entry.cutOff) node.append(cutTag());
    return node;
  }
  const caller = entry.kind === 'caller';
  const node = make('div', `entry entry-${caller ? 'caller' : 'agent'}`);
  node.append(make('span', 'who', caller ? 'You' : 'Receptionist'), entry.text);
  if (entry.cutOff) node.append(cutTag());
  return node;
}

let idleTemplate = null;
const rendered = new WeakMap(); // log element -> { entries, nodes, error }

// Updates #log in place: new entries are appended and a reply that got cut off
// gains its tag, so the live region announces only what's new.
export function renderLog(el, log, { error = null } = {}) {
  if (!idleTemplate) {
    const idle = el.querySelector('.idle');
    idleTemplate = idle ? idle.cloneNode(true) : make('div', 'idle');
  }
  let view = rendered.get(el);
  // Within a call the log only grows; a new call starts from an empty log.
  if (!view || log.length < view.entries.length) {
    el.replaceChildren();
    view = { entries: [], nodes: [], error: null };
    rendered.set(el, view);
  }

  const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 24;

  if (log.length || error) el.querySelector(':scope > .idle')?.remove();
  log.forEach((entry, i) => {
    const before = view.entries[i];
    if (before === entry) return;
    view.entries[i] = entry;
    if (before) {
      // The only change the reducer makes to an existing entry is cutting it off.
      // Add the tag in place so the live region doesn't read the reply again.
      if (entry.cutOff && !before.cutOff) view.nodes[i].append(cutTag());
      return;
    }
    view.nodes[i] = entryNode(entry);
    el.insertBefore(view.nodes[i], view.error);
  });

  if (error !== (view.error?.textContent ?? null)) {
    view.error?.remove();
    view.error = error ? make('p', 'entry entry-error', error) : null;
    if (view.error) el.append(view.error);
  }

  if (!log.length && !error && !el.querySelector(':scope > .idle')) {
    el.append(idleTemplate.cloneNode(true));
  }

  if (atBottom) el.scrollTop = el.scrollHeight;
}

// ---------- Typing box ----------

const BEFORE_CALL = {
  text: 'Start a call to talk to the receptionist.',
  hint: 'Your words appear here as you speak',
};

export function composerView(state) {
  if (state.page === 'in_call') {
    const hint = 'Sent when you pause';
    if (state.draft) {
      const { settled, tail } = state.draft;
      return { mode: 'hearing', text: settled + tail, settled, tail, hint };
    }
    return {
      mode: 'waiting',
      text: 'Start talking. Your words appear here.',
      settled: '',
      tail: '',
      hint,
    };
  }
  const text = state.page === 'connecting' ? 'Connecting…' : BEFORE_CALL.text;
  return { mode: 'idle', text, settled: '', tail: '', hint: BEFORE_CALL.hint };
}

export function renderComposer(el, state) {
  const view = composerView(state);
  const doc = el.ownerDocument ?? document;
  const span = (cls, text) => {
    const node = doc.createElement('span');
    node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  };
  el.dataset.state = view.mode;
  const draft = el.querySelector('.draft');
  if (view.mode === 'hearing') {
    draft.replaceChildren(span('settled', view.settled), span('tail', view.tail), span('caret'));
  } else {
    draft.replaceChildren(view.text);
  }
  el.querySelector('.hint').textContent = view.hint;
}

// ---------- Readouts ----------

const READOUTS = {
  stt: ['readoutStt', formatMs],
  llm: ['readoutLlm', formatMs],
  stop: ['readoutStop', formatMs],
  erle: ['readoutErle', formatDb],
};

export function renderReadouts(state) {
  for (const [key, [id, format]] of Object.entries(READOUTS)) {
    const value = document.querySelector(`#${id} .readout-value`);
    if (value) value.textContent = format(state.readouts[key]);
  }
}

// The echo canceller switch: pressed while our canceller is on.
export function renderAecToggle(button, mode) {
  button.setAttribute('aria-pressed', String(mode === 'ours'));
}

// ---------- Top bar ----------

const clock = { startedAt: null, timer: null };

function showClock(ms) {
  document.getElementById('timer').textContent = formatClock(ms);
}

function stopClock() {
  clearInterval(clock.timer);
  clock.timer = null;
}

// The timer runs from in_call, freezes when the call ends or fails, and resets
// to 00:00 when the next call starts connecting.
function updateClock(page) {
  if (page === 'in_call') {
    if (clock.startedAt == null) {
      clock.startedAt = performance.now();
      showClock(0);
    }
    if (!clock.timer) {
      clock.timer = setInterval(() => showClock(performance.now() - clock.startedAt), 250);
    }
    return;
  }
  if (clock.timer) showClock(performance.now() - clock.startedAt);
  stopClock();
  clock.startedAt = null;
  if (page === 'connecting') showClock(0);
}

export function renderState(state) {
  const label = stateLabel(state);
  const stateEl = document.getElementById('agentState');
  stateEl.textContent = label.text;
  stateEl.dataset.state = label.key;

  const button = document.getElementById('callButton');
  const live = state.page === 'connecting' || state.page === 'in_call';
  button.textContent = live ? 'End call' : 'Start call';
  button.dataset.mode = live ? 'end' : 'start';

  updateClock(state.page);
}

// ---------- Schedule ----------

export function renderScheduleDate(el, iso) {
  el.textContent = iso ? dayHeading(iso) : 'Loading…';
}

export function renderScheduleNote(el, text) {
  el.replaceChildren(make('p', 'grid-note', text));
}

function shortName(name) {
  return name.replace(/^Dr\.?\s+/, '');
}

// marks: { focus, bookedNow } from the page state.
export function renderSchedule(el, day, marks) {
  const rows = buildRows(day);
  if (!rows.length) {
    renderScheduleNote(el, `No doctors work on ${weekdayName(day.date)}.`);
    return;
  }
  const focus = marks.focus?.date === day.date ? marks.focus : null;
  const focusCell = focus ? focusInGrid(day, focus) : false;

  const table = make('table', 'slots');
  const headRow = make('tr');
  headRow.append(make('th', null, ''));
  for (const doctor of day.doctors) {
    const th = make('th');
    th.scope = 'col';
    th.title = doctor.specialization ? `${doctor.name}, ${doctor.specialization}` : doctor.name;
    th.append(make('i', 'swatch'), shortName(doctor.name));
    if (focus && focus.doctor === doctor.name && !focusCell) th.classList.add('focus');
    headRow.append(th);
  }
  table.append(make('thead'));
  table.tHead.append(headRow);

  const body = make('tbody');
  let checkingCell = null;
  let newCell = null;
  for (const time of rows) {
    const tr = make('tr');
    const th = make('th', 'time', time);
    th.scope = 'row';
    tr.append(th);
    for (const doctor of day.doctors) {
      const state = slotState(day, doctor.name, time, marks);
      const td = make('td', `slot ${state}`);
      if (state === 'new') td.textContent = 'booked now';
      else if (state !== 'free') td.append(make('span', 'vh', SLOT_WORDS[state]));
      if (state === 'checking') checkingCell = td;
      else if (state === 'new') newCell = td;
      tr.append(td);
    }
    body.append(tr);
  }
  table.append(body);
  el.replaceChildren(table);

  // Bring the checked (else the newly booked) slot into view inside the grid's
  // own scroller only, so the page itself never scrolls (on phones the grid
  // doesn't scroll at all). Only when the target changes, so a re-draw of the
  // same day doesn't pull the grid back after the visitor scrolled it.
  const target = checkingCell || newCell;
  const key = target ? `${day.date}|${checkingCell ? 'focus' : 'new'}|${target.cellIndex}|${target.parentNode.rowIndex}` : null;
  if (key !== lastScrollKey) {
    lastScrollKey = key;
    if (target && el.scrollHeight > el.clientHeight) scrollCellIntoView(el, target);
  }
}

let lastScrollKey = null;

function scrollCellIntoView(el, cell) {
  const box = cell.getBoundingClientRect();
  const cellTop = box.top - el.getBoundingClientRect().top + el.scrollTop;
  const header = el.querySelector('thead');
  const top = scrollTargetFor(
    cellTop,
    box.height,
    el.scrollTop,
    el.clientHeight,
    header ? header.getBoundingClientRect().height : 0,
  );
  if (top === null) return;
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  el.scrollTo({ top, behavior: calm ? 'instant' : 'smooth' });
}
