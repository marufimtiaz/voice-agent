// Pure UI state for the call page: one reducer, no DOM.

export const HOLDING_LINE = 'Let me check that for you.';

export const ERROR_COPY = {
  mic_denied:
    'Microphone access is blocked. Allow it in the address bar, then start the call again.',
  no_mic: 'No microphone found. Connect one and start the call again.',
  line_busy: 'Someone else is on a call right now. Try again in a minute.',
  connection_lost: 'The call dropped. Start it again to reconnect.',
  unreachable: "Can't reach the receptionist server. Check it's running, then try again.",
  insecure:
    'The microphone only works over HTTPS or on localhost. Open the page that way, then start the call again.',
  mic_busy: 'Your microphone is in use by another app. Close it, then start the call again.',
};

const EMPTY_READOUTS = { stt: null, llm: null, stop: null, erle: null };

export function initialState() {
  return {
    page: 'idle',
    error: null,
    turnActive: false,
    playing: false,
    log: [],
    readouts: { ...EMPTY_READOUTS },
    focus: null,
    scheduleDate: null,
    bookedNow: [],
    refetch: 0,
    draft: null,
    closedUtterance: -1,
  };
}

export function agentState(state) {
  if (state.playing) return 'speaking';
  if (state.turnActive) return 'thinking';
  return 'listening';
}

// WebSocket close code 1013 ("try again later") is the server's "line busy".
export function lineBusyReason(closeCode) {
  return closeCode === 1013 ? 'line_busy' : 'connection_lost';
}

export function bookedKey(date, doctor, time) {
  return `${date}|${doctor}|${time}`;
}

function markLastAgentCutOff(log) {
  for (let i = log.length - 1; i >= 0; i--) {
    if (log[i].kind === 'agent' || log[i].kind === 'holding') {
      return log.map((e, j) => (j === i ? { ...e, cutOff: true } : e));
    }
  }
  return log;
}

function reduceTool(state, ev) {
  const focus = ev.focus ?? null;
  const next = {
    ...state,
    log: [...state.log, { kind: 'tool', text: ev.summary ?? '', tool: ev }],
    focus,
  };
  if (focus?.date) next.scheduleDate = focus.date;
  if (ev.changed) next.refetch = state.refetch + 1;
  if ((ev.status === 'confirmed' || ev.status === 'rescheduled') && focus?.time) {
    const key = bookedKey(focus.date, focus.doctor, focus.time);
    if (!state.bookedNow.includes(key)) next.bookedNow = [...state.bookedNow, key];
  } else if (ev.status === 'cancelled' && focus?.time) {
    // A slot booked this call and cancelled again isn't "booked now" any more.
    // (A reschedule's old slot goes when the refetch no longer has it booked.)
    const key = bookedKey(focus.date, focus.doctor, focus.time);
    if (state.bookedNow.includes(key)) next.bookedNow = state.bookedNow.filter((k) => k !== key);
  }
  return next;
}

// Closes utterance n: its draft goes, unless a newer utterance's draft is showing.
function closeUtterance(state, n) {
  const closedUtterance = Math.max(state.closedUtterance, n);
  const draft = state.draft && state.draft.utterance <= n ? null : state.draft;
  return { ...state, draft, closedUtterance };
}

function reducePartial(state, ev) {
  if (ev.done) return closeUtterance(state, ev.utterance);
  if (ev.utterance <= state.closedUtterance) return state;
  if (state.draft && ev.utterance < state.draft.utterance) return state;
  return {
    ...state,
    draft: { utterance: ev.utterance, settled: ev.settled ?? '', tail: ev.tail ?? '' },
  };
}

function reduceCall(state, ev) {
  switch (ev.phase) {
    case 'connecting':
      return {
        ...state,
        page: 'connecting',
        error: null,
        log: [],
        bookedNow: [],
        readouts: { ...EMPTY_READOUTS },
        focus: null,
        turnActive: false,
        playing: false,
        draft: null,
        closedUtterance: -1,
      };
    case 'in_call':
      return { ...state, page: 'in_call', error: null };
    case 'ended':
      return { ...state, page: 'ended', turnActive: false, playing: false, focus: null, draft: null };
    case 'error':
      return {
        ...state,
        page: 'error',
        error: ERROR_COPY[ev.reason] ?? ERROR_COPY.connection_lost,
        turnActive: false,
        playing: false,
        draft: null,
        // The socket is gone, so no turn: done will come to clear the outline.
        focus: null,
      };
    default:
      return state;
  }
}

export function reduce(state, ev) {
  switch (ev.event) {
    case 'stt': {
      const log = [...state.log, { kind: 'caller', text: ev.text }];
      // Without an utterance number, close whatever draft is showing.
      if (ev.utterance == null) return { ...state, log, draft: null };
      return { ...closeUtterance(state, ev.utterance), log };
    }
    case 'partial':
      return reducePartial(state, ev);
    case 'note':
      // Something the page itself reports mid-call, e.g. a canceller switch that failed.
      return { ...state, log: [...state.log, { kind: 'note', text: ev.text }] };
    case 'llm':
      return {
        ...state,
        log: [
          ...state.log,
          { kind: ev.text === HOLDING_LINE ? 'holding' : 'agent', text: ev.text },
        ],
      };
    case 'timing':
      if (ev.stage !== 'stt' && ev.stage !== 'llm') return state;
      return { ...state, readouts: { ...state.readouts, [ev.stage]: ev.ms } };
    case 'turn':
      if (ev.phase === 'thinking') return { ...state, turnActive: true };
      if (ev.phase === 'done') return { ...state, turnActive: false, focus: null };
      return state;
    case 'tool':
      return reduceTool(state, ev);
    case 'erle':
      // The worklet's measured echo removal; null while it isn't measuring.
      return { ...state, readouts: { ...state.readouts, erle: ev.db ?? null } };
    case 'interrupt':
      return {
        ...state,
        log: markLastAgentCutOff(state.log),
        readouts: { ...state.readouts, stop: ev.ms },
      };
    case 'call':
      return reduceCall(state, ev);
    case 'playback':
      return { ...state, playing: !!ev.playing };
    case 'show_date':
      return { ...state, scheduleDate: ev.date };
    default:
      // 'clear' only flushes the audio queue; it changes nothing on the page.
      return state;
  }
}
