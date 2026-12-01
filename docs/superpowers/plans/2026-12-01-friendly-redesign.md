# Friendly Redesign and Live Typing Box Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restyle the call page to the approved "Spruce & marigold" mockups, and add a
live typing box backed by partial Whisper transcription that is built not to delay the agent's
answer.

**Architecture:**
- **Server:** the VAD offers snapshots of the utterance in progress through a
  latest-only slot. A new `PartialSTTService` transcribes them with the existing
  Whisper model, behind a `WhisperGate` that always lets the final transcript go first.
  A pure `LocalAgreement` class turns successive hypotheses into settled + tail text,
  sent as `partial` UI events.
- **Browser:** gains a `draft` in state, plus a composer view.
- **Restyle:** the page is restyled to the mockup. The call, audio and echo-canceller
  logic stay untouched.

**Tech Stack:** Python 3.13, asyncio, FastAPI, faster-whisper, pytest (`uv run pytest
-q`); vanilla ES modules, no build step, `node --test tests/js/`.

**Spec:** `docs/superpowers/specs/2026-12-01-friendly-redesign-design.md`. Mockups:
`docs/superpowers/specs/2026-12-01-friendly-redesign-mockup.html` (during a call) and
`docs/superpowers/specs/2026-12-01-friendly-redesign-mockup-before-call.html`. The
behaviour reference stays `docs/superpowers/specs/2026-11-29-frontend-overhaul-design.md`.

## Global Constraints

- The final transcript should start no later than without the feature; at most one
  final per call can be delayed by a single slow pass, after which previews are off.
  Measured on the GTX 1650 (4 runs of 5 lines): median 720–908 ms with previews on vs
  979–1047 ms off. The end-to-end check allows +50 ms (median).
- No preview pass starts while TTS is synthesizing (`queues.tts_synthesizing`): passes
  that overlapped synthesis spiked to 1.6–3 s and could hold Whisper when the final
  wanted it.
- Settled text only grows within an utterance and is never withdrawn.
- The agent acts only on the final whole-utterance transcript. Partials are display
  only.
- Partials respect call isolation: anything tagged with an older `call_id` is dropped.
- Partial and final transcript text is never logged above DEBUG.
- Settings in `config.py`: `LIVE_TRANSCRIPT: bool = True` and
  `PARTIAL_INTERVAL_SECONDS: float = 0.5`. Constants:
  `PARTIAL_HARD_LIMIT_SECONDS` = the VAD's real end-of-turn budget (`max_silence_windows`
  x window duration = 18 x 0.032 s, about 0.576 s, derived from the VAD's values): one pass that
  long could have held Whisper when the final wanted it, so it turns partials off for
  the call at once. `PARTIAL_MAX_RUN_SECONDS = 0.55`: a slower pass counts as slow, and
  2 slow passes in the last 3 turn partials off for the call (the machine can't keep
  the margin under the silence). A warning is logged once per call.
  `PARTIAL_MAX_SECONDS = 25` (no partials past 25 s of utterance).
- **Server events:**
  - `{"event": "partial", "utterance": n, "settled": str, "tail": str}`
  - `{"event": "partial", "utterance": n, "done": true}`
  - `{"event": "stt", "text": str, "utterance": n}`
- **Box copy:**
  - before a call: "Start a call to talk to the receptionist." / hint "Your words appear
    here as you speak"
  - in a call, idle: "Start talking. Your words appear here."
  - hint during a call: "Sent when you pause"
- The box is not a live region. All server text goes in via `textContent`, never
  `innerHTML`.
- **Tokens:**
  - mist `#EEF3EE`
  - paper `#FFFFFF`
  - spruce `#123F35` / `#1A4E42` / `#245B4E`
  - ink `#1B2A25`
  - muted `#56665F`
  - marigold `#F4B23C`
  - mint `#CDEBD9`
  - mint trace `#9EE0BC`
  - raspberry `#C42D5A` (light tint `#FF8FB0` on spruce)
  - free line `#7C9488`
  - taken `#4E6B5F`
  - off tint `#E9EFEA`

  Fonts: Fredoka 500/600 (display) and Figtree 400–700 (body), from Google Fonts. No
  monospace. Light theme only.
- **Layout:** at 1440×900 the body never scrolls. Below 1100 px the columns stack. It
  must work at 390 px.
- Slot states are told apart without colour, at ≥ 3:1 non-text contrast. Not-working
  slots are a flat tint with a label, with no hatching.
- Commits: plain messages in the repo's style, with no AI attribution or
  Co-Authored-By trailer. Never stage the owner's uncommitted `pyproject.toml`
  description edit.

## Review Focus

1. **Back-to-back utterances.** The caller pauses just over 0.6 s and speaks again, so
   the next utterance's partials can arrive before the previous one's `stt`. The box
   must show the new words, and the late `stt` must not wipe them. Tests: Task 6
   `stt_clears_only_its_own_or_older_draft`; Task 4 `results_after_the_utterance_ended_are_dropped`.
2. **Whisper rewrites an earlier word** ("next month" becomes "next Monday" after it
   was settled). Settled stays as shown, and the tail continues from the new hypothesis
   after the settled word count. Test: Task 1 `settled_is_never_withdrawn`.
3. **A final transcript that comes back empty.** The box must still clear. Test: Task 3
   `empty_final_sends_done`. (A stale final from an ended call sends nothing; the browser
   already cleared its draft when that call ended.)
4. **A monologue over 25 s.** Partials stop and the box keeps its last text until the
   final arrives. Test: Task 2 `no_snapshots_past_the_partial_limit`.
5. **Speech over the agent that never becomes a barge-in.** It never reaches the box.
   Test: Task 2 `backchannel_over_the_agent_sends_no_snapshots`.
6. **A preview pass that finishes after a hang-up.** It must not reach the next caller.
   Test: Task 4 `result_finished_after_the_next_call_connected_is_dropped`.

---

### Task 1: Local agreement

**Files:**
- Create: `src/voice_agent/services/local/agreement.py`
- Test: `tests/test_agreement.py`

**Interfaces:**
- Produces: `class LocalAgreement` with `update(hypothesis: str) -> tuple[str, str]`
  (returns `(settled, tail)` as display strings) and `reset() -> None`.

- [ ] **Step 1: Write the failing tests**

```python
from voice_agent.services.local.agreement import LocalAgreement

def test_first_hypothesis_is_all_tail():
    la = LocalAgreement()
    assert la.update("Hi, I'd like") == ("", "Hi, I'd like")

def test_words_two_runs_agree_on_become_settled():
    la = LocalAgreement()
    la.update("Hi, I'd like to")
    assert la.update("Hi I'd like to book an") == ("Hi I'd like to", "book an")

def test_comparison_ignores_case_and_punctuation():
    la = LocalAgreement()
    la.update("hi, i'd like")
    settled, _ = la.update("Hi. I'd like it")
    assert settled == "Hi. I'd like"   # shown in the newest spelling

def test_settled_is_never_withdrawn():
    la = LocalAgreement()
    la.update("with Dr. Smith next month")
    la.update("with Dr. Smith next month at")          # settled: with Dr. Smith next month
    settled, tail = la.update("with Dr. Smith next Monday at ten")
    assert settled == "with Dr. Smith next month"       # kept as shown, though "month" now disagrees
    assert tail == "at ten"                             # the new words after the 5 settled ones

def test_empty_hypothesis_changes_nothing():
    la = LocalAgreement()
    la.update("Hello there")
    la.update("Hello there friend")
    assert la.update("") == ("Hello there", "")

def test_reset_starts_a_new_utterance():
    la = LocalAgreement()
    la.update("one two"); la.update("one two three")
    la.reset()
    assert la.update("four") == ("", "four")
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest -q tests/test_agreement.py`. Expected: fail with ImportError.

- [ ] **Step 3: Implement `LocalAgreement` in `agreement.py`**

State: the previous hypothesis's words and the committed (settled) word list.
- **Word normalisation:** lowercase, with leading and trailing punctuation stripped.
- **update:** commit the longest common prefix of the previous and new word lists,
  extended only beyond what is already committed. Committed words are never removed, and
  each keeps the spelling (case and punctuation) it had when it was first committed, so
  settled text never changes once shown. The tail is the new words after
  `len(committed)`.
- **Empty input:** return the current `(settled, "")` and keep the previous words.

- [ ] **Step 4: Run them to see them pass**

Run: `uv run pytest -q tests/test_agreement.py`. Expected: 6 passed.

- [ ] **Step 5: Commit** (`Add local agreement for live transcripts`)

---

### Task 2: VAD snapshots and utterance ends

**Files:**
- Modify: `src/voice_agent/core/queue_manager.py`
- Modify: `src/voice_agent/services/vad.py`
- Modify: `src/voice_agent/config.py` (the two settings)
- Modify: `tests/conftest.py` (`fresh_queues` also sets `queues.partial_audio = LatestOnly()`)
- Test: `tests/test_partials_vad.py`

**Interfaces:**
- **Produces, in `queue_manager.py`:**
  - `AudioChunk.utterance: int = 0`
  - `@dataclass Snapshot(audio: np.ndarray, call_id: int, utterance: int)`
  - `@dataclass UtteranceEnd(call_id: int, utterance: int, final: bool)`
  - `class LatestOnly` with `put(item) -> None` (replaces whatever is waiting),
    `async get() -> item` and `clear() -> None`. It creates its asyncio primitives
    lazily inside the running loop, because each test runs on a fresh event loop.
  - two new `QueueManager` fields: `partial_audio: LatestOnly` and
    `utterance_ends: asyncio.Queue`
  - `clear_all_queues()` also clears both of them.
- **Produces, in `VADService`:**
  - `self.utterance: int`, increasing for the life of the process and never reset
  - every final `AudioChunk` carries `utterance`
  - every utterance that ends (with a final, too short, or a backchannel) puts exactly
    one `UtteranceEnd`
  - `self.barged_in: bool`, reset with the segment state
- **Settings:** `settings.LIVE_TRANSCRIPT` and `settings.PARTIAL_INTERVAL_SECONDS`.

- [ ] **Step 1: Write the failing tests** (use the `LoudIsSpeech` stand-in model pattern
  from `tests/test_interruption.py`, and feed 32 ms windows)
  - `snapshots_every_half_second_of_speech`: 1.6 s of speech gives snapshots at about
    0.5, 1.0 and 1.5 s. Only the latest is waiting in `queues.partial_audio`, with
    growing audio and the same `utterance`.
  - `no_snapshots_during_trailing_silence`: after speech stops, 0.6 s of silence puts
    no new snapshot.
  - `utterance_end_follows_every_utterance`: one `UtteranceEnd(final=True)` with the
    same `utterance` as the final chunk.
  - `short_sound_ends_without_final`: 0.1 s gives `UtteranceEnd(final=False)`.
  - `backchannel_over_the_agent_sends_no_snapshots`: monkeypatch
    `PARTIAL_INTERVAL_SECONDS` to 0.064, so that without the gate a snapshot would
    appear before the barge-in at window 8. The agent is speaking and 0.6 s of speech
    starts over it: no snapshot before `barged_in`. 0.1 s of sound over the agent: none
    at all.
  - `speech_that_outlasts_the_agent_gets_snapshots`: speech starts over the agent's last
    words, then the agent finishes on its own (`speaking_until` passes) with no
    barge-in. Snapshots resume once the agent is silent.
  - `trailing_silence_clears_a_waiting_snapshot`: a snapshot is waiting in
    `queues.partial_audio` when the first silent window arrives, and afterwards the slot
    is empty.
  - `no_snapshots_past_the_partial_limit`: 26 s of speech gives no snapshot later than
    25 s of audio.
  - `live_transcript_off_sends_no_snapshots`: monkeypatch `LIVE_TRANSCRIPT=False`.
  - `snapshots_carry_the_call_id`.

- [ ] **Step 2: Run them to see them fail:** `uv run pytest -q tests/test_partials_vad.py`

- [ ] **Step 3: Implement**
  - Snapshot in the speech branch only, when at least `PARTIAL_INTERVAL_SECONDS` of
    audio has been added since the last snapshot.
  - Snapshot only if `not (started_over_agent and queues.is_agent_speaking) or
    barged_in`, `LIVE_TRANSCRIPT` is on, and the buffer is ≤ `PARTIAL_MAX_SECONDS`.
  - On the first silent window of a possible end of turn, call
    `queues.partial_audio.clear()`, so no pass can start late into the silence.
  - Snapshot audio is a copy (`np.concatenate`) of the buffer.
  - Bump `self.utterance` when a new utterance starts.
  - `reset()` (new call) clears `barged_in` too.

- [ ] **Step 4: Run them to see them pass,** then run the full suite
  (`uv run pytest -q`). The existing VAD and isolation tests still pass.

- [ ] **Step 5: Commit** (`Let the VAD offer snapshots of the utterance in progress`)

---

### Task 3: Whisper gate and final STT changes

**Files:**
- Create: `src/voice_agent/services/local/whisper_gate.py`
- Modify: `src/voice_agent/services/local/stt.py`
- Modify: `src/voice_agent/core/lifecycle.py` (the STT callback signature only)
- Test: `tests/test_whisper_gate.py`, and update `tests/test_call_isolation.py` if the
  callback signature is used there

**Interfaces:**
- **Produces:** `class WhisperGate`:
  - `final()`: an async context manager. It marks a final as waiting before it acquires
    the run lock.
  - `partial_may_start() -> bool`: true only when no final is waiting or running,
    `queues.transcribe` is empty (a final the VAD has put but STT hasn't taken yet
    counts as waiting), and the lock is free.
  - `partial()`: an async context manager that acquires the run lock.
- **`STTService.__init__`** gains `gate: WhisperGate | None = None` and runs each
  transcription inside `gate.final()` when it is given.
- **`STTService`** emits through `ui_callback(text: str, utterance: int)`. On an empty
  final, it emits `{"event": "partial", "utterance": n, "done": True}` instead. A stale
  final (call_id mismatch) emits nothing, as today
  (`tests/test_call_isolation.py` checks `ui_events` stays empty).
- **`ServiceManager._make_stt_callback`** emits `{"event": "stt", "text": text,
  "utterance": utterance}`.

- [ ] **Step 1: Write the failing tests**
  - `final_waits_for_a_running_partial_then_goes_first`: a partial holds the lock, then
    a final and a second partial attempt arrive. The final runs before any new partial,
    and `partial_may_start()` is False while the final waits.
  - `a_final_in_the_transcribe_queue_blocks_partials`: with an `AudioChunk` in
    `queues.transcribe` and the lock free, `partial_may_start()` is False.
  - `stt_event_carries_the_utterance`: a fake model and `AudioChunk(utterance=7)` emit
    `stt` with `utterance` 7.
  - `empty_final_sends_done`: a fake model that returns "" emits
    `{"event": "partial", "utterance": 7, "done": True}`, and nothing goes to
    `llm_input`.
  - `stale_final_sends_nothing`: on a call_id mismatch there is no `stt` and no done.
    The new call's page never had that draft.

- [ ] **Step 2: Run them to see them fail.**
- [ ] **Step 3: Implement `WhisperGate`** with an `asyncio.Lock` and a waiting-finals
  counter, then the STT changes.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** (`Let the final transcript always go before live previews`)

---

### Task 4: Partial transcriber

**Files:**
- Create: `src/voice_agent/services/local/partial_stt.py`
- Modify: `src/voice_agent/core/lifecycle.py` (create a `WhisperGate`, pass it to
  `STTService`, and start `PartialSTTService(model=stt.model, gate=gate)` when
  `settings.LIVE_TRANSCRIPT` is on). At startup, run one throwaway transcription of
  1 s of silence on the shared model, so the first real pass isn't a slow cold CUDA
  start that switches partials off for the first call.
- Test: `tests/test_partial_stt.py`

**Interfaces:**
- Consumes: `queues.partial_audio`, `queues.utterance_ends`, `Snapshot`,
  `UtteranceEnd` (Task 2), `WhisperGate` (Task 3) and `LocalAgreement` (Task 1).
- Produces: `class PartialSTTService(BaseService)` with
  `__init__(self, model: Any, gate: WhisperGate)`. It emits `partial` events through
  `queues.emit`.

- [ ] **Step 1: Write the failing tests** (fake model: returns scripted hypotheses and
  can sleep to simulate a slow pass)
  - `emits_settled_and_tail_per_snapshot`: three snapshots of one utterance give three
    `partial` events, with settled growing as `LocalAgreement` dictates.
  - `only_the_latest_snapshot_is_transcribed`: three snapshots put while a pass runs
    lead to one further pass, on the newest.
  - `waits_for_the_final`: while a final holds the gate, no partial pass starts.
  - `results_after_the_utterance_ended_are_dropped`: an `UtteranceEnd` arrives during a
    pass, and that pass's result is not emitted.
  - `new_utterance_resets_agreement`.
  - `stale_call_snapshots_are_dropped`.
  - `result_finished_after_the_next_call_connected_is_dropped`: `call_id` changes while
    a pass runs, and its result is not emitted (mirrors
    `tests/test_call_isolation.py::test_transcript_finished_after_the_next_call_connected_is_dropped`).
  - `a_single_slow_pass_keeps_previews_on`: one 0.57 s pass (slow, under the hard
    limit) among fast ones is not emitted, but later passes still emit and no warning
    is logged.
  - `two_slow_passes_in_three_turn_previews_off`: after two 0.57 s passes in three,
    nothing more is emitted for that call and one warning is logged. A new `call_id`
    turns partials back on. A companion test shows a 0.45 s pass does not turn
    previews off.
  - `slow_fast_slow_turns_previews_off`: the window is the last 3 passes, not 2 in a
    row.
  - `the_slow_window_resets_per_call`: in a new call one slow pass emits nothing but
    keeps previews on with no second warning; a second slow pass turns them off with a
    second warning.
  - `a_pass_at_the_hard_limit_turns_previews_off_at_once`: one 0.62 s pass is enough (the slow-pass tests raise the limit to 1.0 s so CI overhead can't trip it; a separate test asserts the limit equals `max_silence_windows` x window duration).
  - `no_pass_starts_while_tts_is_synthesizing`: with `queues.tts_synthesizing` set no
    pass starts; when it clears, one pass runs on the latest snapshot. (TTS side, in
    `tests/test_tts.py`: the count is up during synthesis and back down after, also
    when synthesis raises.)
  - `gap_between_passes_is_at_least_twice_the_recent_pass_time`: with
    `PARTIAL_INTERVAL_SECONDS` monkeypatched to 0.1 and 0.3 s passes, starts are at least
    0.6 s apart.
  - `utterance_end_without_final_emits_done`: `UtteranceEnd(final=False)` emits
    `{"event": "partial", "utterance": n, "done": True}`.
- [ ] **Step 2: Run them to see them fail.**
- [ ] **Step 3: Implement.**
  - The pass calls `model.transcribe(audio, beam_size=1, language="en",
    vad_filter=False)` and joins the segment texts inside one function, run in the
    executor inside `gate.partial()`. faster-whisper decodes lazily while the segments
    are iterated, so joining outside would decode on the event loop and outside the
    gate.
  - After the pass, drop the result if `snapshot.call_id != queues.call_id` or the
    utterance has ended.
  - The recent pass time is an exponential moving average (α 0.5).
  - A pass may start only when the gap is over, the gate allows it and
    `queues.tts_synthesizing` is 0 (`TTSService` raises it around its executor call,
    lowering it in `finally`).
  - Do not emit when the hypothesis is empty.
  - Log hypotheses at DEBUG only.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** (`Transcribe the caller's words while they speak`)

---

### Task 5: End-to-end check and README

**Files:**
- Modify: `scripts/synthetic_call.py`
- Modify: `README.md`

- [ ] **Step 1: Extend `synthetic_call.py`**
  - Record `partial` events per utterance.
  - New checks: at least 2 `partial` events before the `stt` of a line ≥ 3 s long;
    settled text never shrinks within an utterance; every utterance that had partials
    is closed by an `stt` or a `done`.
  - Add `--compare-latency`: run the lines twice, against servers started with
    `LIVE_TRANSCRIPT` on and off (`--port-off`). Print the median of the `stt` timing
    and of the time from the end of the line to the `stt` event for both. Fail if "on"
    exceeds "off" by more than 50 ms.
  New `run()` parameters get defaults, so the existing call in
  `tests/test_synthetic_call.py` still works. Kokoro is still loaded exactly once,
  before either server is called. Send one throwaway warm-up line to each server before
  measuring, and measure over at least 4 lines.
- [ ] **Step 2: Run it** against two local servers on free ports (check with `ss`),
  one started with `LIVE_TRANSCRIPT=false`:
  `uv run python scripts/synthetic_call.py --port A --port-off B --compare-latency`.
  Expected: every check passes, and the latency difference is ≤ 50 ms. Stop both
  servers afterwards.
- [ ] **Step 3: README.** Add the typing box to the "call page" list, and add
  `LIVE_TRANSCRIPT` and `PARTIAL_INTERVAL_SECONDS` to the settings table. Leave the
  screenshots for later. Run `uv run pytest -q`: all pass.
- [ ] **Step 4: Commit** (`Check live transcripts end to end and document them`)

---

### Task 6: Draft state and the composer view

**Files:**
- Modify: `src/voice_agent/static/js/state.js`
- Modify: `src/voice_agent/static/js/render.js`
- Modify: `src/voice_agent/static/js/app.js`
- Modify: `src/voice_agent/static/index.html` (add a minimal
  `<div id="composer" class="composer"><span class="mic" aria-hidden="true"></span><p class="draft"></p><span class="hint"></span></div>`
  at the bottom of the conversation section; Task 7 styles it)
- Test: `tests/js/state.test.mjs`, `tests/js/render.test.mjs`

**Interfaces:**
- **Produces, in `state.js`:**
  - `initialState()` gains `draft: null` and `closedUtterance: -1`
  - `reduce` handles `partial`
  - `stt` with an `utterance` closes it
- **Produces, in `render.js`:**
  - `composerView(state) -> {mode: 'idle'|'waiting'|'hearing', text: string, settled:
    string, tail: string, hint: string}`
  - `renderComposer(el: HTMLElement, state) -> void`
- **`app.js`** calls `renderComposer($('composer'), state)` whenever `draft` or `page`
  changes.

- [ ] **Step 1: Write the failing tests**
  - `partial_sets_the_draft`: `{event: 'partial', utterance: 3, settled: 'Hi', tail:
    'there'}` sets `draft` to `{utterance: 3, settled: 'Hi', tail: 'there'}`.
  - `partial_for_a_closed_or_older_utterance_is_ignored`.
  - `stt_clears_only_its_own_or_older_draft`: `draft.utterance` 5 plus an `stt` with
    utterance 4 keeps the draft. Utterance 5 clears it, and `closedUtterance` becomes 5.
  - `done_follows_the_same_rule_as_stt`: a `done` for utterance n clears the draft only
    if `draft.utterance <= n`, and sets `closedUtterance = max(closedUtterance, n)`.
    Draft 5 followed by a done for 4 keeps the draft.
  - `call_connecting_ended_and_error_clear_the_draft`: `connecting` also resets
    `closedUtterance` to -1.
  - `composer_view_by_page_and_draft`:
    - `idle` page gives mode `idle` with the before-call copy and hint
    - `in_call` without a draft gives mode `waiting` with "Start talking. Your words
      appear here." and hint "Sent when you pause"
    - `in_call` with a draft gives mode `hearing` with the settled and tail strings
    - `connecting` gives mode `idle` with text "Connecting…" and the before-call hint
    - `ended` and `error` give mode `idle` with the before-call copy
  - `render_composer_uses_text_not_html`: with a small fake element, a settled string
    containing `<b>x</b>` comes out as literal text.
  - The existing `stt` tests still pass when the event has no `utterance`. Treat that as
    closing any draft.
- [ ] **Step 2: Run** `node --test tests/js/` to see them fail.
- [ ] **Step 3: Implement.** `renderComposer` sets `el.dataset.state = mode`. It fills
  `.draft` with `textContent` spans (`.settled`, `.tail`, an empty `.caret` while
  hearing) and sets `.hint`.
- [ ] **Step 4: Run** `node --test tests/js/`. Expected: all pass.
- [ ] **Step 5: Commit** (`Show the caller's words as they speak`)

---

### Task 7: Page restyle (call panel, conversation, composer)

**Files:**
- Modify: `src/voice_agent/static/index.html`
- Modify: `src/voice_agent/static/app.css` (rewritten to the mockup's tokens and
  components)
- Modify: `src/voice_agent/static/js/render.js` (log entry markup, `stateLabel`,
  `renderState`)
- Modify: `src/voice_agent/static/js/traces.js` (the cut label font becomes Figtree)
- Test: `tests/js/render.test.mjs`

**Interfaces:**
- Consumes: `renderComposer` and `#composer` (Task 6).
- **Keeps** these ids, which `app.js` and `call.js` rely on: `callButton`, `aecToggle`
  (stays a `<button aria-pressed>` with the two option spans, styled as the segmented
  control), `resumeAudio`, `agentState`, `timer`, `traceCaller`, `traceAgent`,
  `readoutStt`, `readoutLlm`, `readoutStop`, `readoutErle` (each with a
  `.readout-value`), `log`, `scheduleDate`, `scheduleGrid`, `schedulePrev`,
  `scheduleNext`, plus the new `composer`.
- **Keeps** the CSS variables `--caller` (`#9EE0BC`), `--agent` (`#F4B23C`) and `--cut`
  (`#FF8FB0`), which `app.js` and `traces.js` read.
- **Keeps until Task 8:** the schedule section's CSS, the `--screen`, `--slot`, `--hatch`
  and `--doc-*` tokens, and the `.vh` and `.grid-note` rules. The existing contrast test
  reads them, and Task 8 replaces them.
- **Keeps** the `[hidden] { display: none !important; }` rule, because `call.js` shows
  and hides the resume button only through `hidden`.
- **Produces:**
  - `renderState` sets `document.body.dataset.page = state.page`. The CSS shows the
    timer on `connecting`, `in_call`, `ended` and `error` (the frozen call length after a
    call stays, as in the 2026-11-29 design), and the "Ask about appointments by voice"
    subline only on `idle`.
  - `renderState` sets only the text of a label span inside `#callButton`
    (`.call-label`), so the phone icon survives.
  - `renderReadouts` writes the number and a `<small>` unit as two text nodes, using a
    new `formatParts(ms) -> {value: string, unit: string}` (`{value: '490', unit:
    'ms'}`, `{value: '1.9', unit: 's'}`, `{value: '—', unit: ''}`) and the dB
    equivalent. `formatMs` and `formatDb` stay as they are for other uses.
  - The Start call button uses the marigold style; End call uses raspberry.
  - `stateLabel` speaking text becomes `'Speaking'`.

- [ ] **Step 1: Update the tests first**
  - `state_label_follows_page_then_agent_state` expects `'Speaking'`.
  - New `log_entry_markup_test` uses a minimal fake `document` like
    `tests/js/call.test.mjs`. If that's impractical, export
    `entryParts(entry) -> {kind, who, text, cutOff, toolName, meta, result}` and test
    that instead:
    - caller lines become mint bubbles (`.you .bubble`)
    - agent lines become `.her` with an avatar and `.said`
    - the holding line becomes `.aside.hold`
    - tool lines become `.aside.tool` with the name, the `toolMeta` args and a result
      badge. The badge class comes from the tool status: `res-ok` for `available`,
      `res-done` for `confirmed`, `rescheduled` and `cancelled`, `res-info` otherwise
      (including `success`, whose summary is a count). The badge text is the summary
      with a leading "→ " stripped. The tool's `ms` stays as small muted text after the
      badge.
    - cut off puts `.cut-tag` inside `.who` and adds `.cutoff` to the entry node
    - `entryParts` returns `{kind: 'caller'|'agent'|'holding'|'tool'|'note', who, text,
      cutOff, toolName, meta, result, resultClass, ms}`
  - `cut_off_after_render_tags_the_who_line`: an agent entry rendered first, then cut off
    by the in-place update path in `renderLog`, ends up with the tag inside `.who` and
    `.cutoff` on the node. The same goes for a holding line, which has no `.who`: the
    tag is appended to the `.hold` node and it gets `.cutoff`.
- [ ] **Step 2: Run them to see them fail.**
- [ ] **Step 3: Rewrite the markup and CSS** to the two mockups.
  - The pre-call conversation is the welcome block from the before-call mockup, with
    `class="intro idle"`, so `renderLog`'s existing `.idle` selectors still find and
    clone it.
  - The error note is `.entry-error`, with a raspberry outline.
  - The resume button is a marigold pill at the top of the call panel.
  - The connecting state shows "Connecting…" in the orb's state text. The button
    reads End call and stays clickable, as before the redesign: it is the only way
    to cancel a mic prompt nobody answers or a socket that never opens.
  - Add `prefers-reduced-motion` rules for the mic pulse and the caret.
- [ ] **Step 4: Run** `node --test tests/js/` and `uv run pytest -q`. Expected: all
  pass.
- [ ] **Step 5: Visual check.** Start the app on a free port with a scratch
  `DATABASE_URL`. Compare with the mockups at 1440×900 and 390 px in the T3 preview
  (`mcp__t3-code__preview_*`, your own tab, closed afterwards). Drive the in-call look
  with `window.__voiceAgent.dispatch(...)`, using the events from the mockup's
  conversation. The body must not scroll at 1440×900. Stop the server.
- [ ] **Step 6: Commit** (`Restyle the call page: spruce call panel, chat-style
  conversation, typing box`)

---

### Task 8: Appointment book restyle

**Files:**
- Modify: `src/voice_agent/static/js/schedule.js`
- Modify: `src/voice_agent/static/js/render.js` (`renderSchedule`)
- Modify: `src/voice_agent/static/app.css` (the schedule section)
- Modify: `src/voice_agent/static/index.html` (the legend)
- Test: `tests/js/schedule.test.mjs`, `tests/js/render.test.mjs`

**Interfaces:**
- **Produces:** `offLabel(day, doctorName, time) -> string | null` in `schedule.js`.
  Times are written without a leading zero ("9:30", not "09:30"). The tests use the
  existing `DAY` fixture's values.
  It returns a label only on the first not-working row of each run:
  - "Not working today" (no hours, on the first row)
  - "Starts at 9:00" (before hours)
  - "Not working after 12:00" (after hours, on the first row after the end)
- **`renderSchedule`** keeps the `<table>` (it's accessible) and the scroll behaviour.
  - Head cells: an initial badge, the name and the specialization.
  - Taken slots show "Taken".
  - Booked now shows a tick plus "Booked now".
  - Off cells are a flat tint, with `offLabel` text when there is one.
  - Times are labelled on the hour in bold and on the half hour in small type. The :15
    and :45 row headers keep their time text in a `.vh` (visually hidden) span, so every
    row still has a header for screen readers.

- [ ] **Step 1: Write the failing tests**
  - `off_label_marks_the_start_of_each_run`: covers all three cases, and returns `null`
    for the other off rows and for working rows.
  - Rewrite `schedule_slot_states_meet_non_text_contrast` for the new tokens. Each
    selector it reads must be a single-selector rule in app.css, because `rule()`
    matches the selector exactly:
    - `.slot.free` `border-color`, `.slot.taken` `background`, `.slot.new` `background`,
      `.slot.off` `background`, `.off-label` `color`
    - `.key-free`, `.key-taken`, `.key-off` and `.key-new`, the same properties
    - against `--paper`: free border ≥ 3:1, taken ≥ 3:1, and the off label ≥ 4.5:1
      (it's text)
    - taken vs booked now ≥ 3:1, or distinguished by the tick and label. If so, read
      `index.html` and assert that the booked-now legend key contains the tick `<svg>`.
  - Remove the old `--screen`, `--slot`, `--hatch` and `--doc-*` tokens and the hatched
    rules, and update the test so nothing reads them.
- [ ] **Step 2: Run them to see them fail.**
- [ ] **Step 3: Implement** to the mockups.
- [ ] **Step 4: Run** `node --test tests/js/`. Expected: all pass.
- [ ] **Step 5: Visual check** as in Task 7 Step 5. Include a `tool` event with
  `focus.time` set, to see "being checked", and a confirmed booking.
- [ ] **Step 6: Commit** (`Restyle the appointment book`)
