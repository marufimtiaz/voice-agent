"""The final transcript always goes before live previews: a final waits at most for
the one partial pass already running, and no new partial starts while it waits."""
import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

from voice_agent.config import settings
from voice_agent.core.queue_manager import AudioChunk, queues
from voice_agent.services.local.stt import STTService
from voice_agent.services.local.whisper_gate import WhisperGate

RATE = settings.SAMPLE_RATE


def speech(utterance: int, call_id: int | None = None) -> AudioChunk:
    return AudioChunk(data=np.full(RATE, 0.5, dtype=np.float32), sample_rate=RATE,
                      call_id=queues.call_id if call_id is None else call_id,
                      utterance=utterance)


async def test_final_waits_for_a_running_partial_then_goes_first():
    gate = WhisperGate()
    order = []
    release_partial = asyncio.Event()

    async def first_partial():
        async with gate.partial():
            order.append("partial 1 start")
            await release_partial.wait()
            order.append("partial 1 end")

    async def final():
        async with gate.final():
            order.append("final")

    async def second_partial():
        while not gate.partial_may_start():
            await asyncio.sleep(0)
        async with gate.partial():
            order.append("partial 2")

    running = asyncio.create_task(first_partial())
    await asyncio.sleep(0)
    assert order == ["partial 1 start"]

    waiting_final = asyncio.create_task(final())
    await asyncio.sleep(0)
    assert not gate.partial_may_start()  # the final is waiting
    late_partial = asyncio.create_task(second_partial())
    await asyncio.sleep(0)
    assert not gate.partial_may_start()

    release_partial.set()
    await asyncio.wait_for(asyncio.gather(running, waiting_final, late_partial), 1)

    assert order == ["partial 1 start", "partial 1 end", "final", "partial 2"]
    assert gate.partial_may_start()


async def test_a_final_in_the_transcribe_queue_blocks_partials():
    gate = WhisperGate()
    assert gate.partial_may_start()

    await queues.transcribe.put(speech(utterance=1))

    assert not gate.partial_may_start()


async def test_partials_wait_while_a_final_runs():
    gate = WhisperGate()
    async with gate.final():
        assert not gate.partial_may_start()
    assert gate.partial_may_start()


# --- STT ------------------------------------------------------------------------

class FakeWhisper:
    def __init__(self, text: str):
        self.text = text

    def transcribe(self, audio, **kwargs):
        return [SimpleNamespace(text=self.text)] if self.text else [], None


@pytest.fixture
def run_stt():
    tasks = []
    heard = []

    def start(text: str, gate: WhisperGate | None = None) -> STTService:
        async def to_ui(text, utterance):
            heard.append((text, utterance))
            queues.emit({"event": "stt", "text": text, "utterance": utterance})

        service = STTService(queues.transcribe, queues.llm_input, ui_callback=to_ui,
                             model=FakeWhisper(text), gate=gate)
        tasks.append(asyncio.create_task(service.start()))
        return service

    start.heard = heard
    yield start
    for task in tasks:
        task.cancel()


def ui_events() -> list[dict]:
    return [queues.ui_events.get_nowait() for _ in range(queues.ui_events.qsize())]


async def test_stt_event_carries_the_utterance(run_stt):
    run_stt("my name is Jane Doe", gate=WhisperGate())
    await queues.transcribe.put(speech(utterance=7))
    await asyncio.wait_for(queues.transcribe.join(), 1)

    assert queues.llm_input.get_nowait() == "my name is Jane Doe"
    stt = [e for e in ui_events() if e["event"] == "stt"]
    assert stt == [{"event": "stt", "text": "my name is Jane Doe", "utterance": 7}]


async def test_empty_final_sends_done(run_stt):
    run_stt("")
    await queues.transcribe.put(speech(utterance=7))
    await asyncio.wait_for(queues.transcribe.join(), 1)

    assert ui_events() == [{"event": "partial", "utterance": 7, "done": True}]
    assert queues.llm_input.empty()
    assert run_stt.heard == []


async def test_stale_final_sends_nothing(run_stt):
    run_stt("my name is Jane Doe")
    await queues.transcribe.put(speech(utterance=7, call_id=queues.call_id - 1))
    await asyncio.wait_for(queues.transcribe.join(), 1)

    assert ui_events() == []
    assert queues.llm_input.empty()


async def test_stale_empty_final_sends_no_done(run_stt):
    """The call ended while Whisper heard nothing: the new call's page never had that draft."""
    service = run_stt("")

    def hears_nothing_after_hang_up(audio, **kwargs):
        queues.call_id += 1  # the caller hangs up mid-transcription
        return [], None

    service.model.transcribe = hears_nothing_after_hang_up
    await queues.transcribe.put(speech(utterance=7))
    await asyncio.wait_for(queues.transcribe.join(), 1)

    assert ui_events() == []
