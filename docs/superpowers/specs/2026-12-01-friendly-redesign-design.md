# Friendly redesign and live typing box

Date: 2026-12-01
Status: draft for approval

## Intent

The call page is the portfolio's front door. The 2026-11-29 overhaul got the
**content** right: live voice traces, measured timings, a conversation that shows the
agent's lookups, and a schedule that fills in as the agent books. The owner likes that
concept but not the style. The dark "ward monitor" look, monospace everywhere, hairline
rules and a hatched grid read as cold, cramped and techy.

This change gives the page a warm, modern health-app style ("Spruce & marigold"), so a
visitor's first impression is of a real product. The engineering stays visible. It
also adds one feature: a **live typing box** under the conversation. The caller's words
appear there as they speak, then drop into the conversation as a bubble when they
pause. It makes the speed of the speech pipeline visible, and it reassures the caller
that they're being heard.

## Goals

- Restyle the whole page to the approved mockup, keeping every piece of content and
  behaviour from the 2026-11-29 design.
- Add the live typing box, backed by real partial transcription on the server.
- Keep how fast and how accurately the agent answers exactly as it is today. The live
  text is a preview for the caller only.

## Non-goals

- No new information on the page beyond the typing box. No text chat: the box can't be
  typed into.
- No change to how the agent understands the caller. It still acts only on the final,
  whole-utterance transcript.
- No change to the call, audio, echo-canceller or schedule logic (`call.js`, `dsp.js`,
  the capture worklet, the LLM services, the tools).
- No dark theme. The approved direction is light only (see Builder calls).

## Anti-goals (failure even if it "works")

- The typing box makes the agent answer later in normal operation. The final
  transcript should start no later than it does without the feature; at most one
  final per call can be delayed by a single slow pass (see Speed), after which
  previews are off.
- The live text visibly rewrites itself ("flicker"). Settled words must never change or
  disappear while the caller is still speaking.
- A previous caller's words, or a phantom utterance, show up in the box. The
  call-isolation rules from the last review apply to partials too.
- The page looks like a template: identical rounded cards, grey shadows, a purple or
  SaaS-blue gradient.

## Approved look

The approved mockup is
`docs/superpowers/specs/2026-12-01-friendly-redesign-mockup.html`. It shows the
recorded test call at the moment the caller starts a new sentence after booking. It is
binding for layout, palette, type and component styling. Its copy and data are a
snapshot of a call, not fixed text.

The view **before a call** is
`docs/superpowers/specs/2026-12-01-friendly-redesign-mockup-before-call.html`:
- state "Ready" and a marigold Start call button
- flat empty traces and dashed readouts
- a short spoken-style welcome from the receptionist, with example phrases as mint
  chips
- the typing box in its idle state
- the same appointment book

```
┌──────────────┬──────────────────────────────────┬──────────────────┐
│ ✚ St. Brigid's│ Conversation      as it happens  │ ‹ Monday 7 Dec › │
│  (●) Listening│            [You: bubble, mint]   │  S     J     H   │
│  00:32        │ (◐) Receptionist: large text     │ 9:00 ▇taken      │
│ [ End call  ] │ ⋯ Let me check that for you.     │10:30 ▣booked now │
│ You   ~~~~~~  │ [🔍 check_availability … ✓avail] │ …                │
│ Recep ~~|~~~  │ …                                │                  │
│ 490ms  1.9s   │ ┌──────────────────────────────┐ │ legend           │
│ 235ms  18dB   │ │🎙 Great. Could you also… the d│ │                  │
│ [ours|browser]│ └──────────────────────────────┘ │                  │
└──────────────┴──────────────────────────────────┴──────────────────┘
```

- **Call panel** (dark spruce, left, 372 px):
  - brand
  - a round marigold "orb" showing the agent's state (Ready, Listening, Thinking,
    Speaking), as text as well as visually
  - the call timer
  - the big raspberry End call / Start call button
  - both voice traces (caller mint, receptionist marigold, a raspberry "cut off" mark)
  - the four readouts
  - the echo-canceller switch as a two-option segmented control
- **Conversation** (open on the page background, centre):
  - the caller's lines as mint bubbles on the right
  - the receptionist's lines in large text next to a marigold avatar
  - the holding line in quieter italics
  - tool lines as small white chips with an icon, the key arguments and a result badge
  - a raspberry "cut off" tag on interrupted replies
- **Typing box** (bottom of the conversation, always visible during a call): a mic badge
  that pulses while the caller is heard. Settled words are in ink, the still-changing
  tail is faded, with a caret. Hint: "Sent when you pause".
- **Appointment book** (white sheet, right, 408 px): day header with prev/next, one
  column per doctor with an initial badge, 15-minute rows. Slot states:
  - free: outlined
  - taken: solid spruce-grey with a label
  - not working: a flat pale tint with a label, no hatching
  - being checked: dashed amber
  - booked now: marigold with a tick and a label

  States are told apart without colour, at ≥ 3:1.
- **Tokens:**
  - mist `#EEF3EE` (page)
  - paper `#FFFFFF`
  - spruce `#123F35` (+ `#1A4E42`, `#245B4E`)
  - ink `#1B2A25`
  - muted `#56665F`
  - marigold `#F4B23C`
  - mint `#CDEBD9` / trace `#9EE0BC`
  - raspberry `#C42D5A`
  - free-slot line `#7C9488`
  - taken `#4E6B5F`

  The full list is in the mockup's header comment.
- **Type:** Fredoka 500/600 (display: name, state, numbers, headings) and Figtree
  400–700 (everything else), from Google Fonts. No monospace.
- **Layout:** at 1440×900 the body never scrolls; the log and the book scroll inside
  their columns. Below 1100 px the columns stack: call panel, conversation (with the
  box), book. The page works on a 390 px iPhone.

## Live typing box: behaviour

What the caller sees:

1. **Before a call:** the box shows "Start a call to talk to the receptionist." (muted,
   no mic pulse).
2. **In a call, nobody speaking:** "Start talking. Your words appear here."
3. **While the caller speaks:** within about a second the words appear and grow. Settled
   words stay solid and never change. The last word or two may be faded and may change.
4. **When they pause** (the existing 0.6 s end of turn): the final transcript appears as
   a bubble in the conversation and the box empties. The bubble is the whole-utterance
   transcript the agent acts on, which may differ slightly from the preview. That is
   expected.
5. **Sound that isn't a turn** (too short, or a backchannel "mm" over the agent): the
   box clears without adding a bubble.
6. **Barge-in:** speech over the agent only shows in the box once it has counted as an
   interruption (the existing 0.25 s barge-in rule). A cough over the agent never
   shows.
7. **The call ends or drops:** the box clears.

Screen readers: the box is not a live region, so each update is not announced. The
final bubble is announced by the conversation log, as today.

## Live typing box: how it works

**Approach chosen (from three considered):**

1. **Re-transcribe the growing utterance with the existing Whisper model, and commit
   words by local agreement.** This was picked. It uses the model already loaded, adds
   no dependency or service, and works in local mode.
2. **A true streaming speech model** (a cloud service or a local streaming model).
   Better accuracy and speed, but it replaces the speech-to-text step and needs a new
   dependency, plus an API key if it's a cloud service.
3. **Re-transcribe without agreement.** Simplest, but the text visibly rewrites itself.
   That is the flicker anti-goal.

**Speed on the reference machine.** Measured on the owner's machine (GTX 1650, CUDA,
`base.en`, int8): a back-to-back loop of passes took 150–190 ms for 1–5 s of speech,
but that overstated real calls. In a real call, passes (and even final transcripts)
take about 380–450 ms on this GPU. That is under the end-of-turn silence (the VAD
queues the final after 18 windows of 0.032 s, about 0.576 s). A preview pass can only
start while the caller is speaking (the VAD clears the waiting snapshot at the first
trailing-silence window and the service drops a held snapshot), and the final waits out
that silence, so a pass shorter than the silence has finished before the final wants
Whisper. Three rules keep passes that short (next paragraph); the slow-pass margin is
0.55 s.

What the code guarantees: a preview pass never starts during speech synthesis or while
a final is pending; any pass at or above the time budget turns previews off for the
call at once; 2 of the last 3 passes over 0.55 s turn them off. So at most one final
per call can be delayed by a single slow pass (for example CPU contention that began
mid-pass), after which previews are off. Measured on the owner's GTX 1650, one server
at a time, 4 runs of 5 lines: with previews on, end of speech to final transcript had a
median of 720–908 ms, against 979–1047 ms with them off (the preview passes keep the
GPU warm).

The same run shows why agreement matters. A 3 s cut read "...Dr. Smith next month";
the 4 s cut corrected it to "next Monday".

**Slower machines, and CPU contention** (for example CPU only, where a pass can take as
long as a final, or while speech synthesis saturates the CPU): the partial transcriber
tracks how long its passes take.
- It waits at least twice the recent pass time between passes, and never less than
  `PARTIAL_INTERVAL_SECONDS`.
- It starts no pass while the agent's speech is being synthesized (TTS raises a
  "synthesizing" count around each synthesis). Synthesis saturates the CPU, and passes
  that overlapped it took 1.6–3 s, long enough to still hold Whisper when the final
  wanted it. It waits instead, and the latest snapshot still wins. Finals are not
  affected.
- A pass that takes the VAD's end-of-turn budget or more (`max_silence_windows` x
  window duration = 18 x 0.032 s, about 0.576 s, computed from the VAD's own values)
  could have held Whisper when the final wanted it, so it turns partials off for the
  rest of the call at once. At most one such pass can happen per call.
- A pass longer than 0.55 s is slow, and its result is not shown (it is likely stale).
  One slow pass is tolerated, since a single spike can come from CPU contention. If 2
  of the last 3 passes were slow, the machine is too slow to keep the margin under the
  silence, so it stops partials for the rest of the call.
- Turning partials off logs a warning once per call. The box then shows only its idle
  text, and the final bubble still appears. The next call starts with partials on.

Answer speed wins over the preview: previews turn themselves off rather than risk
more than one delayed final per call.

**Server pieces:**

- **Snapshots from the VAD.** While an utterance is in progress and is a real turn
  (either the agent isn't speaking, or the speech has already barged in), the VAD
  offers a copy of the utterance audio so far every `PARTIAL_INTERVAL_SECONDS` (0.5 s)
  of new speech. Each snapshot carries the `call_id` and an utterance number.
- **When snapshots stop.** The VAD stops offering them as soon as the trailing silence
  that may end the turn begins. When the turn really ends, it marks the utterance as
  finished, whether or not a final segment was produced.
- **Partial transcriber.** A separate task keeps only the **latest** snapshot (older
  ones are dropped, never queued) and runs Whisper on it when Whisper is free.
- **The final transcript always comes first.** A partial never starts while a final
  segment is waiting or being transcribed. A partial still running when the final
  arrives is allowed to finish, but stopping snapshots at the first trailing silence
  means it is almost always done before the 0.6 s end of turn. The final's start time
  must be measured with and without the feature; see Done when.
- **Local agreement.** This is a pure function, unit-tested on its own. It compares
  each new hypothesis with the previous one word by word, ignoring case and
  punctuation. The longest common prefix becomes **settled**. Settled text only ever
  grows within an utterance, and once shown solid it is never withdrawn. The rest of
  the latest hypothesis is the **tail**.
- **Event.** `{"event": "partial", "utterance": n, "settled": "...", "tail": "..."}`
  goes through `queues.emit`. When an utterance ends with no final (too short, a
  backchannel, or an empty transcript), the server sends
  `{"event": "partial", "utterance": n, "done": true}`. The `stt` event for the final
  also ends that utterance's preview.
- **Call isolation.** Snapshots and partial results from an earlier call are dropped,
  the same way finals are today, and a new call starts with no utterance in progress.
- **Privacy.** Partial text is never logged above DEBUG, the same as the final
  transcript.
- **Settings.** `LIVE_TRANSCRIPT` (bool, default on) and `PARTIAL_INTERVAL_SECONDS`
  (default 0.5). With `LIVE_TRANSCRIPT` off, the server sends no partials and the box
  shows only its idle text.

**Browser pieces:**

- **State.** The UI state gains `draft: {utterance, settled, tail} | null`. A `partial`
  event sets it, ignoring an utterance older than the current one. A `partial` with
  `done`, an `stt` event, and call connecting, ended or error all clear it.
- **Rendering.** A new `renderComposer(el, state)` draws the idle, hearing and settled
  plus tail states. Settled and tail are text nodes, never HTML.

## Changes to existing code

- **Replaced:** `static/index.html` and `static/app.css`, to the new markup and styles.
- **Updated:** `static/js/render.js` (conversation, readouts, schedule and state
  rendering to the new markup and classes), `static/js/app.js` (the composer and trace
  colours from the new tokens) and `static/js/state.js` (`draft`).
- **Unchanged:** `traces.js` keeps drawing real levels, in the new colours and lane
  shapes. `call.js`, `dsp.js`, `capture-worklet.js` and `schedule.js` keep their logic;
  only the class names they share with the CSS may change.
- **Server:** `services/vad.py` (snapshots and the end-of-utterance mark), a new
  `services/local/partial_stt.py` (partial transcriber plus the agreement function),
  `core/lifecycle.py` (start it with the shared Whisper model), `config.py` (the two
  settings) and `local/stt.py` (the final-first coordination).
- **Docs:** README section on the call page (with new screenshots; that work resumes
  after this lands). The 2026-11-29 spec stays the reference for behaviour, and this
  document supersedes its "What it looks like" section.

## Testing

- **Python:**
  - local agreement: settled grows, is never withdrawn, ignores case and punctuation,
    and resets per utterance
  - VAD snapshots: cadence, none over the agent until barge-in, they stop at trailing
    silence, an end mark with and without a final
  - partial transcriber: keeps only the latest snapshot, never runs while a final waits,
    drops stale calls
  - the done event
- **JS:** reducer tests for `draft` (set, out-of-order utterance ignored, cleared by
  stt, done and call end). Render tests for the composer states (text nodes, no HTML).
  The existing render and state tests are updated to the new markup.
- **End to end:** extend `scripts/synthetic_call.py`:
  - at least two `partial` events arrive before the `stt` for a 3 s+ line
  - settled text never shrinks within an utterance
  - with `LIVE_TRANSCRIPT` on, the `stt` timing and the time from end of speech to the
    `stt` event are within 50 ms of a run with it off (median of the lines)

## Done when

- The page matches the mockup at 1440×900 and works at 390 px, in Thorium, Firefox and
  iPhone Safari.
- During a call the caller's words appear in the box within about a second of starting
  to speak. Settled words never change, and the bubble replaces the box on the pause.
- The agent answers no later than before, measured by the end-to-end check (at most one
  final per call can be delayed by a single slow preview pass; see How it works).
- All existing behaviour from the 2026-11-29 design still works: traces, readouts, cut
  off, echo switch, the schedule following the agent and booked-now.
- All test suites pass.

## Builder calls (decided here, not by the owner)

- **Light only.** The mockup is light; adding a dark theme would mean designing a
  second palette.
- **"Not working" slots:** a flat pale tint with a label instead of hatching, because
  the owner disliked the hatched grid.
- **Partial cadence 0.5 s,** stopping at the first trailing silence: a balance between
  responsiveness and CPU.
- **Connecting, error and resume states** (not in the mockups) follow the same
  language:
  - connecting: the orb says "Connecting…" and the button reads End call, still
    clickable. This keeps the behaviour from before the redesign, and it is the only
    way to cancel a mic prompt nobody answers or a socket that never opens.
  - errors: the existing error copy as a note in the conversation with a raspberry
    outline, and the button back to Start call
  - "Tap to resume audio": a marigold pill button at the top of the call panel
- **Box copy:** "Start a call to talk to the receptionist." (before a call), "Start
  talking. Your words appear here." (in a call, idle), "Sent when you pause" (hint).

## Left to the builder

Exact component markup and class names, the agreement normalisation details, how the
Whisper model is shared between the final and partial tasks (one model with a lock, or
two instances if memory allows), and mobile spacing within the mockup's language.
