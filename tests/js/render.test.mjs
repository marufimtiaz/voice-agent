import test from 'node:test';
import assert from 'node:assert/strict';

import {
  composerView,
  entryParts,
  formatDbParts,
  formatParts,
  renderComposer,
  renderLog,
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
  // need 3:1 against the screen they sit on, and taken against booked-now.
  const screen = colourOf(':root', '--screen');
  const free = colourOf('.slot', 'box-shadow');
  const taken = colourOf('.slot.taken', 'background');
  const hatch = colourOf('.slot.off', 'background');
  const booked = colourOf('.slot.new', 'background');
  for (const [name, colour] of [['free outline', free], ['taken fill', taken], ['off hatch', hatch]]) {
    assert.ok(contrast(colour, screen) >= 3, `${name} ${colour} is ${contrast(colour, screen).toFixed(2)}:1`);
  }
  assert.ok(contrast(taken, booked) >= 3, `taken vs booked now is ${contrast(taken, booked).toFixed(2)}:1`);

  // The legend draws each state the way the grid does.
  assert.equal(colourOf('.key-free', 'box-shadow'), free);
  assert.equal(colourOf('.key-taken', 'background'), taken);
  assert.equal(colourOf('.key-off', 'background'), hatch);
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
  const hearing = at('in_call', { utterance: 1, settled: 'Hi', tail: ' there' });
  assert.equal(hearing.mode, 'hearing');
  assert.equal(hearing.settled, 'Hi');
  assert.equal(hearing.tail, ' there');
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

test('render_composer_uses_text_not_html', () => {
  const fakeNode = (tag) => ({ tag, className: '', textContent: '', children: [] });
  const doc = { createElement: fakeNode };
  const draft = { children: [], replaceChildren(...kids) { this.children = kids; } };
  const hint = { textContent: '' };
  const el = {
    ownerDocument: doc,
    dataset: {},
    querySelector: (sel) => (sel === '.draft' ? draft : hint),
  };
  renderComposer(el, {
    ...initialState(),
    page: 'in_call',
    draft: { utterance: 1, settled: '<b>x</b>', tail: ' y' },
  });
  assert.equal(el.dataset.state, 'hearing');
  assert.deepEqual(draft.children.map((n) => n.className), ['settled', 'tail', 'caret']);
  assert.equal(draft.children[0].textContent, '<b>x</b>');
  assert.equal(draft.children[1].textContent, ' y');
  assert.equal(hint.textContent, 'Sent when you pause');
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
