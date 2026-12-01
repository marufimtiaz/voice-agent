import test from 'node:test';
import assert from 'node:assert/strict';

import {
  composerView,
  renderComposer,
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
