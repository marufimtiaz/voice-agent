// DOM rendering for the call page. Every server-sent string goes in through
// textContent, never innerHTML.
import { agentState } from './state.js';
import { buildRows, clockLabel, focusInGrid, offLabel, scrollTargetFor, slotState } from './schedule.js';

const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const MONTHS = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
];

const AGENT_LABELS = {
  listening: 'Listening',
  thinking: 'Thinking',
  speaking: 'Speaking',
};

// Screen-reader words for the cells that show no text of their own.
const SLOT_WORDS = { off: 'not working', checking: 'being checked' };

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

// The same values split into the number and its unit, which the readouts set
// in different sizes.
export function formatParts(ms) {
  if (ms == null) return { value: '—', unit: '' };
  if (ms < 1000) return { value: String(Math.round(ms)), unit: 'ms' };
  return { value: (ms / 1000).toFixed(1), unit: 's' };
}

export function formatDbParts(db) {
  return { value: db == null ? '—' : String(Math.round(db)), unit: 'dB' };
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

const SVG_NS = 'http://www.w3.org/2000/svg';

// A decorative inline icon: shapes are [tag, attributes] pairs.
function icon(viewBox, shapes) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', viewBox);
  svg.setAttribute('aria-hidden', 'true');
  for (const [tag, attrs] of shapes) {
    const shape = document.createElementNS(SVG_NS, tag);
    for (const [name, value] of Object.entries(attrs)) shape.setAttribute(name, value);
    svg.append(shape);
  }
  return svg;
}

const ICONS = {
  headset: ['0 0 24 24', [
    ['path', { d: 'M4 14v-2a8 8 0 0 1 16 0v2' }],
    ['rect', { x: 3, y: 13, width: 4, height: 6, rx: 2 }],
    ['rect', { x: 17, y: 13, width: 4, height: 6, rx: 2 }],
    ['path', { d: 'M19 19c0 1.5-2 2.5-5 2.5' }],
  ]],
  lookup: ['0 0 16 16', [['circle', { cx: 7, cy: 7, r: 4.5 }], ['path', { d: 'M10.5 10.5l3.5 3.5' }]]],
  change: ['0 0 16 16', [['path', { d: 'M3 8.5l3 3 7-7.5' }]]],
  tick: ['0 0 16 16', [['path', { d: 'M3.5 8.5l3 3 6-7' }]]],
  cut: ['0 0 16 16', [['path', { d: 'M4 3v10M9 3l4 10' }]]],
};

const useIcon = (name) => icon(...ICONS[name]);

// Tool statuses that changed the appointment book, and the one that found a slot open.
const CHANGED = new Set(['confirmed', 'rescheduled', 'cancelled']);

function resultClass(status) {
  if (status === 'available') return 'res-ok';
  if (CHANGED.has(status)) return 'res-done';
  return 'res-info';
}

const WHO = { caller: 'You', agent: 'Receptionist' };

// What one log entry shows, before any markup.
export function entryParts(entry) {
  const parts = {
    kind: entry.kind,
    who: WHO[entry.kind] ?? null,
    text: entry.text,
    cutOff: !!entry.cutOff,
    toolName: null,
    meta: '',
    result: null,
    resultClass: null,
    ms: null,
  };
  if (entry.kind === 'tool') {
    const ev = entry.tool;
    parts.toolName = ev.name ?? 'tool';
    parts.meta = toolMeta(ev);
    parts.result = entry.text.replace(/^→\s*/, '');
    parts.resultClass = resultClass(ev.status);
    parts.ms = ev.ms != null ? formatMs(ev.ms) : null;
  }
  return parts;
}

function cutTag() {
  const tag = make('span', 'cut-tag');
  tag.append(useIcon('cut'), 'cut off');
  return tag;
}

// Marks a rendered reply as cut off: the tag goes in its "Receptionist" line,
// or at the end of a line that has none (the holding line).
function markCutOff(node) {
  node.classList.add('cutoff');
  (node.querySelector('.who') ?? node).append(cutTag());
  node.querySelector('.said')?.append(make('span', 'stop'));
}

function toolNode(parts) {
  const node = make('div', 'entry aside tool');
  const ico = make('span', 'ico');
  ico.append(useIcon(parts.resultClass === 'res-done' ? 'change' : 'lookup'));
  const label = make('span');
  label.append(make('b', null, parts.toolName));
  if (parts.meta) label.append(' ', make('span', 'args', parts.meta));
  node.append(ico, label);
  if (parts.result) {
    const res = make('span', `res ${parts.resultClass}`);
    if (parts.resultClass !== 'res-info') res.append(useIcon('tick'));
    res.append(parts.result);
    node.append(res);
  }
  if (parts.ms) node.append(make('span', 'ms', parts.ms));
  return node;
}

function entryNode(entry) {
  const parts = entryParts(entry);
  let node;
  if (parts.kind === 'tool') return toolNode(parts);
  if (parts.kind === 'note') return make('p', 'entry aside note', parts.text);
  if (parts.kind === 'holding') {
    node = make('p', 'entry aside hold', parts.text);
  } else if (parts.kind === 'caller') {
    node = make('div', 'entry you');
    node.append(make('span', 'who', parts.who), make('p', 'bubble', parts.text));
  } else {
    node = make('div', 'entry her');
    const avatar = make('span', 'avatar');
    avatar.append(useIcon('headset'));
    node.append(avatar, make('p', 'who', parts.who), make('p', 'said', parts.text));
  }
  if (parts.cutOff) markCutOff(node);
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
      if (entry.cutOff && !before.cutOff) markCutOff(view.nodes[i]);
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
      // The server sends both parts without edge spaces.
      const text = [settled, tail].filter(Boolean).join(' ');
      return { mode: 'hearing', text, settled, tail, hint };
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
    // A space between the parts, as the server sends each without edge spaces.
    const gap = view.settled && view.tail ? [' '] : [];
    draft.replaceChildren(
      span('settled', view.settled), ...gap, span('tail', view.tail), span('caret'));
  } else {
    draft.replaceChildren(view.text);
  }
  el.querySelector('.hint').textContent = view.hint;
}

// ---------- Readouts ----------

const READOUTS = {
  stt: ['readoutStt', formatParts],
  llm: ['readoutLlm', formatParts],
  stop: ['readoutStop', formatParts],
  erle: ['readoutErle', formatDbParts],
};

// The number, then its unit in a <small>, both as text.
export function renderReadouts(state) {
  for (const [key, [id, format]] of Object.entries(READOUTS)) {
    const el = document.querySelector(`#${id} .readout-value`);
    if (!el) continue;
    const { value, unit } = format(state.readouts[key]);
    if (el.textContent === value + unit) continue;
    el.replaceChildren(value);
    if (unit) el.append(make('small', null, unit));
  }
}

// The echo canceller switch: pressed while our canceller is on.
export function renderAecToggle(button, mode) {
  button.setAttribute('aria-pressed', String(mode === 'ours'));
}

// ---------- Call panel ----------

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

// The page's phase goes on <body> for the CSS: it shows the timer from
// connecting on (frozen after the call) and the "by voice" subline only before.
export function renderState(state) {
  document.body.dataset.page = state.page;
  const label = stateLabel(state);
  const stateEl = document.getElementById('agentState');
  stateEl.textContent = label.text;
  stateEl.dataset.state = label.key;

  // Only the label changes, so the phone icon stays. While connecting the
  // button already reads End call and stays clickable: it is the only way out
  // of an unanswered mic prompt or a socket that never opens (app.js ends the
  // call, and Call.start() stops a mic granted after that).
  const button = document.getElementById('callButton');
  const live = state.page === 'connecting' || state.page === 'in_call';
  button.querySelector('.call-label').textContent = live ? 'End call' : 'Start call';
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

// A doctor's column head: initial badge, name, specialization. A doctor off
// all day gets a quiet badge.
function doctorHead(doctor) {
  const th = make('th', doctor.hours ? 'doc' : 'doc away');
  th.scope = 'col';
  th.title = doctor.specialization ? `${doctor.name}, ${doctor.specialization}` : doctor.name;
  th.append(make('span', 'init', shortName(doctor.name).charAt(0).toUpperCase()), make('b', null, doctor.name));
  if (doctor.specialization) th.append(make('span', 'spec', doctor.specialization));
  return th;
}

// Times are labelled on the hour (bold) and half hour (small); the :15 and
// :45 rows keep theirs for screen readers only.
function timeHead(time) {
  const minutes = time.slice(3);
  const kind = minutes === '00' ? 't-hour' : minutes === '30' ? 't-half' : 't-quarter';
  const th = make('th', `time ${kind}`);
  th.scope = 'row';
  if (kind === 't-quarter') th.append(make('span', 'vh', clockLabel(time)));
  else th.textContent = clockLabel(time);
  return th;
}

function slotCell(state) {
  const td = make('td', `slot ${state}`);
  if (state === 'taken') td.append(make('span', null, 'Taken'));
  else if (state === 'new') td.append(useIcon('tick'), make('span', null, 'Booked now'));
  else if (state === 'checking') td.append(useIcon('lookup'), make('span', 'vh', SLOT_WORDS.checking));
  return td;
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
  const head = make('thead');
  const headRow = make('tr');
  headRow.append(make('th', null, ''));
  for (const doctor of day.doctors) {
    const th = doctorHead(doctor);
    if (focus && focus.doctor === doctor.name && !focusCell) th.classList.add('focus');
    headRow.append(th);
  }
  head.append(headRow);
  table.append(head);

  const body = make('tbody');
  let checking = null;
  let booked = null;
  // Each not-working run is one cell spanning its rows, labelled at the top.
  const spanLeft = day.doctors.map(() => 0);
  rows.forEach((time, i) => {
    const tr = make('tr');
    tr.append(timeHead(time));
    day.doctors.forEach((doctor, d) => {
      if (spanLeft[d] > 0) {
        spanLeft[d] -= 1;
        return;
      }
      const state = slotState(day, doctor.name, time, marks);
      const td = slotCell(state);
      if (state === 'off') {
        let run = 1;
        while (i + run < rows.length && slotState(day, doctor.name, rows[i + run]) === 'off') run += 1;
        td.rowSpan = run;
        spanLeft[d] = run - 1;
        const label = offLabel(day, doctor.name, time);
        td.append(label ? make('span', 'off-label', label) : make('span', 'vh', SLOT_WORDS.off));
      }
      const at = { td, key: `${doctor.name}|${time}` };
      if (state === 'checking') checking = at;
      else if (state === 'new') booked = at;
      tr.append(td);
    });
    body.append(tr);
  });
  table.append(body);
  el.replaceChildren(table);

  // Bring the checked (else the newly booked) slot into view inside the grid's
  // own scroller only, so the page itself never scrolls (on phones the grid
  // doesn't scroll at all). Only when the target changes, so a re-draw of the
  // same day doesn't pull the grid back after the visitor scrolled it.
  const target = checking || booked;
  const key = target ? `${day.date}|${checking ? 'focus' : 'new'}|${target.key}` : null;
  if (key !== lastScrollKey) {
    lastScrollKey = key;
    if (target && el.scrollHeight > el.clientHeight) scrollCellIntoView(el, target.td);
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
