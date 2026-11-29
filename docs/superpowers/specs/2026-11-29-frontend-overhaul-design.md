# Frontend overhaul: the ward-monitor call screen

Date: 2026-11-29
Status: draft for approval

## Intent

The voice receptionist is a **portfolio piece**. The page at `/` is what a visitor
(a recruiter, an engineer, a friend) opens to try it. The current page
(`src/voice_agent/static/index.html`) is a generic "AI Assistant" card. It hides
the transcript behind a 💬 corner decoration that isn't a button, never says what the agent is doing,
and only visualises the caller's own microphone. It does nothing to show off what
the system does: real-time speech, tool calls against a real appointment database,
fast interruption.

The new page should make a visitor *see* the system working while they talk to it.
Visitors will often open the link on a phone and use speakers, not headphones, so a
live call must work there too, including talking over the agent.

The work has two milestones:

- **M1:** the page, the server events and a sound audio path.
- **M2:** a hand-built echo canceller in the browser, shown off on the page with a
  readout and an on/off switch.

## What it looks like (approved mockup)

The design merges two mockup directions the user chose: "C. Ward monitor" (the call
as patient-monitor traces) and "B. Appointment book" (the doctors' schedule filling in
live). The approved mockup is
`docs/superpowers/specs/2026-11-29-frontend-overhaul-mockup.html`.

```
┌──────────────────────────────────────────────────────────────────────┐
│ St. Brigid's front desk   call 01:42   ● Receptionist speaking  [End call]
├──────────────────────────────────────────────────┬───────────────────┤
│ You           ─────╱╲╱╲──────────╱╲╱╲╱───────     │ 212 ms            │
│                                                   │ to transcribe     │
│ Receptionist  ──────╱╲╱╲╱╲──┊──────╱╲╱╲╱╲╱╲──     │ 1.4 s  to think   │
│                         cut off                   │ 0.29 s to stop    │
├──────────────────────────────┬────────────────────┴───────────────────┤
│ You: Book me with Dr. Smith  │ Monday 30 November        15-min slots │
│ on Monday at ten…            │        Smith   Jones   House           │
│ book_appointment Dr. Smith · │ 09:45  ▓▓▓▓▓   ▓▓▓▓▓   ░░░░░           │
│   Mon 10:00 → confirmed 41ms │ 10:00  booked  ·····   ░░░░░           │
│ Receptionist: You're booked… │ 10:15  [amber] ·····   ░░░░░           │
└──────────────────────────────┴────────────────────────────────────────┘
```

- **Top bar:** hospital name, call timer, the agent's state (listening, thinking,
  speaking), End call.
- **Monitor:** two scrolling traces. Green is the caller's voice and cyan is the
  receptionist's. A red dashed marker labelled "cut off" appears on the receptionist's
  trace where the caller interrupted.
- **Readouts:** vitals-style numbers:
  - time to transcribe (STT)
  - time to answer: from the caller's words reaching the LLM to the first real reply,
    including lookups
  - time to stop when cut off
  - in M2, "echo removed" in dB
- **Conversation:** the caller's words, then one amber mono line per tool call (name,
  key arguments, outcome, time), then the receptionist's reply in large type.
- **Schedule:** one day, one column per doctor, 15-minute rows. Slots are free,
  taken, not working (hatched), being checked (amber outline), or booked just now
  (green). The grid follows the conversation, jumping to the day and doctor the
  agent is looking at.

Visual tokens (from the mockup):

| Token | Value | Use |
|---|---|---|
| screen | `#0F1A1F` | page background |
| ink | `#D7E3E8` | primary text |
| dim | `#7C9099` | labels, secondary text |
| rule | `#23343B` / `#24363D` | dividers, slot outlines, taken slots |
| caller trace | `#5EE0A0` | caller waveform, "booked now", STT readout |
| agent trace | `#56C8F0` | agent waveform, speaking state |
| tool / checking | `#E8C35A` | tool lines, slot being checked, LLM readout |
| cut off | `#F07A6A` | interrupt marker, stop readout, End call |

Fonts: **Chivo Mono** for the monitor, labels, readouts and tool lines.
**Atkinson Hyperlegible** for the captions. Both are loaded from Google Fonts, with
system mono and sans as fallbacks.

## Goals

1. A visitor understands within seconds what the system is doing: listening,
   thinking, which lookup it ran, speaking, being interrupted.
2. Everything on screen is real. The waveforms are the actual audio, the readouts are
   measured, and the schedule comes from the database and changes when the agent
   books.
3. The audio code is sound:
   - Use the current capture API (AudioWorklet) instead of the deprecated
     `ScriptProcessor`.
   - Don't force a 16 kHz AudioContext. Firefox refuses to connect a microphone to a
     context that isn't at the device's native rate.
   - Release the microphone when the call ends.
4. The page works on a phone, with the keyboard, and with reduced motion. **Live calls
   work on desktop Chromium and Firefox, Android Chrome and iOS Safari.**
5. Talking over the agent works on speakers, not just headphones. The agent must
   never cut itself off by hearing its own voice.
6. Errors are shown in the page, never through `alert()`. Each one says what went
   wrong and what to do:
   - microphone permission denied
   - no microphone found
   - line busy (another caller is on the line)
   - connection lost
   - server unreachable

## Non-goals

- More than one caller at a time. The server is single-caller by design ("Line Busy").
- Authentication, accounts, call history.
- Speeding up TTS. Sentence-by-sentence streaming stays off, as the user decided earlier.
- Changing the agent's behaviour, prompts or tools.
- A light theme. The monitor look is dark by nature.
- Internationalisation.

## Anti-goals (failure even if it "works")

- **Showing any patient's details other than the caller's own.** The schedule shows
  only free and taken slots, never names. A slot booked during this call shows
  "booked now", without the name.
- **Fake signals:** decorative waveforms that aren't the real audio, or readouts that
  aren't measured.
- Looking like a generic AI chat app: chat bubbles, gradient orbs, a floating 💬.
- Motion that doesn't reflect something real happening.

## Approaches considered

1. **Plain HTML/CSS/JS served by FastAPI, no build step (chosen).** This is the
   project's existing setup: one static directory mounted at `/static`, with
   `index.html` at `/`. There's one screen, a few modules, and no Node toolchain in a
   Python project. The AudioWorklet must be its own file in any case.
2. **React/Svelte with Vite.** Better component structure, but it adds Node, a build
   step and a `dist/` that has to be committed or built at deploy. That's too much for
   one screen.
3. **Server-rendered with HTMX or similar.** Doesn't suit this page. Almost everything
   is real-time canvas and audio driven by WebSocket events.

The user handed over the "how"; approach 1 was my call.

For echo on speakers, three options were weighed:

- **Rely on the browser's echo cancellation.** Not enough: Chromium has historically
  not cancelled Web Audio output.
- **Layers, stopping when it works:** route playback so the browser's cancellation
  sees it, then an echo gate, then a full canceller only if needed.
- **A full hand-built canceller.**

The user chose the full canceller, because it's a showpiece in its own right. It's
built as milestone M2, on top of M1's routing and gate. Those parts are needed by
any canceller, and building them first keeps the page from waiting on tuning.

## Server changes

### 1. A UI event channel

The page needs more than the current `stt` and `llm` text events. Add one queue,
`queues.ui_events`, carrying JSON-serialisable dicts. ConnectionManager forwards it
to the browser as-is, replacing the separate `_stt_loop` and `_llm_loop`.

Existing events keep their shape: `{"event": "stt", "text"}` and
`{"event": "llm", "text"}`. New events:

| Event | Payload | Emitted when |
|---|---|---|
| `turn` | `{"phase": "thinking"}` / `{"phase": "done"}` | LLM picks up a caller utterance / finishes or abandons the turn |
| `tool` | `{"name", "args", "status", "summary", "ms", "focus", "changed"}` | after each tool call (see below) |
| `timing` | `{"stage": "stt"\|"llm", "ms"}` | STT finished a segment; LLM produced the turn's first spoken text (holding line excluded) |
| `interrupt` | `{"ms"}` | barge-in fired. `ms` = from the first speech window heard *while the agent was audible* to the interrupt. Needs a new onset timestamp in `vad.py`. |
| `clear` | (exists) | browser drops agent audio |

`clear` and `interrupt` go out together from the existing `queues.on_interrupt`
callback, in that order, on the same send path. They don't go through
`ui_events`, so they can't arrive out of order.

The `tool` event:

- `args`: the tool arguments as the model sent them. The caller sees their own name
  and phone here. That's acceptable, since the only viewer is the caller.
- `status`: the tool result's `status` field (`available`, `confirmed`, `failed`,
  `error`, …).
- `summary`: a short human line built server-side, e.g. `"→ confirmed"`,
  `"→ 4 booked"`, `"→ Mon 09:00–17:00"`. The browser never parses tool JSON.
- `focus`: `{"date": "YYYY-MM-DD", "doctor": "<canonical name>", "time": "HH:MM" | null}`
  or `null`. This is where the schedule jumps to. The doctor must be the canonical
  name, never the misheard spelling the model sent.
- `changed`: true when a booking, cancellation or reschedule succeeded, so the browser
  refetches that day.

**Tool events:**
- The code that runs tools is duplicated in `cloud/llm.py` and `local/llm.py`. Both
  must call one new helper in `llm_base.py`. The helper:
  - wraps `AppointmentToolkit.execute_tool` and times it
  - parses the arguments, which can be a JSON string or a dict
  - builds the event
- `status` is taken from the result. If there's no `status` but there is an `error`,
  it's `"error"`. The browser treats `status` as an open set.
- **Canonical doctor:** `cancel_appointment`, `reschedule_appointment` and failed
  `book_appointment` results don't include the doctor's name today. Add a `doctor`
  field to them, the same canonical name that `check_availability` and a confirmed
  booking already return. This is additive and also stops the model repeating a
  misheard spelling. Where no doctor was found, `focus` is `null`.
- For reschedule, `focus` is the **new** slot.

**Interrupted turns:**
- **Tool events are always sent, even for a stale turn.** A booking can commit after
  the caller cuts in, and the schedule must show it.
- `turn: done` is always sent, from a `finally` around the reasoning loop, so the page
  never gets stuck on "thinking".
- Only spoken text from a stale turn is dropped, as now (`llm` events and TTS).

**`timing: llm`** is measured:
- **Start:** the LLM takes the utterance off `llm_input`.
- **End:** the first `_send_response` in that turn that isn't the holding line "Let
  me check that for you.". That includes fallbacks and the "Sorry…" line.
- The readout is labelled "to answer".

**Agent state** is derived in the browser. The server's pacing estimate stays the
authority for barge-in; small differences between the two are acceptable.
- **speaking:** agent audio is scheduled or playing.
- **thinking:** a `turn: thinking` arrived and no `turn: done` yet.
- **listening:** otherwise.

The browser knows its own playback, so the server doesn't need a "speaking" event.

### 2. Schedule endpoint

`GET /api/schedule?date=YYYY-MM-DD` (default today) returns:

```json
{
  "date": "2026-11-30",
  "slot_minutes": 15,
  "doctors": [
    {"name": "Dr. Smith", "specialization": "Cardiologist",
     "hours": ["09:00", "17:00"],
     "booked": ["09:00", "09:15", "10:00"]}
  ]
}
```

- `hours` is null when the doctor isn't working that day. It uses the same
  `_working_hours` rule as the tools, including schedule exceptions.
- `booked` lists the quarter-hour slots covered by scheduled appointments. A legacy
  off-grid booking such as 11:10 marks 11:00 and 11:15.
- No patient fields, ever.

### 3. Other server details

- The 24 → 16 kHz send path is unchanged. The browser plays 16 kHz buffers in a
  native-rate context, which resamples them.
- Optional cleanup: make the `static/` and `index.html` paths in `main.py`
  package-relative. This isn't a blocker. The model paths are relative to the current
  directory too, so the app still has to be started from the repo root.

## Browser changes

Files in `src/voice_agent/static/`:

- `index.html`: markup only.
- `app.css`
- `app.js`: ES module with the call lifecycle, WebSocket, UI state and rendering.
- `capture-worklet.js`: AudioWorkletProcessor. It downsamples microphone audio from
  the context's native rate to 16 kHz mono Int16 and posts 512-sample frames.
- `dsp.js`: pure functions (downsampling, envelope, slot maths), so they can be
  tested with `node --test` without a browser.

**Audio (M1):**
- One AudioContext at the device's native rate. It's created and resumed inside the
  Start call click handler, before `getUserMedia` is awaited (iOS needs the user's
  gesture).
- Microphone → worklet → WebSocket. The capture settings keep
  `echoCancellation`, `noiseSuppression` and `autoGainControl` on.
  - Echo cancellation matters even more now. Barge-in depends on the agent's own
    voice not reaching the microphone.
- **Playback path.** Agent audio arrives as 16 kHz Int16 slices. Each one plays as a
  `createBuffer(1, n, 16000)` source into a playback bus:
  `GainNode → AnalyserNode → MediaStreamAudioDestinationNode → <audio> element`.
  - Playing through a media element lets the browser's or OS's echo cancellation
    see the agent's voice. iOS and many Macs cancel all device output this way.
  - The bus also feeds the capture worklet as the **echo reference**: a second
    worklet input, on the same clock as the microphone.
  - The analyser drives the cyan trace.
- **Echo gate (M1).** While the agent is audible, the worklet compares the mic's
  energy with the reference's energy over recent frames, allowing for delay.
  - Mic frames that contain nothing beyond the expected echo are sent attenuated
    (about −30 dB). The server's VAD never mistakes the agent's own voice for the
    caller.
  - Frames where the caller clearly speaks over the echo pass through unchanged,
    so barge-in still works.
  - The server needs no changes for this.
- Every scheduled source is tracked. On `clear`, all of them are stopped (the current
  page already does this) and the trace gets the "cut off" marker.
- **iOS Safari:**
  - Handle the `interrupted`/`suspended` context states by resuming on the next tap,
    with an in-page "Tap to resume audio" prompt.
  - Read the actual mic rate from the context, not an assumed rate.
  - The `<audio>` element is created and `play()`ed inside the Start call gesture.
- Ending a call:
  - stops every `MediaStreamTrack`
  - disconnects the worklet
  - closes the AudioContext
  - closes the socket
  - resets the UI

  An unexpected socket close does the same and shows "Connection lost".

**Traces:** each lane is a canvas showing a scrolling amplitude envelope. Each frame
adds the RMS of that lane's analyser, and the trace scrolls right to left over about
8 seconds. When idle the trace is a flat line, like a monitor with no signal. With
`prefers-reduced-motion`, the trace doesn't scroll. It shows a single level bar per
lane instead.
- With reduced motion, an interrupt shows a static "cut off" label on the
  receptionist's lane for 3 s, plus the caption tag.
- The schedule jumps without animation.

**Conversation panel:**
- A scrolling log of the whole call.
- Newest entries at the bottom. It auto-scrolls unless the visitor has scrolled up.
- Each caller turn shows:
  - the caller's words
  - the holding line "Let me check that for you." in small dim type
  - the tool lines
  - the reply in large type
- A reply the caller interrupted gets a red "cut off" tag. The `interrupt` event
  attaches it to the latest receptionist line. Captions show the full sentence,
  because the server sends text before it's spoken.
- On desktop the page fills one screen (`100dvh`) and each panel scrolls on its own.

**Schedule:**
- On load, fetch today. If no doctor works today, fetch the next day someone does.
- Previous/next-day controls sit next to the date.
- On a `tool` event with `focus`:
  1. Switch to that date, fetching if needed.
  2. Outline the focused slot in amber, or highlight the doctor's column if there's
     no time.
- **"Booked now"** comes straight from the tool event, not from comparing fetches.
  - A `confirmed` booking or `rescheduled` result marks its `focus` slot green for
    the rest of the call.
  - `changed` also refetches the day. A cancelled or freed slot simply shows as free.
- **How long the amber outline lasts:** until the next tool event or `turn: done`.
  Only the latest focus is outlined.
- **Closed days:**
  - A day where no one works shows "No doctors work on <weekday>" in the grid area.
  - A focus with a date but no doctor (e.g. `list_available_doctors`) just switches
    the date.
  - A focus time outside the rows outlines the doctor's column header instead.
- Rows show the union of all doctors' working hours that day, in 15-minute steps.
  The grid scrolls inside its panel if the day is long.

**States before and after a call:**
- Start call and End call share one spot in the top bar.
- Before a call, the monitor lines are flat. The empty conversation panel shows three
  example things to say, which are not buttons:
  - "Which doctors work on Monday?"
  - "Book me with Dr. Smith tomorrow at ten."
  - "Cancel my appointment."
- The schedule is already visible.
- After a call:
  - the conversation stays on screen until the next call starts
  - the readouts keep their last values
  - the state reads "Call ended"
- Page states: idle → connecting → in call → ended or error. Error shows the message
  in the conversation panel, and Start call stays available.

**Accessibility:**
- The captions area is an `aria-live="polite"` log.
- The state indicator is text, not just a colour.
- All controls are real buttons with visible focus.
- Contrast is at least WCAG AA on `#0F1A1F`.

**Phone layout (≤ 640 px):**
- The top bar wraps.
- The monitor lanes stack above the readouts, which sit in one row.
- The conversation comes next, capped at about 40% of the screen height and scrolling,
  so the schedule stays one short scroll away. No automatic page scrolling.
- The schedule comes last. The schedule's time column stays
  fixed while the doctor columns fit the width; with up to three doctors, no
  horizontal scroll.

## M2: our own echo canceller

The browser's echo cancellation is a black box that varies by device. M2 replaces it
with one built here. The page shows it off: an "echo removed" readout in dB, and a
switch between "Our echo canceller" and "Browser's echo canceller" so a visitor can
hear the difference.

- **Where:** in the capture worklet, at 16 kHz after downsampling. The mic and the
  echo reference (the playback bus) arrive there on the same audio clock. The
  server can't do this, because network jitter hides when audio actually played.
- **Algorithm:** a frequency-domain adaptive filter in plain JavaScript, of the
  multidelay block kind Speex uses.
  - A tail of about 250 ms.
  - A coarse delay estimator, using cross-correlation of envelopes, aligns the
    reference first, so Bluetooth latency beyond the tail is handled.
  - Double-talk detection freezes adaptation while the caller speaks over the agent.
  - A mild residual-echo suppressor follows the filter, replacing M1's gate, which
    stays as the fallback.
  - If plain JS is too slow on phones, the builder may vendor a prebuilt WebAssembly
    build (e.g. speexdsp). No build step is added either way.
- **Switching:**
  - With our canceller on, the mic is requested with `echoCancellation: false`. Two
    cancellers fight each other.
  - With it off, the mic is requested with `echoCancellation: true` and our filter
    is bypassed.
  - The switch re-applies the constraints, with `applyConstraints`, or a fresh
    `getUserMedia` if that isn't supported.
  - On iOS, the system's voice processing may stay active either way. Our filter
    then just converges to removing little, and the readout shows that honestly.
- **Readout:** ERLE (echo return loss enhancement) in dB, smoothed. It's measured
  only while the agent is audible and the caller is silent, and shown as "—"
  otherwise.
- **Done when:** on the user's laptop speakers, the agent never cuts itself off,
  barge-in still works, and Whisper transcribes a caller speaking over the agent
  about as well as with headphones.

## Testing

- **Server (pytest):**
  - `/api/schedule`: hours, exceptions, legacy off-grid bookings, never any patient
    fields.
  - The tool event helper: summary, focus with the canonical doctor, `changed`, and
    no events from a stale turn.
  - `ui_events` forwarding over the fake WebSocket already used in
    `tests/test_interruption.py`.
- **Browser logic (`node --test`):** `dsp.js` downsampling (length and a
  sine-frequency check) and the slot maths. For M1 the echo gate, and for M2 the
  echo canceller, are tested on synthetic signals:
  - a reference convolved with a made-up room response, plus delay and noise
  - with M2, ERLE above 20 dB after convergence
  - with a near-end "caller" signal mixed in, it survives: high correlation with the
    original, and the gate passes it
- **End to end:**
  - The synthesized-caller script from the barge-in check currently lives only in the
    session scratchpad. Commit it as `scripts/synthetic_call.py`, a WebSocket client
    that streams Kokoro-voiced caller audio and logs events.
  - Extend it to assert the new events arrive in order.
  - Look at the page with the T3 preview tools at desktop and phone widths, before a
    call and with a scripted event sequence.
- **Manual (the user):** real calls in Thorium and Firefox on the laptop's speakers,
  and on an iPhone in Safari. Covers barge-in, the agent not cutting itself off, and
  in M2 the switch and the dB readout. None of this can be automated here.

## Left to the builder

- Exact canvas drawing (line width, glow, scroll speed within roughly 6–10 s).
- How the per-tool `summary` and `focus` are derived from each tool's args and result.
- Downsampling filter quality. A simple averaging or linear-interpolation decimator is
  fine for speech into Whisper.
- Reconnect behaviour: none. The caller presses Start call again.
- Whether the readouts show the latest value or the call's average. Latest is the
  default.

## Decided with the user

- Direction: ward monitor (C) with the appointment book's schedule (B).
- Portfolio audience.
- Live calls must work on iOS Safari too.
- Barge-in must work on speakers.
- Our own echo canceller, as milestone M2, shown with a readout and a switch.

## Calls I made (for the user to check)

- No framework or build step.
- Agent state derived in the browser, not sent by the server.
- Tool arguments, including the caller's own name and phone, are shown in the tool
  line.
- "St. Brigid's" stays as the placeholder hospital name from the mockup.
- Before a call, the schedule shows today, or the next day a doctor works.
- Tool events and `turn: done` are sent even after an interrupt. Only stale spoken
  text is dropped.
- A canonical `doctor` field is added to the cancel, reschedule and failed-booking
  results.
- "Time to answer" includes lookups. "Time to stop" is measured from the first
  speech over the audible agent to the server's interrupt.
- The conversation is a scrolling log of the whole call, not just the last exchange.
- M1 plays audio through an `<audio>` element and adds an echo gate before the full
  canceller exists.
