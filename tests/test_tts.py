"""Speech synthesis tells the rest of the pipeline while it is using the CPU."""
import asyncio
import threading

import numpy as np
import pytest

from voice_agent.core.queue_manager import queues
from voice_agent.services.local.tts import TTSService


def make_tts(generate) -> TTSService:
    """A TTSService without Kokoro: `generate` stands in for the synthesis."""
    service = TTSService.__new__(TTSService)
    super(TTSService, service).__init__(name="TTS")
    service.input_queue = asyncio.Queue()
    service.output_queue = asyncio.Queue()
    service._generate = generate
    service.is_running = True
    return service


@pytest.fixture(autouse=True)
def fresh_signal(monkeypatch):
    monkeypatch.setattr(queues, "tts_synthesizing", 0)


async def test_synthesizing_is_set_during_synthesis_and_cleared_after():
    seen = []
    release = threading.Event()

    def generate(text):
        seen.append(queues.tts_synthesizing)
        release.wait(5)
        return np.zeros(10, dtype=np.float32), 24000

    service = make_tts(generate)
    task = asyncio.create_task(service.process())
    await service.input_queue.put("Hello there.")
    while not seen:
        await asyncio.sleep(0.005)
    assert queues.tts_synthesizing == 1
    release.set()
    await asyncio.wait_for(service.output_queue.get(), 1.0)
    assert seen == [1]
    assert queues.tts_synthesizing == 0
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_synthesizing_is_cleared_when_synthesis_raises():
    def generate(text):
        raise RuntimeError("synthesis broke")

    service = make_tts(generate)
    await service.input_queue.put("Hello there.")
    with pytest.raises(RuntimeError):
        await asyncio.wait_for(service.process(), 1.0)
    assert queues.tts_synthesizing == 0
