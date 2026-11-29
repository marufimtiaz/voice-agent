# Frontend Overhaul Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the generic call page with the "ward monitor + live schedule" page. The server streams what the agent is doing. The browser audio path works with speakers, including on iOS. M2 adds a hand-built echo canceller.

**Architecture:**
- **Server:** one new UI event queue (`queues.ui_events`) that the WebSocket forwards to the browser, plus a read-only `GET /api/schedule` endpoint.
- **Browser:** plain ES modules under `src/voice_agent/static/js/`, served by FastAPI with no build step.
  - Pure logic (DSP, the UI state reducer, schedule maths) is tested with `node --test`.
  - DOM and audio code is checked in the T3 preview tools and by the user on real devices.

**Tech Stack:** Python 3.13, FastAPI, asyncio, SQLModel, pytest and pytest-asyncio, httpx (`ASGITransport`). Browser: vanilla JS ES modules, Web Audio (AudioWorklet), Canvas 2D. Node 20 for `node --test`.

**Spec:** `docs/superpowers/specs/2026-11-29-frontend-overhaul-design.md`. The approved mockup is `docs/superpowers/specs/2026-11-29-frontend-overhaul-mockup.html`. Read both before any task.

## Global Constraints

- **No framework, no bundler, no Node dependencies.** `node --test` uses only the standard library.
- **ES modules under `src/voice_agent/static/js/`.** That folder gets a `package.json` with `{"type": "module"}` so Node 20 loads them.
- **Never send patient details other than the caller's own to the browser.** `/api/schedule` has no patient fields. A slot booked during the call shows "booked now".
- **No fake signals.** Waveforms come from real analysers, and readouts come from measured values.
- **Colours** (exact):
  - screen `#0F1A1F`, ink `#D7E3E8`, dim `#7C9099`, rule `#23343B`/`#24363D`
  - caller `#5EE0A0`, agent `#56C8F0`, tool/checking `#E8C35A`, cut off `#F07A6A`
- **Fonts:** Chivo Mono for the monitor, labels, readouts and tool lines; Atkinson Hyperlegible for captions. Both from Google Fonts, with system fallbacks.
- **Slots** are 15 minutes (`SLOT_MINUTES` in `services/tools.py`).
- **Live calls must work** on desktop Chromium and Firefox, Android Chrome and iOS Safari.
- **Barge-in must work on speakers,** and the agent must never cut itself off by hearing its own voice.
- **Errors appear in the page, never through `alert()`.**
- **Commits** never carry AI attribution. That's the user's global rule.

## Review Focus

1. **Agent's voice reaches the mic on laptop speakers.** It must not trigger barge-in.
   - Test: `test_echo_only_is_attenuated_after_warmup` in Task 8.
   - Test: `test_near_end_speech_over_echo_passes` in Task 8.
2. **A booking commits after the caller interrupts.** The schedule must still turn green.
   - Test: `test_stale_turn_still_emits_tool_and_done` in Task 4.
3. **The interrupting speech never becomes a turn** (filtered, too short, or empty STT). The page must not stay stuck on "thinking".
   - Covered by `turn: done` in a `finally`.
   - Test: `test_turn_done_sent_when_step_raises` in Task 4.
4. **A day with no doctors** (weekend navigation, or a focus on a Sunday). It shows a message, not an empty grid.
   - Test: `test_closed_day_has_no_rows` in Task 10.
   - The DOM check is in Task 12.
5. **The socket closes mid-reply** (server restart, "Line Busy" 1013).
   - The microphone is released and the page shows the right error.
   - Test: `test_line_busy_close_maps_to_error` in Task 10.
   - The manual check is in Task 13.

---

## Milestone 1: the page, events and audio path

### Task 1: Canonical doctor name in cancel, reschedule and failed-booking results

**Files:**
- Modify: `src/voice_agent/services/tools.py`
  - failed booking: lines 431, 448
  - cancel: line 653
  - reschedule: lines 687, 694, 695
- Test: `tests/test_booking.py`

**Interfaces:**
- Produces: every `book_appointment`, `cancel_appointment` and `reschedule_appointment` result returned after the doctor is found includes `"doctor": doctor.name`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_cancel_and_reschedule_results_name_the_doctor(db):
    await book(at(MON, 10), doctor="smith")
    moved = await call("reschedule_appointment", doctor_name="doctor smith", old_date_time=at(MON, 10),
                       new_date_time=at(MON, 11), patient_name="Ann Lee", patient_phone=PHONE)
    cancelled = await cancel(at(MON, 11), doctor="Smith")
    assert moved["doctor"] == "Dr. Smith"
    assert cancelled["doctor"] == "Dr. Smith"

async def test_failed_booking_names_the_doctor(db):
    assert (await book(at(MON, 10, 10), doctor="smith"))["doctor"] == "Dr. Smith"
```

- [ ] **Step 2: Run them.**
  - Command: `uv run pytest tests/test_booking.py -k names_the_doctor -q`
  - Expected: 2 failed (`KeyError: 'doctor'`).
- [ ] **Step 3: Add the field.** Add `"doctor": doctor.name` to the six result dicts listed above.
- [ ] **Step 4: Run the suite.**
  - Command: `uv run pytest -q`
  - Expected: all pass.
- [ ] **Step 5: Commit** with message "Name the doctor in cancel, reschedule and failed booking results".

### Task 2: UI event channel, STT timing, and clear+interrupt sent together

**Files:**
- Modify: `src/voice_agent/core/queue_manager.py`
  - Add `ui_events`. Remove `stt_output` and `llm_output`.
  - Add `emit`.
  - `interrupt(ms)` passes `ms` to `on_interrupt`.
- Modify: `src/voice_agent/core/lifecycle.py:63-73`. The callbacks emit `stt`/`llm` events.
- Modify: `src/voice_agent/services/local/stt.py:56-64`. Emit a `timing` event for each non-empty transcript.
- Modify: `src/voice_agent/api/websocket.py`
  - Replace `_stt_loop`/`_llm_loop` (lines 182-212) and their tasks with one `_ui_loop`.
  - `_clear_browser_audio(websocket, ms)` sends `clear` and then `interrupt`.
- Test: `tests/test_ui_events.py` (new). Reuse `FakeBrowser`, `call` and `fresh_queues` by moving them from `tests/test_interruption.py` into `tests/conftest.py`.

**Interfaces:**
- Produces:
  - `QueueManager.ui_events: asyncio.Queue[dict]`
  - `QueueManager.emit(event: dict) -> None` (sync, `put_nowait`)
  - `QueueManager.interrupt(ms: Optional[int] = None) -> Awaitable[None]`
  - `QueueManager.on_interrupt: Optional[Callable[[Optional[int]], Awaitable[None]]]`
- Wire format (JSON text frames, server → browser):
  - `{"event":"stt","text":str}`
  - `{"event":"llm","text":str}`
  - `{"event":"timing","stage":"stt"|"llm","ms":int}`
  - `{"event":"clear"}` immediately followed by `{"event":"interrupt","ms":int|null}`
  - Tasks 3 and 4 add `turn` and `tool`.
- `clear_all_queues()` also drains `ui_events`.

- [ ] **Step 1: Move the WebSocket test fixtures.** Move `FakeBrowser`, the `call` fixture, `tone` and `fresh_queues` into `tests/conftest.py`. Run `uv run pytest -q` and expect all to pass, so the move is behaviour-neutral.
- [ ] **Step 2: Write the failing tests** in `tests/test_ui_events.py`.

```python
async def test_ui_events_are_forwarded_in_order(call):
    queues.emit({"event": "stt", "text": "hello"})
    queues.emit({"event": "timing", "stage": "stt", "ms": 212})
    await asyncio.sleep(0.05)
    assert [m for _, m in call.events if m["event"] != "media"] == [
        {"event": "stt", "text": "hello"}, {"event": "timing", "stage": "stt", "ms": 212}]

async def test_interrupt_sends_clear_then_interrupt_with_ms(call):
    await queues.interrupt(ms=270)
    kinds = [m for _, m in call.events]
    assert kinds[-2:] == [{"event": "clear"}, {"event": "interrupt", "ms": 270}]
```

- [ ] **Step 3: Run them.**
  - Command: `uv run pytest tests/test_ui_events.py -q`
  - Expected: FAIL (`emit` doesn't exist).
- [ ] **Step 4: Implement the interfaces above.**
  - The STT timing `ms` is the `duration_ms` already computed in `stt.py`, rounded to an int. Emit it only when the text is non-empty.
  - The lifecycle callbacks keep their signature `(text: str)`. Only their bodies change.
- [ ] **Step 5: Run the suite.**
  - Command: `uv run pytest -q`
  - Expected: all pass.
- [ ] **Step 6: Commit** with message "Send UI events to the browser over one channel".

### Task 3: Barge-in onset timing in the VAD

**Files:**
- Modify: `src/voice_agent/services/vad.py:78-92`
- Test: `tests/test_interruption.py`

**Interfaces:**
- Consumes: `queues.interrupt(ms)` from Task 2.
- Produces: `VADService.over_agent_onset: Optional[float]` (`time.monotonic()`). It's set at the first speech window heard while `queues.is_agent_speaking` and reset when the segment ends. `ms` is `round((now - over_agent_onset) * 1000)`.

- [ ] **Step 1: Write the failing test.**

```python
async def test_interrupt_reports_time_from_speech_over_agent(vad):
    sent = []
    async def capture(ms): sent.append(ms)
    queues.on_interrupt = capture
    agent_speaks_for(10)
    await hear(vad, 0.6)
    assert len(sent) == 1 and isinstance(sent[0], int) and sent[0] >= 0
```

- [ ] **Step 2: Run it.**
  - Command: `uv run pytest tests/test_interruption.py -k reports_time -q`
  - Expected: FAIL (`sent == [None]`).
- [ ] **Step 3: Implement.** Pass `ms` into `queues.interrupt(ms=...)`.
- [ ] **Step 4: Run the suite.**
  - Command: `uv run pytest -q`
  - Expected: all pass.
- [ ] **Step 5: Commit** with message "Measure how long the caller spoke over the agent before it stopped".

### Task 4: Turn, tool and LLM timing events

**Files:**
- Create: `src/voice_agent/services/tool_events.py`, with the pure function `build_tool_event`.
- Modify: `src/voice_agent/services/llm_base.py`
  - `_reasoning_loop` emits `turn` events in try/finally.
  - New `_run_tool`.
  - `_send_response` emits `timing: llm` once per turn.
  - New `HOLDING_LINE` constant, used by `_ack_once`.
- Modify: `src/voice_agent/services/cloud/llm.py:139` and `src/voice_agent/services/local/llm.py:113`. Call `self._run_tool(func_name, args)` instead of `AppointmentToolkit.execute_tool`.
- Test: `tests/test_tool_events.py` (new) and `tests/test_interruption.py`, which has `ScriptedLLM`.

**Interfaces:**
- Consumes: `queues.emit` (Task 2), and the `doctor` field in results (Task 1).
- Produces:
  - `build_tool_event(name: str, args: dict | str | None, result_json: str, ms: float) -> dict`. It returns `{"event":"tool","name","args":dict,"status":str,"summary":str,"ms":int,"focus":dict|None,"changed":bool}`.
  - `BaseLLMService._run_tool(name: str, args: dict | str | None) -> Awaitable[str]`. It runs the tool, times only `execute_tool`, emits the event and returns the result JSON.
  - `HOLDING_LINE = "Let me check that for you."` in `llm_base.py`.
- Rules from the spec:
  - **Unparseable args** become `{}`.
  - **`status`:** the result's `status`; otherwise `"error"` if `error` is present; otherwise `"unknown"`.
  - **`focus`:** `{"date":"YYYY-MM-DD","doctor":result["doctor"],"time":"HH:MM"|None}`.
    - The date and time come from `date_time`, or from `new_date_time` for reschedule.
    - For `list_appointments`/`get_doctor_schedule`, the date comes from `date` and the time is `None`.
    - For `list_available_doctors`, the result is `{"date":..., "doctor": None, "time": None}`.
    - It's `None` when the result has no `doctor` (except `list_available_doctors`), or for `list_doctors` and `find_my_appointments`.
  - **`changed`** is true only for `book_appointment` + `confirmed`, `cancel_appointment` + `cancelled`, and `reschedule_appointment` + `rescheduled`.
  - **`summary`** wording is the builder's choice, except where the tests below pin it.
- **Turn events** use the wire format `{"event":"turn","phase":"thinking"|"done"}`. `done` is always emitted, from `finally`, even for stale or raising turns.
- **Tool events are never suppressed for stale turns.**
- **`timing: llm`:**
  - Measured from the start of `_reasoning_loop` to the first `_send_response` call in the turn whose text isn't `HOLDING_LINE`.
  - Emitted only if that text is actually sent, meaning the turn isn't stale.
  - Emitted at most once per turn.

- [ ] **Step 1: Write the failing tests.**

```python
# tests/test_tool_events.py
def ev(name, args, result): return build_tool_event(name, args, json.dumps(result), 41.6)

def test_confirmed_booking_focuses_the_slot_and_marks_change():
    e = ev("book_appointment", '{"doctor_name":"smith","date_time":"2026-11-30T10:00:00"}',
           {"status": "confirmed", "id": 1, "doctor": "Dr. Smith"})
    assert e["focus"] == {"date": "2026-11-30", "doctor": "Dr. Smith", "time": "10:00"}
    assert e["changed"] is True and e["summary"] == "→ confirmed" and e["ms"] == 42

def test_reschedule_focuses_the_new_slot():
    e = ev("reschedule_appointment", {"doctor_name": "x", "old_date_time": "2026-11-30T10:00:00",
           "new_date_time": "2026-11-30T11:15:00"}, {"status": "rescheduled", "doctor": "Dr. Smith"})
    assert e["focus"]["time"] == "11:15" and e["changed"] is True

def test_unknown_doctor_has_no_focus_and_error_status():
    e = ev("check_availability", {"doctor_name": "nobody", "date_time": "2026-11-30T10:00:00"},
           {"status": "error", "message": "Doctor not found."})
    assert e["focus"] is None and e["status"] == "error" and e["changed"] is False

def test_error_without_status_and_bad_args():
    e = ev("book_appointment", "{not json", {"error": "Invalid arguments for book_appointment"})
    assert e["args"] == {} and e["status"] == "error"

def test_list_appointments_summary_counts_booked():
    e = ev("list_appointments", {"doctor_name": "smith", "date": "2026-11-30"},
           {"status": "success", "doctor": "Dr. Smith", "appointments": [{"start_time": "x", "status": "scheduled"}] * 4})
    assert e["summary"] == "→ 4 booked" and e["focus"] == {"date": "2026-11-30", "doctor": "Dr. Smith", "time": None}

def test_available_doctors_focuses_the_date_only():
    e = ev("list_available_doctors", {"date": "2026-11-30"}, {"status": "success", "date": "2026-11-30", "available": []})
    assert e["focus"] == {"date": "2026-11-30", "doctor": None, "time": None}
```

```python
# tests/test_interruption.py — add, with a helper that drains queues.ui_events into a list
async def test_turn_events_and_llm_timing_for_a_normal_turn():
    llm = ScriptedLLM([("Yes, he is.", False, False)])
    llm._append_user_message("Is Dr. Smith in?")
    await llm._reasoning_loop()
    events = drain_ui_events()
    assert [e["event"] for e in events] == ["turn", "timing", "turn"]  # ScriptedLLM has no ui_callback
    assert events[0]["phase"] == "thinking" and events[-1]["phase"] == "done"

async def test_stale_turn_still_emits_tool_and_done(db):
    llm = ToolCallingLLM(interrupt_before_tool=True,  # interrupts, then calls book_appointment via _run_tool
                         tool=("book_appointment", {"doctor_name": "Dr. Smith", "date_time": at(MON, 10),
                                                    "patient_name": "Ann Lee", "patient_phone": "555-010-2000"}))
    llm._append_user_message("Book it")
    await llm._reasoning_loop()
    events = drain_ui_events()
    assert any(e["event"] == "tool" and e["changed"] for e in events)
    assert events[-1] == {"event": "turn", "phase": "done"}
    assert not any(e["event"] == "timing" for e in events)

async def test_turn_done_sent_when_step_raises():
    llm = RaisingLLM()   # _generate_step raises RuntimeError
    llm._append_user_message("hi")
    with pytest.raises(RuntimeError):
        await llm._reasoning_loop()
    assert drain_ui_events()[-1] == {"event": "turn", "phase": "done"}
```

Note: `ToolCallingLLM` and `RaisingLLM` are small `BaseLLMService` subclasses in the test file, written alongside `ScriptedLLM`.

- [ ] **Step 2: Run them.**
  - Command: `uv run pytest tests/test_tool_events.py tests/test_interruption.py -q`
  - Expected: the new tests FAIL.
- [ ] **Step 3: Implement `tool_events.py`, then the `llm_base.py` changes, then switch both providers to `_run_tool`.**
- [ ] **Step 4: Run the suite.**
  - Command: `uv run pytest -q`
  - Expected: all pass.
- [ ] **Step 5: Commit** with message "Stream turn, tool and timing events to the browser".

### Task 5: `GET /api/schedule`

**Files:**
- Create: `src/voice_agent/api/schedule.py`
- Modify: `src/voice_agent/main.py`. Add `app.include_router(schedule_router)`.
- Test: `tests/test_schedule.py` (new). Mount the router on a bare `FastAPI()` and call it through `httpx.AsyncClient(transport=ASGITransport(app))`. Don't import `main`, which would pull in the models' services.

**Interfaces:**
- Produces:
  - `async def day_schedule(day: date) -> dict`
  - `router: APIRouter` with `GET /api/schedule?date=YYYY-MM-DD` (default today; 400 `{"detail": "Use a date like 2026-11-30."}` on a bad date)
- Response shape:
  - `{"date": "YYYY-MM-DD", "slot_minutes": 15, "doctors": [...]}`
  - Each doctor is `{"name", "specialization", "hours": ["HH:MM","HH:MM"] | null, "booked": ["HH:MM", ...]}`.
  - Doctors are sorted by name. `booked` is sorted with no duplicates.
- Rules:
  - **Hours** come from `AppointmentToolkit._working_hours`, which also covers exceptions.
  - **Booked slots:** each `scheduled` appointment marks the quarter-hour slots overlapping `[start, start+15min)`. A booking at 11:10 marks 11:00 and 11:15.

- [ ] **Step 1: Write the failing tests.**
  - `test_schedule_lists_hours_and_booked_slots`: Dr. Smith on Monday has hours `["09:00","17:00"]`. After `book(at(MON,10))`, `booked == ["10:00"]`. Dr. House on Monday has `hours is None`.
  - `test_schedule_marks_both_slots_of_an_off_grid_booking`: an `add_row` at 11:10 gives `["11:00","11:15"]`.
  - `test_schedule_ignores_cancelled`: book, then cancel. `booked == []`.
  - `test_schedule_uses_exceptions`: Dr. House's Saturday extra clinic from 10 to 12 gives `hours == ["10:00","12:00"]`.
  - `test_schedule_never_contains_patient_details`: book as Ann Lee with `PHONE`. Neither `"Ann"` nor `"555"` appears in the response text.
  - `test_bad_date_is_400`: `?date=tomorrow` gives a 400.
- [ ] **Step 2: Run them.**
  - Command: `uv run pytest tests/test_schedule.py -q`
  - Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `day_schedule` and the router, then include it in `main.py`.
- [ ] **Step 4: Run the suite.**
  - Command: `uv run pytest -q`
  - Expected: all pass.
- [ ] **Step 5: Commit** with message "Add a read-only day schedule endpoint".

### Task 6: Synthetic caller script

**Files:**
- Create: `scripts/synthetic_call.py`, adapted from the barge-in script at `/tmp/claude-1000/-home-maruf-Projects-voice-agent/3ee17230-b1c3-4057-8bfd-3fb44348cff6/scratchpad/barge_in_e2e.py`.

**Interfaces:**
- CLI: `uv run python scripts/synthetic_call.py --port 8799 [--interrupt-after 1.5]`
- Behaviour:
  1. Kokoro-voices two caller lines.
  2. Streams them as real-time 512-sample frames with silence in between.
  3. Interrupts the first answer after `--interrupt-after` seconds of agent audio.
  4. Prints a timeline.
  5. Exits non-zero unless all of these hold:
     - At least one `turn` thinking/done pair arrived, with `timing` stt and llm.
     - At least one `tool` event arrived.
     - A `clear` was directly followed by `interrupt`.
     - Agent audio arrived after the interrupt.

- [ ] **Step 1: Write the script.**
- [ ] **Step 2: Run it.**
  - Start the server on a copy of `hospital.db`: `DATABASE_URL=sqlite+aiosqlite:///<scratch>/smoke.db uv run uvicorn voice_agent.main:app --port 8799`. First check the port is free with `ss -ltn`.
  - Run the script.
  - Expected: exit 0, and a timeline showing turn/tool/timing/clear/interrupt in order.
- [ ] **Step 3: Commit** with message "Add a synthetic caller for end-to-end checks".

### Task 7: Static scaffolding and `node --test` setup

**Files:**
- Create: `src/voice_agent/static/js/package.json`: `{"type": "module"}`
- Create: `tests/js/smoke.test.mjs`. It imports `../../src/voice_agent/static/js/dsp.js` and asserts the module loads.
- Create: `src/voice_agent/static/js/dsp.js` as an empty module, to be filled in Task 8.

- [ ] **Step 1: Run the tests.**
  - Command: `node --test tests/js/`
  - Expected: 1 pass.
- [ ] **Step 2: Commit** with message "Set up browser module tests".

### Task 8: DSP: downsampler, Int16 conversion, levels, echo gate

**Files:**
- Modify: `src/voice_agent/static/js/dsp.js`
- Test: `tests/js/dsp.test.mjs`

**Interfaces:**
- Produces (named exports):
  - `class Downsampler { constructor(fromRate: number, toRate = 16000); push(input: Float32Array): Float32Array }`. It's streaming: state carries across calls, and the output length over many calls equals `round(totalIn * toRate / fromRate)` ± 1. An anti-aliasing low-pass at or below 0.45·toRate is required (e.g. a windowed-sinc FIR, then linear interpolation).
  - `floatToInt16(x: Float32Array): Int16Array` clips to [-1, 1].
  - `int16ToFloat(x: Int16Array): Float32Array` divides by 32768.
  - `rms(x: Float32Array): number`
  - `class EchoGate { constructor({ frameSize = 512, sampleRate = 16000 } = {}); process(mic: Float32Array, ref: Float32Array): Float32Array; get attenuating(): boolean }`. Frames are equal-length and time-aligned on the same clock.
- **EchoGate algorithm** (the tests don't fully determine it):
  - `refE` = the max frame energy of `ref` over the last 10 frames (≈320 ms delay window).
  - Track the echo coupling `c`, starting at 1.0. When `refE` > 1e-6 and `micE` < 4·c·refE, update `c ← 0.95c + 0.05·(micE/refE)`.
  - **Pass** the frame unchanged when `refE` ≤ 1e-6 (agent silent) or `micE` > 4·c·refE (the caller is talking over the echo).
  - **Otherwise** multiply the frame by 0.0316 (−30 dB) and set `attenuating = true`.

- [ ] **Step 1: Write the failing tests.**
  - `test_downsampler_length_48k_to_16k`: feeds 48 000 samples in 128-sample blocks; output length is 16 000 ± 1.
  - `test_downsampler_keeps_a_1khz_tone_and_removes_a_7_5khz_tone`: at 48 kHz → 16 kHz, a 1 kHz sine keeps RMS within 10%; a 7.5 kHz sine drops below 0.1× its RMS.
  - `test_float_to_int16_clips`: `floatToInt16([1.5, -2, 0.5])` → `[32767, -32768 or -32767, 16383]`. Assert with ranges.
  - `test_echo_only_is_attenuated_after_warmup`:
    - `ref` is 3 s of noise bursts (speech-like on/off, 300 ms each).
    - `mic` = `ref` delayed by 80 ms, scaled 0.4, plus noise at −50 dB.
    - After the first 1 s, the output energy is ≥ 25 dB below the mic energy.
  - `test_near_end_speech_over_echo_passes`:
    - Same echo as above, plus an independent "caller" signal at the echo's level during 1.5–2.5 s.
    - ≥ 80% of frames in that window are passed unchanged.
  - `test_gate_passes_everything_when_agent_silent`: `ref` is all zeros; the output equals the input.
- [ ] **Step 2: Run them.**
  - Command: `node --test tests/js/`
  - Expected: the new tests FAIL.
- [ ] **Step 3: Implement the exports.**
- [ ] **Step 4: Run them.**
  - Command: `node --test tests/js/`
  - Expected: all pass.
- [ ] **Step 5: Commit** with message "Add browser DSP: downsampling and echo gate".

### Task 9: Capture worklet

**Files:**
- Create: `src/voice_agent/static/js/capture-worklet.js`
- Test: `tests/js/worklet.test.mjs`. Stub the globals `AudioWorkletProcessor`, `registerProcessor` and `sampleRate` before a dynamic `import()`. Drive `process()` with 128-frame blocks.

**Interfaces:**
- Consumes: `Downsampler`, `EchoGate`, `floatToInt16` from `./dsp.js`, through a static `import`.
  - If Safari rejects imports in worklets during Task 13, fall back: `call.js` fetches `dsp.js` and the worklet source, concatenates them with the `import` line stripped, and loads the result from a Blob URL. Don't do this pre-emptively.
- Produces: `registerProcessor('capture', CaptureProcessor)`.
  - **Constructor options:** `processorOptions: { targetRate: 16000, frameSize: 512 }`.
  - **Inputs:** `inputs[0]` is the mic; `inputs[1]` is the echo reference (playback bus). Either may be empty, meaning silence.
  - **Pipeline:** both inputs are downsampled. Each full 512-sample frame goes through the `EchoGate`, then `port.postMessage({ type: 'frame', pcm: ArrayBuffer }, [pcm])`. `pcm` is Int16 little-endian, 1024 bytes.
  - **Levels:** posts `{ type: 'level', mic: number, ref: number }` (RMS, after the gate) at most every 50 ms.
  - **Return:** `process()` always returns `true`.

- [ ] **Step 1: Write the failing tests.**
  - `test_worklet_posts_512_sample_int16_frames`: 1 s of 48 kHz input produces 31 frames of 1024 bytes each.
  - `test_worklet_treats_missing_reference_as_silence`: with `inputs[1]` empty, a mic tone passes unattenuated.
- [ ] **Step 2: Run them.** Command: `node --test tests/js/`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Command: `node --test tests/js/`. Expected: PASS.
- [ ] **Step 5: Commit** with message "Add the microphone capture worklet".

### Task 10: UI state reducer and schedule maths

**Files:**
- Create: `src/voice_agent/static/js/state.js`
- Create: `src/voice_agent/static/js/schedule.js` (pure functions only in this task)
- Test: `tests/js/state.test.mjs`, `tests/js/schedule.test.mjs`

**Interfaces:**
- Produces from `state.js`:
  - `initialState(): State`
  - `reduce(state: State, action: object): State`, which is pure and returns a new object
  - `agentState(state): 'listening'|'thinking'|'speaking'`
  - `HOLDING_LINE = "Let me check that for you."`
- `State` fields:
  - `page`: `'idle'|'connecting'|'in_call'|'ended'|'error'`
  - `error`: `string|null`
  - `turnActive`, `playing`: `bool`
  - `log`: `Array<{kind:'caller'|'holding'|'agent'|'tool'|'error', text, cutOff?:bool, tool?:object}>`
  - `readouts`: `{stt:ms|null, llm:ms|null, stop:ms|null, erle:db|null}`
  - `focus`: `{date,doctor,time}|null`
  - `scheduleDate`: `'YYYY-MM-DD'|null`
  - `bookedNow`: `string[]` of keys `date|doctor|HH:MM`
  - `refetch`: `int`, incremented on `changed`
- Actions:
  - All server events from Tasks 2–4.
  - `{event:'call', phase:'connecting'|'in_call'|'ended'}`
  - `{event:'call', phase:'error', reason:'mic_denied'|'no_mic'|'line_busy'|'connection_lost'|'unreachable'}`
  - `{event:'playback', playing:bool}`
  - `{event:'show_date', date}`
- Rules from the spec:
  - **`agentState`:** speaking if `playing`; else thinking if `turnActive`; else listening.
  - **Agent lines:** an `llm` event equal to `HOLDING_LINE` becomes a `holding` entry; any other becomes `agent`.
  - **`interrupt`:** sets `cutOff:true` on the latest `agent` or `holding` entry and sets `readouts.stop`.
  - **`tool`:**
    - Appends a `tool` entry.
    - Sets `focus`, and `scheduleDate` if `focus.date` is set.
    - If `changed`, increments `refetch`.
    - `confirmed`/`rescheduled` with `focus.time` adds a `bookedNow` key.
  - **Focus clearing:** `turn: done` and every new `tool` event replace or clear `focus`.
  - **`call: connecting`:** clears `log`, `bookedNow` and `readouts`. `call: ended` keeps them.
  - **Error copy** (exact):
    - `mic_denied`: "Microphone access is blocked. Allow it in the address bar, then start the call again."
    - `no_mic`: "No microphone found. Connect one and start the call again."
    - `line_busy`: "Someone else is on a call right now. Try again in a minute."
    - `connection_lost`: "The call dropped. Start it again to reconnect."
    - `unreachable`: "Can't reach the receptionist server. Check it's running, then try again."
- Produces from `schedule.js`:
  - `buildRows(day): string[]`: the union of all doctors' hours in 15-minute steps; `[]` if no one works.
  - `slotState(day, doctorName, time, {focus, bookedNow}): 'off'|'taken'|'free'|'checking'|'new'`
  - `async firstWorkingDay(fetchDay: (iso) => Promise<Day>, startIso: string, maxDays = 7): Promise<Day>`

- Produces from `state.js` (ruling R3: not `schedule.js`):
  - `lineBusyReason(closeCode: number): 'line_busy'|'connection_lost'`, where 1013 → `line_busy`

- [ ] **Step 1: Write the failing tests.**
  - The rules above, one test each.
  - `test_closed_day_has_no_rows`
  - `test_line_busy_close_maps_to_error` (in `tests/js/state.test.mjs`)
  - `test_first_working_day_skips_sunday`
  - `test_slot_states`: off outside hours, taken, checking from focus, new from `bookedNow` (takes priority over taken).
- [ ] **Step 2: Run them.** Command: `node --test tests/js/`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Command: `node --test tests/js/`. Expected: PASS.
- [ ] **Step 5: Commit** with message "Add the page's state reducer and schedule maths".

### Task 11: Page markup and styles

**Files:**
- Replace: `src/voice_agent/static/index.html` (markup only; loads `/static/app.css` and `/static/js/app.js` as a module)
- Create: `src/voice_agent/static/app.css`

**Interfaces:**
- Produces these DOM ids for Task 12:
  - `#callButton`: one button; its text is "Start call" or "End call"
  - `#agentState`: the text state
  - `#timer`
  - `#traceCaller`, `#traceAgent`: canvases
  - `#readoutStt`, `#readoutLlm`, `#readoutStop`; `#readoutErle` stays hidden until M2
  - `#log`: `role="log" aria-live="polite"`
  - `#scheduleDate`, `#schedulePrev`, `#scheduleNext`, `#scheduleGrid`
  - `#resumeAudio`: a hidden "Tap to resume audio" button
- Layout:
  - **Desktop:** a single screen, `height: 100dvh`. Grid: top bar / monitor (lanes plus readouts column) / lower (conversation | schedule). Each lower panel scrolls on its own.
  - **≤ 640 px:**
    - The top bar wraps.
    - The lanes stack, and the readouts sit in one row.
    - `#log` gets `max-height: 40dvh`, and the schedule comes last. The page scrolls.
  - **Visible focus rings.** `prefers-reduced-motion` disables CSS transitions.
- **Idle copy in `#log`:** "Call the front desk and ask about appointments. For example:" followed by the three spec examples, as a list.

- [ ] **Step 1: Build the static page** with the idle state and placeholder content.
- [ ] **Step 2: Check it in the preview.**
  - Take `mcp__t3-code__preview_*` screenshots at 1280×800 and 390×844, served from the dev server.
  - Expected: it matches the mockup's structure, with no horizontal scroll at 390.
- [ ] **Step 3: Commit** with message "New call page layout".

### Task 12: Rendering, traces and wiring (no audio yet)

**Files:**
- Create: `src/voice_agent/static/js/render.js`
  - `renderLog(el, log)`
  - `renderReadouts(state)`
  - `renderState(state)`: the state label reads "Listening", "Thinking", "Receptionist speaking", "Connecting…" or "Call ended"; the button reads "Start call" or "End call"; the `#timer` runs as mm:ss from `in_call` and freezes on `ended`
  - `renderSchedule(el, day, marks)`: uses `schedule.js`; shows "No doctors work on <Weekday>." when `buildRows(day)` is empty
- Create: `src/voice_agent/static/js/traces.js`
  - `class Trace { constructor(canvas, color, { reducedMotion }); push(level: number); markCut(); start(); stop() }`
  - It scrolls right to left over 8 s at device pixel ratio.
  - With reduced motion, it draws a single level bar and a static "cut off" label for 3 s.
- Create: `src/voice_agent/static/js/app.js`
  - Holds the state with `reduce`.
  - Re-renders on change.
  - Fetches `/api/schedule` on load (`firstWorkingDay`), on `scheduleDate` change and on `refetch` change.
  - Day controls dispatch `show_date`.
  - Exposes `window.__voiceAgent = { dispatch }` for preview checks.

**Interfaces:**
- Consumes: Tasks 10 and 11.
- Produces: `dispatch(action)`. Task 13 calls it for every server event and call-lifecycle change, and calls `traces.caller.push(level)` / `traces.agent.push(level)` for levels.

- [ ] **Step 1: Implement.**
- [ ] **Step 2: Preview-check with scripted events.**
  - In the preview, `preview_evaluate` a sequence of `__voiceAgent.dispatch(...)`: connecting, in_call, stt, turn thinking, holding line, tool (`check_availability` focusing Mon 10:15), tool (`book_appointment` confirmed Mon 10:00, changed), llm reply, timing ×2, interrupt, turn done, ended.
  - Screenshot at 1280 and 390. Expected:
    - The log shows each entry kind.
    - The schedule is on Monday, with 10:00 green and the amber outline gone after `turn: done`.
    - The readouts are filled in.
    - The "cut off" tag is on the reply.
  - Then dispatch `show_date` for a Sunday. Expected: "No doctors work on Sunday."
- [ ] **Step 3: Commit** with message "Render the conversation, readouts, schedule and traces".

### Task 13: Call lifecycle and audio graph

**Files:**
- Create: `src/voice_agent/static/js/call.js`
- Modify: `src/voice_agent/static/js/app.js` (wire `#callButton`)

**Interfaces:**
- Consumes: the worklet (Task 9) and `dispatch` (Task 12).
- Produces: `class Call { constructor({ dispatch, onLevels: ({caller, agent}) => void }); async start(); async end(reason?: string) }`.

**`start()`**, which must run synchronously inside the click handler up to the first `await` on `getUserMedia`:
1. Create an `AudioContext()` at the native rate.
2. Create the `<audio>` element. Call `ctx.resume()` and `audio.play()`.
3. Call `getUserMedia({audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}})`.
4. Call `addModule('/static/js/capture-worklet.js')`.
5. Build the graph:
   - mic → worklet input 0.
   - The playback bus is `GainNode → AnalyserNode → MediaStreamAudioDestinationNode`; its stream is the `<audio>.srcObject`.
   - The bus also connects to worklet input 1.
   - The worklet goes to no output. Connect it through a zero-gain node to `ctx.destination` only if a browser needs that to keep it running.
6. Open the WebSocket to `/media-stream`. Send `{"event":"start"}`, then forward each worklet frame as `{"event":"media","media":{"payload":base64}}`.

**While in a call:**
- **`media` events:** play them as `createBuffer(1, n, 16000)` sources into the bus, tracking every source.
- **Playback state:** dispatch `playback` true/false as the first source starts and the last one ends.
- **`clear`:** stop all sources and `markCut()` the agent trace.
- **Other server events:** `dispatch` them unchanged.
- **Levels:** the worklet's `level` messages drive the caller trace. The bus analyser (RMS per animation frame) drives the agent trace.

**`end()` and error handling:**
- **`end()`:** stops all tracks, disconnects nodes, closes the context, pauses the `<audio>` element and clears its `srcObject`, and closes the socket.
- **Socket closes:**
  - Close code 1013 dispatches the `line_busy` error.
  - Any other unexpected close dispatches `connection_lost`, then `end()`.
- **`getUserMedia` errors:**
  - `NotAllowedError` → `mic_denied`
  - `NotFoundError` → `no_mic`
- **WebSocket `error` before `open`** → `unreachable`.
- **iOS:** on `ctx.onstatechange` to `suspended`/`interrupted` while in a call, show `#resumeAudio`. Tapping it calls `ctx.resume()` and `audio.play()`.

- [ ] **Step 1: Implement.**
- [ ] **Step 2: Run the end-to-end script.**
  - Start the server (Task 6 instructions), then run `uv run python scripts/synthetic_call.py --port 8799`.
  - Expected: exit 0. The server side is unchanged by this task; this guards against regressions.
- [ ] **Step 3: Check the page in the preview** with no mic permission. Expected: the `mic_denied` or `no_mic` copy appears in `#log` and no `alert()` fires.
- [ ] **Step 4: User check on real devices.** Ask the user to:
  - (a) make a call in Thorium on laptop speakers: ask a question, then talk over the answer.
  - (b) do the same in Firefox.
  - (c) do the same on an iPhone in Safari over the LAN (`--host 0.0.0.0`). iOS needs HTTPS for the mic, so use `uvicorn --ssl-keyfile/--ssl-certfile` with a local certificate, or a tunnel the user chooses.
  - Pass means:
    - the agent never cuts itself off
    - barge-in works
    - hanging up turns off the mic indicator
  - Record the results in the commit message.
- [ ] **Step 5: Commit** with message "Wire up calls: capture worklet, playback bus, echo gate".

### Task 14: Milestone 1 wrap-up

**Files:**
- Modify: `README.md`. Describe the new page, `node --test tests/js/`, `scripts/synthetic_call.py`, and the iOS HTTPS note. Fix the stale free-model name while there.

- [ ] **Step 1: Run every test.**
  - Commands: `uv run pytest -q && node --test tests/js/`
  - Expected: all pass.
- [ ] **Step 2: Commit** with message "Document the new call page".

---

## Milestone 2: our own echo canceller

### Task 15: FFT, delay estimator and echo canceller

**Files:**
- Modify: `src/voice_agent/static/js/dsp.js`
- Test: `tests/js/aec.test.mjs`

**Interfaces:**
- Produces:
  - `fft(re: Float64Array, im: Float64Array, inverse = false): void`: in place, radix-2.
  - `class DelayEstimator { constructor({ sampleRate = 16000, maxDelayMs = 500 }); push(mic, ref); get delaySamples(): number }`
  - `class EchoCanceller { constructor({ sampleRate = 16000, frameSize = 256, tailMs = 250 }); process(mic: Float32Array, ref: Float32Array): Float32Array; get erleDb(): number | null; reset() }`
- **`DelayEstimator`:** cross-correlation of 10 ms energy envelopes over the last 2 s, re-estimated every 500 ms, with a median of the last 3 estimates.
- **`EchoCanceller` algorithm** (the tests don't determine it), a partitioned-block frequency-domain NLMS (overlap-save, Speex MDF style):
  - Block N = 256, FFT 512. Partitions P = ceil(tailMs·sr/1000 / N), which is 16 at 250 ms.
  - Per-bin step μ = 0.5 / (smoothed reference power + ε), with constrained (gradient-windowed) updates.
  - The reference is pre-delayed by `DelayEstimator.delaySamples − 32 ms` (clamped ≥ 0), so the tail covers the true path.
  - **Double-talk:** freeze adaptation when the error energy exceeds 2× the estimated echo energy, Geigel-style on block energies.
  - **Residual-echo suppression:** a per-bin Wiener-like gain `max(0.1, 1 − β·|Ŷ|²/|E|²)` with β = 1.5, then smoothing.
  - **`erleDb`:** `10·log10(micEnergy / outEnergy)`, smoothed over 1 s. It's updated only while the ref is active and double-talk is not detected; otherwise it keeps the last value, and it's `null` before the first update.

- [ ] **Step 1: Write the failing tests.**
  - `test_fft_roundtrip_and_impulse`: an impulse gives a flat spectrum; forward then inverse returns the input within 1e-9.
  - `test_delay_estimator_finds_120ms`: the estimate is within ±10 ms of 120 ms.
  - `test_aec_converges_on_a_synthetic_room`:
    - `ref` is 6 s of speech-like noise.
    - `mic` = `ref` convolved with a decaying random impulse response (RT ~150 ms), delayed 60 ms, plus −50 dB noise.
    - After 2 s, `erleDb > 20`.
  - `test_aec_preserves_near_end_speech`:
    - A near-end signal is added during 3–4 s.
    - The correlation between the output and the near-end signal in that window is > 0.9.
    - The output energy there is within 3 dB of the near-end energy.
  - `test_aec_handles_bluetooth_delay`: same as convergence, but with a 300 ms delay; `erleDb > 18`.
  - `test_aec_is_fast_enough`: processing 10 s of audio takes < 2 s in Node, which is ≥ 5× real time.
- [ ] **Step 2: Run them.** Command: `node --test tests/js/`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Command: `node --test tests/js/`. Expected: PASS.
- [ ] **Step 5: Commit** with message "Add a frequency-domain echo canceller".

### Task 16: Echo canceller in the worklet, switch and readout

**Files:**
- Modify: `src/voice_agent/static/js/capture-worklet.js`
  - New mode message `{type:'mode', aec:'ours'|'browser'}`.
  - In `ours` mode: downsampled mic and ref go into `EchoCanceller` in 256-sample blocks, then into the gate as a residual fallback, then into frames.
  - In `browser` mode: the M1 path.
  - Posts `{type:'erle', db}` at most every 250 ms in `ours` mode.
- Modify: `src/voice_agent/static/js/call.js`
  - `setAecMode(mode)`: sends the mode to the worklet, then `track.applyConstraints({echoCancellation: mode === 'browser'})`.
  - If `applyConstraints` rejects, re-acquire the mic with `getUserMedia` and reconnect it to the worklet.
  - The default mode is `ours`.
- Modify: `state.js`. Add an `{event:'erle', db}` action that sets `readouts.erle`.
- Modify: `index.html`, `render.js`, `app.css`.
  - Show `#readoutErle` ("— dB echo removed" when null).
  - Add a switch `#aecToggle`, a real `<button aria-pressed>`, labelled "Our echo canceller" / "Browser's echo canceller".
- Test: `tests/js/worklet.test.mjs` and `tests/js/state.test.mjs`
  - `test_worklet_ours_mode_reduces_echo`: synthetic echo on input 0, matching ref on input 1; after 2 s, frame energy ≥ 18 dB below the mic.
  - `test_worklet_posts_erle_in_ours_mode_only`
  - `test_erle_action_sets_readout`

- [ ] **Step 1: Write the failing tests.**
- [ ] **Step 2: Run them.** Command: `node --test tests/js/`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all tests.**
  - Commands: `node --test tests/js/ && uv run pytest -q`
  - Expected: PASS.
- [ ] **Step 5: User check.** On laptop speakers in Thorium with "Our echo canceller" on, the user confirms:
  - (a) the agent never cuts itself off
  - (b) talking over it interrupts it
  - (c) the readout shows a value while the agent talks
  - (d) the switch changes behaviour audibly
  - (e) the stt events while talking over the agent read correctly

  Also repeat on the iPhone. Tune μ, β and the double-talk threshold if needed, and record the final values in the commit message.
- [ ] **Step 6: Commit** with message "Use our own echo canceller in calls, with a readout and switch".
