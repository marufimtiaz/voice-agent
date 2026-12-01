"""The live transcript: Whisper passes over the utterance so far, shown as settled
words plus a tail that may still change."""
import asyncio
import logging
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from voice_agent.config import settings
from voice_agent.core.queue_manager import AudioChunk, Snapshot, UtteranceEnd, queues
from voice_agent.services.local.partial_stt import PartialSTTService
from voice_agent.services.local.whisper_gate import WhisperGate

RATE = settings.SAMPLE_RATE


class FakeWhisper:
    """Returns scripted hypotheses, one per pass; can take its time or wait to be released."""

    def __init__(self, *hypotheses: str, seconds: float = 0.0):
        self.hypotheses = list(hypotheses)
        self.seconds = seconds
        self.delays: list[float] = []  # per-pass durations, used before `seconds`
        self.hold: threading.Event | None = None  # set to make passes wait for release
        self.started = threading.Event()
        self.passes: list[np.ndarray] = []
        self.starts: list[float] = []
        self.kwargs: list[dict] = []
        self.decoded_on: list[threading.Thread] = []

    def transcribe(self, audio, **kwargs):
        self.starts.append(time.monotonic())
        self.passes.append(audio)
        self.kwargs.append(kwargs)
        self.started.set()
        if self.hold is not None:
            self.hold.wait(5)
        delay = self.delays.pop(0) if self.delays else self.seconds
        if delay:
            time.sleep(delay)
        text = self.hypotheses.pop(0) if self.hypotheses else ""

        def segments():  # faster-whisper decodes while the segments are iterated
            self.decoded_on.append(threading.current_thread())
            if text:
                yield SimpleNamespace(text=" " + text)

        return segments(), None

    async def wait_started(self):
        while not self.started.is_set():
            await asyncio.sleep(0.005)
        self.started.clear()


@pytest.fixture(autouse=True)
def quick_interval(monkeypatch):
    monkeypatch.setattr(settings, "PARTIAL_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(queues, "call_id", queues.call_id)  # restored after the test


@pytest.fixture
async def run_partials():
    tasks = []
    models = []

    def start(model: FakeWhisper, gate: WhisperGate | None = None) -> PartialSTTService:
        service = PartialSTTService(model=model, gate=gate or WhisperGate())
        models.append(model)
        tasks.append(asyncio.create_task(service.start()))
        return service

    yield start
    for model in models:
        if model.hold is not None:
            model.hold.set()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await asyncio.sleep(0.05)  # let any pass still in the executor finish


def snapshot(utterance: int = 1, seconds: float = 1.0, call_id: int | None = None) -> Snapshot:
    return Snapshot(audio=np.full(int(seconds * RATE), 0.1, dtype=np.float32),
                    call_id=queues.call_id if call_id is None else call_id,
                    utterance=utterance)


def ui_events() -> list[dict]:
    return [queues.ui_events.get_nowait() for _ in range(queues.ui_events.qsize())]


async def next_event(timeout: float = 1.0) -> dict:
    return await asyncio.wait_for(queues.ui_events.get(), timeout)


async def test_emits_settled_and_tail_per_snapshot(run_partials):
    model = FakeWhisper("I'd like to", "I'd like to see", "I'd like to see Dr. Smith")
    run_partials(model)

    events = []
    for seconds in (1.0, 1.5, 2.0):
        queues.partial_audio.put(snapshot(seconds=seconds))
        events.append(await next_event())

    assert events == [
        {"event": "partial", "utterance": 1, "settled": "", "tail": "I'd like to"},
        {"event": "partial", "utterance": 1, "settled": "I'd like to", "tail": "see"},
        {"event": "partial", "utterance": 1, "settled": "I'd like to see", "tail": "Dr. Smith"},
    ]
    assert model.kwargs[0] == {"beam_size": 1, "language": "en", "vad_filter": False}
    # The lazy decode happens in the executor, not on the event loop.
    assert threading.main_thread() not in model.decoded_on


async def test_only_the_latest_snapshot_is_transcribed(run_partials):
    model = FakeWhisper("one", "one two")
    model.hold = threading.Event()
    run_partials(model)

    queues.partial_audio.put(snapshot(seconds=0.5))
    await model.wait_started()
    for seconds in (1.0, 1.5, 2.0):  # all while the first pass runs
        queues.partial_audio.put(snapshot(seconds=seconds))
    model.hold.set()

    await next_event()
    await next_event()
    await asyncio.sleep(0.1)
    assert [len(audio) / RATE for audio in model.passes] == [0.5, 2.0]


async def test_waits_for_the_final(run_partials):
    model = FakeWhisper("hello there")
    gate = WhisperGate()
    run_partials(model, gate)

    async with gate.final():
        queues.partial_audio.put(snapshot())
        await asyncio.sleep(0.15)
        assert model.passes == []

    assert await next_event() == {"event": "partial", "utterance": 1,
                                  "settled": "", "tail": "hello there"}


async def test_waits_for_a_final_still_in_the_transcribe_queue(run_partials):
    model = FakeWhisper("hello there")
    run_partials(model)

    await queues.transcribe.put(AudioChunk(data=np.zeros(RATE, dtype=np.float32),
                                           sample_rate=RATE, call_id=queues.call_id,
                                           utterance=1))
    queues.partial_audio.put(snapshot(utterance=2))
    await asyncio.sleep(0.15)
    assert model.passes == []

    queues.transcribe.get_nowait()  # the final STT picks it up and is done
    assert (await next_event())["tail"] == "hello there"


async def test_results_after_the_utterance_ended_are_dropped(run_partials):
    model = FakeWhisper("my name is")
    model.hold = threading.Event()
    run_partials(model)

    queues.partial_audio.put(snapshot(utterance=1))
    await model.wait_started()
    queues.utterance_ends.put_nowait(UtteranceEnd(call_id=queues.call_id, utterance=1, final=True))
    await asyncio.sleep(0.05)
    model.hold.set()
    await asyncio.sleep(0.1)

    assert ui_events() == []


async def test_new_utterance_resets_agreement(run_partials):
    model = FakeWhisper("book me in", "book me in", "cancel it")
    run_partials(model)

    queues.partial_audio.put(snapshot(utterance=1))
    await next_event()
    queues.partial_audio.put(snapshot(utterance=1, seconds=1.5))
    assert (await next_event())["settled"] == "book me in"

    queues.partial_audio.put(snapshot(utterance=2))
    assert await next_event() == {"event": "partial", "utterance": 2,
                                  "settled": "", "tail": "cancel it"}


async def test_stale_call_snapshots_are_dropped(run_partials):
    model = FakeWhisper("my name is Jane Doe")
    run_partials(model)

    queues.partial_audio.put(snapshot(call_id=queues.call_id - 1))
    await asyncio.sleep(0.1)

    assert model.passes == []
    assert ui_events() == []


async def test_result_finished_after_the_next_call_connected_is_dropped(run_partials):
    model = FakeWhisper("my name is Jane Doe")
    model.hold = threading.Event()
    run_partials(model)

    queues.partial_audio.put(snapshot())
    await model.wait_started()  # Whisper is now working on caller A's words

    queues.clear_all_queues()  # caller B connects (as handle_connection does)
    queues.generation += 1
    queues.call_id += 1
    model.hold.set()
    await asyncio.sleep(0.1)

    assert queues.ui_events.empty()


async def run_pass_and_wait(model: FakeWhisper, passes_before: int, seconds: float):
    """Offer a snapshot, wait for its pass to start, then for it to finish."""
    queues.partial_audio.put(snapshot(seconds=seconds))
    for _ in range(400):
        if len(model.passes) > passes_before:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.75)


# Over PARTIAL_MAX_RUN_SECONDS (0.55 s). Tests using it raise the hard limit
# (see `wide_hard_limit`) so CI overhead cannot trip it.
SLOW = 0.57


@pytest.fixture
def wide_hard_limit(monkeypatch):
    monkeypatch.setattr(PartialSTTService, "PARTIAL_HARD_LIMIT_SECONDS", 1.0)


def warnings_logged(caplog) -> list:
    return [r for r in caplog.records
            if r.name == "PartialSTT" and r.levelno == logging.WARNING]


async def test_a_single_slow_pass_keeps_previews_on(run_partials, caplog, wide_hard_limit):
    # One spike (say, TTS synthesis hogging the CPU) must not end previews.
    caplog.set_level(logging.DEBUG)
    model = FakeWhisper("one", "slow", "one two", "one two three")
    model.delays = [0.0, SLOW, 0.0, 0.0]
    run_partials(model)

    for n, seconds in enumerate((1.0, 1.5, 2.0, 2.5)):
        await run_pass_and_wait(model, n, seconds)

    assert len(model.passes) == 4
    # The slow pass's result is dropped as probably stale; the others are shown.
    assert len(ui_events()) == 3
    assert warnings_logged(caplog) == []


async def test_two_slow_passes_in_three_turn_previews_off(run_partials, caplog, wide_hard_limit):
    caplog.set_level(logging.DEBUG)
    model = FakeWhisper("one", "slow", "slow too", "later", "again")
    model.delays = [0.0, SLOW, SLOW, 0.0, 0.0]
    run_partials(model)

    for n, seconds in enumerate((1.0, 1.5, 2.0)):
        await run_pass_and_wait(model, n, seconds)
    assert len(ui_events()) == 1  # only the first, fast pass
    for seconds in (2.5, 3.0):
        queues.partial_audio.put(snapshot(seconds=seconds))
        await asyncio.sleep(0.2)

    assert ui_events() == []
    assert len(model.passes) == 3
    assert len(warnings_logged(caplog)) == 1

    queues.call_id += 1  # the next call: previews are back on, warning allowed again
    queues.partial_audio.put(snapshot(utterance=5))
    event = await next_event(2.0)
    assert event["utterance"] == 5 and event["event"] == "partial"


async def test_slow_fast_slow_turns_previews_off(run_partials, caplog, wide_hard_limit):
    # The window is the last 3 passes, not 2 in a row: a fast pass between two slow
    # ones does not save previews.
    caplog.set_level(logging.DEBUG)
    model = FakeWhisper("slow", "one two", "slow too", "later")
    model.delays = [SLOW, 0.0, SLOW, 0.0]
    run_partials(model)

    for n, seconds in enumerate((1.0, 1.5, 2.0)):
        await run_pass_and_wait(model, n, seconds)
    assert len(ui_events()) == 1  # only the fast pass
    queues.partial_audio.put(snapshot(seconds=2.5))
    await asyncio.sleep(0.3)

    assert ui_events() == []
    assert len(model.passes) == 3
    assert len(warnings_logged(caplog)) == 1


async def test_the_slow_window_resets_per_call(run_partials, caplog, wide_hard_limit):
    caplog.set_level(logging.DEBUG)
    model = FakeWhisper("a", "b", "c", "d")
    model.delays = [SLOW, SLOW, SLOW, SLOW]
    service = run_partials(model)

    for n, seconds in enumerate((1.0, 1.5)):
        await run_pass_and_wait(model, n, seconds)
    assert service.off
    assert len(warnings_logged(caplog)) == 1

    queues.call_id += 1  # the next call starts with an empty window
    queues.partial_audio.put(snapshot(utterance=5))
    await run_pass_and_wait(model, 2, 1.0)
    assert len(model.passes) == 3
    assert ui_events() == []          # the slow pass is not shown
    assert not service.off            # one slow pass in this call: still on
    assert len(warnings_logged(caplog)) == 1

    await run_pass_and_wait(model, 3, 1.5)
    assert len(model.passes) == 4
    assert service.off                # a second slow pass in this call: off
    assert len(warnings_logged(caplog)) == 2


async def test_a_pass_at_the_hard_limit_turns_previews_off_at_once(run_partials, caplog):
    # A pass as long as the end-of-turn silence could have held the gate when the
    # final wanted it; one is enough.
    caplog.set_level(logging.DEBUG)
    model = FakeWhisper("one", "slow", "later", "again")
    model.delays = [0.0, 0.62, 0.0, 0.0]  # over the ~0.576 s hard limit
    run_partials(model)

    for n, seconds in enumerate((1.0, 1.5)):
        await run_pass_and_wait(model, n, seconds)
    assert len(ui_events()) == 1  # only the first, fast pass
    for seconds in (2.0, 2.5):
        queues.partial_audio.put(snapshot(seconds=seconds))
        await asyncio.sleep(0.3)

    assert ui_events() == []
    assert len(model.passes) == 2
    assert len(warnings_logged(caplog)) == 1


def test_the_hard_limit_is_the_vads_real_end_of_turn_budget():
    from voice_agent.config import settings
    from voice_agent.services.vad import VADService
    window = VADService.window_size_samples() / settings.SAMPLE_RATE
    windows = VADService.max_silence_windows_for(VADService.SILENCE_THRESHOLD_SECONDS)
    assert PartialSTTService.PARTIAL_HARD_LIMIT_SECONDS == pytest.approx(windows * window)
    assert PartialSTTService.PARTIAL_HARD_LIMIT_SECONDS <= VADService.SILENCE_THRESHOLD_SECONDS
    assert PartialSTTService.PARTIAL_MAX_RUN_SECONDS < PartialSTTService.PARTIAL_HARD_LIMIT_SECONDS


async def test_no_pass_starts_while_tts_is_synthesizing(run_partials, monkeypatch):
    # Synthesis saturates the CPU, so a pass started now could run long and hold
    # the gate when the final needs it. Wait; the latest snapshot still wins.
    monkeypatch.setattr(queues, "tts_synthesizing", 1)
    model = FakeWhisper("one two")
    run_partials(model)

    queues.partial_audio.put(snapshot(seconds=1.0))
    await asyncio.sleep(0.15)
    queues.partial_audio.put(snapshot(seconds=1.5))
    await asyncio.sleep(0.15)
    assert model.passes == []

    queues.tts_synthesizing = 0
    assert (await next_event())["tail"] == "one two"
    assert [len(audio) / RATE for audio in model.passes] == [1.5]


async def test_pass_under_the_limit_keeps_partials_on(run_partials, caplog):
    caplog.set_level(logging.DEBUG)
    model = FakeWhisper("one", "one two", "one two three", seconds=0.45)
    run_partials(model)

    queues.partial_audio.put(snapshot(seconds=1.0))
    first = await next_event()
    assert first["event"] == "partial"
    queues.partial_audio.put(snapshot(seconds=2.0))
    await next_event()
    assert warnings_logged(caplog) == []


async def test_gap_between_passes_is_at_least_twice_the_recent_pass_time(run_partials, monkeypatch):
    monkeypatch.setattr(settings, "PARTIAL_INTERVAL_SECONDS", 0.1)
    model = FakeWhisper(*["more words"] * 10, seconds=0.3)
    run_partials(model)

    deadline = time.monotonic() + 2.0
    seconds = 0.5
    while time.monotonic() < deadline:
        queues.partial_audio.put(snapshot(seconds=seconds))
        seconds += 0.1
        await asyncio.sleep(0.05)

    assert len(model.starts) >= 2
    gaps = [b - a for a, b in zip(model.starts, model.starts[1:])]
    assert min(gaps) >= 0.6


async def test_a_clear_drops_a_snapshot_held_behind_the_gap(run_partials, monkeypatch):
    # Trailing silence clears the slot; a snapshot the service already took and is
    # holding until the gap is over must not start a pass in that silence either.
    monkeypatch.setattr(settings, "PARTIAL_INTERVAL_SECONDS", 0.3)
    model = FakeWhisper("one", "one two", "one two three")
    run_partials(model)

    queues.partial_audio.put(snapshot(seconds=1.0))
    await next_event()
    queues.partial_audio.put(snapshot(seconds=1.5))  # held: the gap is not over
    await asyncio.sleep(0.05)
    assert len(model.passes) == 1

    queues.partial_audio.clear()  # the caller has gone quiet
    await asyncio.sleep(0.4)  # well past the gap

    assert len(model.passes) == 1
    assert ui_events() == []

    queues.partial_audio.put(snapshot(utterance=2))  # the caller speaks again
    assert (await next_event())["utterance"] == 2


async def test_a_clear_while_waiting_for_the_final_drops_the_snapshot(run_partials):
    model = FakeWhisper("hello there")
    gate = WhisperGate()
    run_partials(model, gate)

    async with gate.final():
        queues.partial_audio.put(snapshot())
        await asyncio.sleep(0.05)
        queues.partial_audio.clear()
        await asyncio.sleep(0.05)

    await asyncio.sleep(0.15)
    assert model.passes == []


async def test_utterance_end_without_final_emits_done(run_partials):
    run_partials(FakeWhisper())

    queues.utterance_ends.put_nowait(UtteranceEnd(call_id=queues.call_id, utterance=3, final=False))

    assert await next_event() == {"event": "partial", "utterance": 3, "done": True}


async def test_utterance_end_from_an_ended_call_emits_nothing(run_partials):
    run_partials(FakeWhisper())

    queues.utterance_ends.put_nowait(UtteranceEnd(call_id=queues.call_id - 1, utterance=3, final=False))
    await asyncio.sleep(0.05)

    assert ui_events() == []


async def test_empty_hypothesis_is_not_emitted(run_partials):
    model = FakeWhisper("", "hello")
    run_partials(model)

    queues.partial_audio.put(snapshot())
    await model.wait_started()
    await asyncio.sleep(0.05)
    assert ui_events() == []

    queues.partial_audio.put(snapshot(seconds=1.5))
    assert (await next_event())["tail"] == "hello"


async def test_hypotheses_stay_out_of_logs_above_debug(run_partials, caplog):
    caplog.set_level(logging.DEBUG)
    run_partials(FakeWhisper("my name is Jane Doe"))

    queues.partial_audio.put(snapshot())
    await next_event()

    loud = "\n".join(r.getMessage() for r in caplog.records if r.levelno > logging.DEBUG)
    assert "Jane" not in loud
