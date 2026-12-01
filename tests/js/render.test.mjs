import test from 'node:test';
import assert from 'node:assert/strict';

import {
  composerView,
  entryParts,
  formatDbParts,
  formatParts,
  renderComposer,
  renderLog,
  renderSchedule,
  renderState,
  dayHeading,
  formatDb,
  formatClock,
  formatMs,
  stateLabel,
  toolMeta,
  weekdayName,
} from '../../src/voice_agent/static/js/render.js';
import { initialState } from '../../src/voice_agent/static/js/state.js';

import { readFileSync } from 'node:fs';

const CSS = readFileSync(new URL('../../src/voice_agent/static/app.css', import.meta.url), 'utf8');
const HTML = readFileSync(new URL('../../src/voice_agent/static/index.html', import.meta.url), 'utf8');

// The declarations of the first rule whose selector is exactly `selector`.
function rule(selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const m = CSS.match(new RegExp(`(?:^|\\n|\\})\\s*${escaped}\\s*\\{([^}]*)\\}`));
  assert.ok(m, `no rule for ${selector}`);
  return m[1];
}

// The colour a declaration paints with, with var(--x) resolved from :root.
function colourOf(selector, property) {
  const decl = rule(selector).match(new RegExp(`(?:^|;)\\s*${property}\\s*:([^;]*)`));
  assert.ok(decl, `${selector} has no ${property}`);
  const ref = decl[1].match(/var\((--[\w-]+)\)|#[0-9a-fA-F]{6}/);
  if (!ref[1]) return ref[0];
  return rule(':root').match(new RegExp(`${ref[1]}\\s*:\\s*(#[0-9a-fA-F]{6})`))[1];
}

function luminance(hex) {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a, b) {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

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
    { key: 'speaking', text: 'Speaking' },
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

test('schedule_slot_states_meet_non_text_contrast', () => {
  // WCAG 1.4.11: the marks that tell free, taken and not-working slots apart
  // need 3:1 against the paper sheet they sit on; the not-working label is
  // text, so it needs 4.5:1.
  const paper = colourOf(':root', '--paper');
  const free = colourOf('.slot.free', 'border-color');
  const taken = colourOf('.slot.taken', 'background');
  const booked = colourOf('.slot.new', 'background');
  const off = colourOf('.slot.off', 'background');
  const offEdge = colourOf('.slot.off', 'border-color');
  const offText = colourOf('.off-label', 'color');
  for (const [name, colour] of [['free outline', free], ['taken fill', taken], ['off edge', offEdge]]) {
    assert.ok(contrast(colour, paper) >= 3, `${name} ${colour} is ${contrast(colour, paper).toFixed(2)}:1`);
  }
  for (const ground of [paper, off]) {
    assert.ok(contrast(offText, ground) >= 4.5, `off label on ${ground} is ${contrast(offText, ground).toFixed(2)}:1`);
  }
  assert.ok(contrast(taken, booked) >= 3, `taken vs booked now is ${contrast(taken, booked).toFixed(2)}:1`);

  // The legend draws each state the way the grid does.
  assert.equal(colourOf('.key-free', 'border-color'), free);
  assert.equal(colourOf('.key-taken', 'background'), taken);
  assert.equal(colourOf('.key-off', 'background'), off);
  assert.equal(colourOf('.key-new', 'background'), booked);

  // Booked now also carries a tick, in the grid and in the legend.
  const legendNew = HTML.match(/<i class="key key-new"[^>]*>([\s\S]*?)<\/i>/);
  assert.ok(legendNew, 'no booked-now legend key');
  assert.match(legendNew[1], /<svg[\s\S]*<\/svg>/);

  // The old dark sheet and its hatching are gone.
  for (const token of ['--screen', '--slot', '--hatch', '--doc-1', '--tool']) {
    assert.ok(!CSS.includes(`${token}:`), `${token} is still defined`);
  }
  assert.ok(!/repeating-linear-gradient/.test(CSS), 'hatching is still drawn');
});

test('composer_view_by_page_and_draft', () => {
  const before = {
    text: 'Start a call to talk to the receptionist.',
    hint: 'Your words appear here as you speak',
  };
  const at = (page, draft = null) => composerView({ ...initialState(), page, draft });
  assert.deepEqual(at('idle'), { mode: 'idle', settled: '', tail: '', ...before });
  const waiting = at('in_call');
  assert.equal(waiting.mode, 'waiting');
  assert.equal(waiting.text, 'Start talking. Your words appear here.');
  assert.equal(waiting.hint, 'Sent when you pause');
  // The server's shape: settled and tail each without edge spaces.
  const hearing = at('in_call', { utterance: 1, settled: 'Hi', tail: 'there' });
  assert.equal(hearing.mode, 'hearing');
  assert.equal(hearing.settled, 'Hi');
  assert.equal(hearing.tail, 'there');
  assert.equal(hearing.text, 'Hi there');
  assert.equal(at('in_call', { utterance: 1, settled: '', tail: 'Hi' }).text, 'Hi');
  assert.equal(at('in_call', { utterance: 1, settled: 'Hi', tail: '' }).text, 'Hi');
  const connecting = at('connecting');
  assert.equal(connecting.mode, 'idle');
  assert.equal(connecting.text, 'Connecting…');
  assert.equal(connecting.hint, before.hint);
  for (const page of ['ended', 'error']) {
    assert.equal(at(page).mode, 'idle');
    assert.equal(at(page).text, before.text);
    assert.equal(at(page).hint, before.hint);
  }
});

// A stand-in for the typing box: strings passed to replaceChildren are text nodes.
function fakeComposer() {
  const fakeNode = (tag) => ({ tag, className: '', textContent: '', children: [] });
  const doc = { createElement: fakeNode };
  const draft = {
    children: [],
    replaceChildren(...kids) { this.children = kids; },
    get textContent() {
      return this.children.map((n) => (typeof n === 'string' ? n : n.textContent)).join('');
    },
  };
  const hint = { textContent: '' };
  const el = {
    ownerDocument: doc,
    dataset: {},
    querySelector: (sel) => (sel === '.draft' ? draft : hint),
  };
  return { el, draft, hint };
}

test('render_composer_uses_text_not_html', () => {
  const { el, draft, hint } = fakeComposer();
  renderComposer(el, {
    ...initialState(),
    page: 'in_call',
    draft: { utterance: 1, settled: '<b>x</b>', tail: 'y' },
  });
  assert.equal(el.dataset.state, 'hearing');
  const spans = draft.children.filter((n) => typeof n !== 'string');
  assert.deepEqual(spans.map((n) => n.className), ['settled', 'tail', 'caret']);
  assert.equal(spans[0].textContent, '<b>x</b>');
  assert.equal(spans[1].textContent, 'y');
  assert.equal(hint.textContent, 'Sent when you pause');
});

test('render_composer_puts_a_space_between_settled_and_tail', () => {
  const { el, draft } = fakeComposer();
  const render = (settled, tail) => {
    renderComposer(el, { ...initialState(), page: 'in_call', draft: { utterance: 1, settled, tail } });
    return draft.textContent;
  };
  // The server sends both parts without edge spaces (agreement.py joins words with ' ').
  assert.equal(render('Hi', 'there'), 'Hi there');
  assert.equal(render('Great. Could you also text me a reminder', 'the day bef'),
    'Great. Could you also text me a reminder the day bef');
  // No stray space when either part is empty.
  assert.equal(render('', 'Hi'), 'Hi');
  assert.equal(render('Hi', ''), 'Hi');
});

test('render_composer_shows_plain_text_when_not_hearing', () => {
  const { el, draft, hint } = fakeComposer();
  renderComposer(el, { ...initialState(), page: 'idle' });
  assert.equal(el.dataset.state, 'idle');
  assert.deepEqual(draft.children, ['Start a call to talk to the receptionist.']);
  assert.equal(hint.textContent, 'Your words appear here as you speak');

  renderComposer(el, { ...initialState(), page: 'in_call', draft: null });
  assert.equal(el.dataset.state, 'waiting');
  assert.deepEqual(draft.children, ['Start talking. Your words appear here.']);
  assert.equal(hint.textContent, 'Sent when you pause');

  renderComposer(el, { ...initialState(), page: 'connecting' });
  assert.equal(el.dataset.state, 'idle');
  assert.deepEqual(draft.children, ['Connecting…']);
});

// ---------- Conversation markup, against a minimal stand-in for the DOM ----------

class FakeNode {
  constructor(tag, text = null) {
    this.tag = tag;
    this.text = text; // set on text nodes only
    this.children = [];
    this.parent = null;
    this.className = '';
    this.attrs = {};
    this.dataset = {};
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.clientHeight = 0;
    const node = this;
    this.classList = {
      contains: (c) => node.className.split(/\s+/).includes(c),
      add: (c) => {
        if (!node.classList.contains(c)) node.className = `${node.className} ${c}`.trim();
      },
    };
  }

  get textContent() {
    return this.text ?? this.children.map((c) => c.textContent).join('');
  }

  set textContent(value) {
    this.replaceChildren(String(value));
  }

  setAttribute(name, value) {
    this.attrs[name] = String(value);
  }

  #adopt(kid) {
    const node = typeof kid === 'string' ? new FakeNode('#text', kid) : kid;
    node.parent?.removeChild(node);
    node.parent = this;
    return node;
  }

  append(...kids) {
    for (const kid of kids) this.children.push(this.#adopt(kid));
  }

  insertBefore(kid, ref) {
    const node = this.#adopt(kid);
    const at = ref ? this.children.indexOf(ref) : -1;
    if (at < 0) this.children.push(node);
    else this.children.splice(at, 0, node);
  }

  removeChild(node) {
    this.children = this.children.filter((c) => c !== node);
    node.parent = null;
  }

  remove() {
    this.parent?.removeChild(this);
  }

  replaceChildren(...kids) {
    for (const c of this.children) c.parent = null;
    this.children = [];
    this.append(...kids);
  }

  cloneNode() {
    const copy = new FakeNode(this.tag, this.text);
    copy.className = this.className;
    copy.append(...this.children.map((c) => c.cloneNode()));
    return copy;
  }

  *descendants() {
    for (const c of this.children) {
      yield c;
      yield* c.descendants();
    }
  }

  matches(token) {
    return token.startsWith('.') ? this.classList.contains(token.slice(1)) : this.tag === token;
  }

  // Supports 'tag', '.a', '.a .b' and ':scope > .a', which is all the tests and render.js ask.
  querySelector(selector) {
    const direct = selector.match(/^:scope > (\S+)$/);
    if (direct) return this.children.find((c) => c.matches(direct[1])) ?? null;
    const [first, ...rest] = selector.split(' ');
    for (const node of this.descendants()) {
      if (!node.matches(first)) continue;
      if (!rest.length) return node;
      const inner = node.querySelector(rest.join(' '));
      if (inner) return inner;
    }
    return null;
  }
}

function fakeDocument() {
  return {
    createElement: (tag) => new FakeNode(tag),
    createElementNS: (_ns, tag) => new FakeNode(tag),
  };
}

const TOOL = {
  name: 'check_availability',
  status: 'available',
  summary: '→ available',
  ms: 120,
  focus: { date: '2026-12-07', doctor: 'Dr. Smith', time: '10:30' },
};

test('entry_parts_by_kind', () => {
  assert.deepEqual(entryParts({ kind: 'caller', text: 'Hello' }), {
    kind: 'caller', who: 'You', text: 'Hello', cutOff: false,
    toolName: null, meta: '', result: null, resultClass: null, ms: null,
  });
  const agent = entryParts({ kind: 'agent', text: 'Hi', cutOff: true });
  assert.equal(agent.who, 'Receptionist');
  assert.equal(agent.cutOff, true);
  assert.equal(entryParts({ kind: 'holding', text: 'Let me check that for you.' }).who, null);

  const tool = entryParts({ kind: 'tool', text: TOOL.summary, tool: TOOL });
  assert.equal(tool.kind, 'tool');
  assert.equal(tool.toolName, 'check_availability');
  assert.equal(tool.meta, 'Dr. Smith · Mon 10:30');
  assert.equal(tool.result, 'available');
  assert.equal(tool.resultClass, 'res-ok');
  assert.equal(tool.ms, '120 ms');

  const badge = (status, summary = `→ ${status}`) =>
    entryParts({ kind: 'tool', text: summary, tool: { name: 'x', status, summary } });
  for (const status of ['confirmed', 'rescheduled', 'cancelled']) {
    assert.equal(badge(status).resultClass, 'res-done');
  }
  assert.equal(badge('success', '→ 3 doctors').resultClass, 'res-info');
  assert.equal(badge('success', '→ 3 doctors').result, '3 doctors');
  assert.equal(badge('failed', '→ failed: Slot already taken.').resultClass, 'res-info');
  assert.equal(badge('error').resultClass, 'res-info');
  assert.equal(entryParts({ kind: 'tool', text: '', tool: { status: 'busy' } }).toolName, 'tool');
});

function renderInto(log, opts) {
  globalThis.document = fakeDocument();
  const el = new FakeNode('div');
  const intro = new FakeNode('div');
  intro.className = 'intro idle';
  el.append(intro);
  renderLog(el, log, opts);
  return el;
}

test('log_entry_markup_test', () => {
  const log = [
    { kind: 'caller', text: '<b>Hello</b>' },
    { kind: 'holding', text: 'Let me check that for you.' },
    { kind: 'tool', text: TOOL.summary, tool: TOOL },
    { kind: 'agent', text: 'We have three doctors.', cutOff: true },
    { kind: 'note', text: 'Switched back.' },
  ];
  const el = renderInto(log);
  assert.equal(el.querySelector(':scope > .idle'), null);
  const [you, hold, tool, her, note] = el.children;

  assert.ok(you.classList.contains('you'));
  assert.equal(you.querySelector('.who').textContent, 'You');
  assert.equal(you.querySelector('.bubble').textContent, '<b>Hello</b>'); // text, not HTML

  assert.ok(hold.classList.contains('aside') && hold.classList.contains('hold'));
  assert.equal(hold.textContent, 'Let me check that for you.');

  assert.ok(tool.classList.contains('aside') && tool.classList.contains('tool'));
  assert.ok(tool.querySelector('.ico'));
  assert.equal(tool.querySelector('b').textContent, 'check_availability');
  assert.equal(tool.querySelector('.args').textContent, 'Dr. Smith · Mon 10:30');
  const res = tool.querySelector('.res');
  assert.ok(res.classList.contains('res-ok'));
  assert.equal(res.textContent, 'available');
  assert.equal(tool.querySelector('.ms').textContent, '120 ms');
  assert.ok(tool.children.indexOf(res) < tool.children.indexOf(tool.querySelector('.ms')));

  assert.ok(her.classList.contains('her') && her.classList.contains('cutoff'));
  assert.ok(her.querySelector('.avatar'));
  assert.equal(her.querySelector('.said').textContent, 'We have three doctors.');
  assert.ok(her.querySelector('.who .cut-tag'));
  assert.match(her.querySelector('.who').textContent, /^Receptionist\s*cut off$/);

  assert.ok(note.classList.contains('note'));
  assert.equal(note.textContent, 'Switched back.');

  const failed = renderInto([], { error: 'The call dropped.' });
  assert.ok(failed.children[0].classList.contains('entry-error'));
});

test('cut_off_after_render_tags_the_who_line', () => {
  const agent = { kind: 'agent', text: 'We have three doctors.' };
  const holding = { kind: 'holding', text: 'Let me check that for you.' };
  const el = renderInto([holding, agent]);
  const [hold, her] = el.children;
  assert.ok(!her.classList.contains('cutoff'));
  assert.equal(her.querySelector('.cut-tag'), null);

  renderLog(el, [holding, { ...agent, cutOff: true }]);
  assert.equal(el.children[1], her, 'updated in place');
  assert.ok(her.classList.contains('cutoff'));
  assert.ok(her.querySelector('.who .cut-tag'));
  assert.equal(her.querySelector('.said').textContent, 'We have three doctors.');

  renderLog(el, [{ ...holding, cutOff: true }, { ...agent, cutOff: true }]);
  assert.equal(el.children[0], hold);
  assert.ok(hold.classList.contains('cutoff'));
  assert.equal(hold.children.at(-1).className, 'cut-tag');
  // The agent line wasn't tagged a second time.
  assert.equal([...her.descendants()].filter((n) => n.className === 'cut-tag').length, 1);
});

test('readout_parts_split_number_and_unit', () => {
  assert.deepEqual(formatParts(490), { value: '490', unit: 'ms' });
  assert.deepEqual(formatParts(1900), { value: '1.9', unit: 's' });
  assert.deepEqual(formatParts(null), { value: '—', unit: '' });
  assert.deepEqual(formatDbParts(18.4), { value: '18', unit: 'dB' });
  assert.deepEqual(formatDbParts(null), { value: '—', unit: 'dB' });
});

test('call_button_reads_end_call_and_stays_clickable_while_connecting', () => {
  const nodes = {};
  for (const id of ['agentState', 'timer', 'callButton']) nodes[id] = new FakeNode('div');
  const label = new FakeNode('span');
  label.className = 'call-label';
  nodes.callButton.append(label);
  nodes.callButton.disabled = false;
  globalThis.document = { ...fakeDocument(), body: new FakeNode('body'), getElementById: (id) => nodes[id] };

  for (const [page, text, mode] of [
    ['idle', 'Start call', 'start'],
    ['connecting', 'End call', 'end'],
    ['in_call', 'End call', 'end'],
    ['ended', 'Start call', 'start'],
  ]) {
    renderState({ ...initialState(), page });
    assert.equal(document.body.dataset.page, page);
    assert.equal(label.textContent, text, page);
    assert.equal(nodes.callButton.dataset.mode, mode, page);
    // A stalled connect (mic prompt left open, socket never opening) must be cancellable.
    assert.equal(nodes.callButton.disabled, false, page);
  }
});

// ---------- Appointment book markup ----------

const BOOK = {
  date: '2026-12-07',
  slot_minutes: 15,
  doctors: [
    { name: 'Dr. Smith', specialization: 'Cardiologist', hours: ['09:00', '10:00'], booked: ['09:15', '09:30'] },
    { name: 'Dr. Jones', specialization: 'Dermatologist', hours: ['08:30', '09:30'], booked: [] },
    { name: 'Dr. House', specialization: 'Diagnostician', hours: null, booked: [] },
  ],
};

function renderBook(marks) {
  globalThis.document = fakeDocument();
  const el = new FakeNode('div');
  renderSchedule(el, BOOK, marks);
  return el.children[0];
}

const cellsOf = (row) => row.children.filter((c) => c.tag === 'td');

test('schedule_markup_test', () => {
  const table = renderBook({
    focus: { date: '2026-12-07', doctor: 'Dr. Smith', time: '09:00' },
    bookedNow: ['2026-12-07|Dr. Smith|09:30'],
  });
  assert.equal(table.tag, 'table');
  const [thead, tbody] = table.children;

  // Head: an initial badge, the name and the specialization per doctor.
  const heads = thead.children[0].children.slice(1);
  assert.deepEqual(heads.map((th) => th.querySelector('.init').textContent), ['S', 'J', 'H']);
  assert.deepEqual(heads.map((th) => th.querySelector('b').textContent), ['Dr. Smith', 'Dr. Jones', 'Dr. House']);
  assert.deepEqual(
    heads.map((th) => th.querySelector('.spec').textContent),
    ['Cardiologist', 'Dermatologist', 'Diagnostician'],
  );
  assert.ok(heads[2].classList.contains('away'), 'a doctor off all day has a quiet badge');
  assert.ok(heads.every((th) => th.scope === 'col'));

  // Rows 08:30 to 09:45. Every row has a header; :15 and :45 keep theirs hidden.
  const rows = tbody.children;
  const times = rows.map((tr) => tr.children[0]);
  assert.deepEqual(times.map((th) => th.textContent), ['8:30', '8:45', '9:00', '9:15', '9:30', '9:45']);
  assert.ok(times.every((th) => th.tag === 'th' && th.scope === 'row'));
  assert.deepEqual(
    times.map((th) => th.className),
    ['time t-half', 'time t-quarter', 'time t-hour', 'time t-quarter', 'time t-half', 'time t-quarter'],
  );
  assert.equal(times[1].children[0].className, 'vh');

  // 08:30: Dr. Smith starts at 9:00 (one spanning cell for the run), Jones is
  // free, House is off all day (one cell down the whole column).
  const first = cellsOf(rows[0]);
  assert.equal(first.length, 3);
  assert.equal(first[0].className, 'slot off');
  assert.equal(first[0].rowSpan, 2);
  assert.equal(first[0].querySelector('.off-label').textContent, 'Starts at 9:00');
  assert.equal(first[1].className, 'slot free');
  assert.equal(first[2].rowSpan, 6);
  assert.equal(first[2].querySelector('.off-label').textContent, 'Not working today');
  assert.equal(cellsOf(rows[1]).length, 1, 'spanned cells are not repeated');

  // 09:00 being checked, 09:15 taken, 09:30 booked now; Jones stops at 9:30.
  const [checking] = cellsOf(rows[2]);
  assert.equal(checking.className, 'slot checking');
  const [taken] = cellsOf(rows[3]);
  assert.equal(taken.className, 'slot taken');
  assert.equal(taken.children[0].textContent, 'Taken');
  const [booked, jonesOff] = cellsOf(rows[4]);
  assert.equal(booked.className, 'slot new');
  assert.equal(booked.children[0].tag, 'svg');
  assert.equal(booked.children[1].textContent, 'Booked now');
  assert.equal(jonesOff.rowSpan, 2);
  assert.equal(jonesOff.querySelector('.off-label').textContent, 'Not working after 9:30');
});

test('schedule_header_takes_the_focus_outside_working_hours', () => {
  const table = renderBook({ focus: { date: '2026-12-07', doctor: 'Dr. House', time: '09:00' }, bookedNow: [] });
  const heads = table.children[0].children[0].children.slice(1);
  assert.deepEqual(heads.map((th) => th.classList.contains('focus')), [false, false, true]);
});
