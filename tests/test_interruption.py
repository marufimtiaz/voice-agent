"""Barge-in: the caller talking over the agent stops its audio quickly, in the
browser too, without throwing away the reply to what the caller just said."""
import asyncio
import base64
import dataclasses
import json
import time
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from fastapi import WebSocketDisconnect

from voice_agent.api.websocket import ConnectionManager
from voice_agent.config import settings
from voice_agent.core.queue_manager import AudioChunk, queues
from voice_agent.services.llm_base import BaseLLMService
from voice_agent.services.vad import VADService

RATE = settings.SAMPLE_RATE


@pytest.fixture(autouse=True)
def fresh_queues():
    """New queues per test: asyncio queues stick to the event loop that first used them."""
    for f in dataclasses.fields(queues):
        if f.type is asyncio.Queue:
            setattr(queues, f.name, asyncio.Queue())
    queues.speaking_until = 0.0
    queues.on_interrupt = None
    yield
    queues.speaking_until = 0.0
    queues.on_interrupt = None


# --- A fake browser on the other end of the WebSocket -----------------------

class FakeBrowser:
    def __init__(self):
        self.client_state = SimpleNamespace(name="CONNECTED")
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.events: list = []  # (monotonic time, message dict)

    async def accept(self):
        pass

    async def close(self, code=1000, reason=""):
        self.client_state = SimpleNamespace(name="DISCONNECTED")

    async def receive_text(self):
        message = await self.incoming.get()
        if message is None:
            raise WebSocketDisconnect()
        return message

    async def send_text(self, text):
        self.events.append((time.monotonic(), json.loads(text)))

    async def send_json(self, data):
        self.events.append((time.monotonic(), data))

    def audio_seconds(self) -> float:
        samples = sum(
            len(base64.b64decode(m["media"]["payload"])) // 2
            for _, m in self.events if m["event"] == "media"
        )
        return samples / RATE

    def clears(self) -> int:
        return sum(1 for _, m in self.events if m["event"] == "clear")


@pytest.fixture
async def call():
    browser = FakeBrowser()
    manager = ConnectionManager()
    task = asyncio.create_task(manager.handle_connection(browser))
    await asyncio.sleep(0.01)
    yield browser
    await browser.incoming.put(None)
    await asyncio.wait_for(task, 2)
    await manager.shutdown()


def tone(seconds: float, generation=None) -> AudioChunk:
    return AudioChunk(
        data=np.full(int(seconds * RATE), 0.1, dtype=np.float32),
        sample_rate=RATE,
        generation=queues.generation if generation is None else generation,
    )


# --- Sending agent audio ------------------------------------------------------

async def test_agent_audio_is_sent_in_real_time_not_all_at_once(call):
    await queues.audio_output.put(tone(3.0))

    await asyncio.sleep(0.5)

    # Only a small lead over what has actually played may be buffered in the browser.
    assert 0.3 < call.audio_seconds() < 0.5 + ConnectionManager.PLAYBACK_LEAD_SECONDS + 0.25
    assert queues.is_agent_speaking


async def test_agent_counts_as_speaking_until_the_browser_finishes_playing(call):
    await queues.audio_output.put(tone(0.6))
    await asyncio.sleep(0.3)
    assert queues.is_agent_speaking

    await asyncio.sleep(0.5)
    assert not queues.is_agent_speaking


async def test_interrupt_stops_agent_audio_and_clears_the_browser(call):
    await queues.audio_output.put(tone(3.0))
    await queues.audio_output.put(tone(3.0))
    await asyncio.sleep(0.3)

    await queues.interrupt()
    sent_at_interrupt = call.audio_seconds()
    await asyncio.sleep(0.4)

    assert call.clears() == 1
    assert call.audio_seconds() == sent_at_interrupt
    assert not queues.is_agent_speaking


async def test_reply_after_an_interrupt_is_played(call):
    await queues.audio_output.put(tone(3.0))
    await asyncio.sleep(0.2)
    await queues.interrupt()
    await asyncio.sleep(0.05)
    before = call.audio_seconds()

    await queues.audio_output.put(tone(0.4))  # the answer to what the caller just said
    await asyncio.sleep(0.6)

    assert call.audio_seconds() == pytest.approx(before + 0.4, abs=0.01)


async def test_audio_generated_before_an_interrupt_is_dropped(call):
    stale_generation = queues.generation
    await queues.interrupt()

    # e.g. TTS was still synthesising the old reply when the caller cut in.
    await queues.audio_output.put(tone(0.4, generation=stale_generation))
    await asyncio.sleep(0.3)

    assert call.audio_seconds() == 0


async def test_interrupt_drops_reply_text_not_yet_spoken():
    await queues.tts_input.put("The rest of the old reply.")

    await queues.interrupt()

    assert queues.tts_input.empty()


# --- Detecting the caller talking over the agent -----------------------------

class LoudIsSpeech:
    """Stands in for Silero: any window with signal counts as speech."""
    def __call__(self, window, sample_rate):
        return torch.tensor(1.0 if float(window.abs().max()) > 0.05 else 0.0)


@pytest.fixture
async def vad():
    service = VADService(asyncio.Queue(), asyncio.Queue(), model=LoudIsSpeech())
    task = asyncio.create_task(service.start())
    yield service
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def hear(vad, seconds_of_speech: float):
    """Caller speaks, then goes quiet long enough to end the turn."""
    speech = np.full(int(seconds_of_speech * RATE), 0.5, dtype=np.float32)
    silence = np.zeros(int(1.0 * RATE), dtype=np.float32)
    for samples in (speech, silence):
        await vad.input_queue.put(AudioChunk(data=samples, sample_rate=RATE))
    await vad.input_queue.join()


def agent_speaks_for(seconds: float):
    queues.speaking_until = time.monotonic() + seconds


async def test_caller_speaking_normally_is_transcribed(vad):
    await hear(vad, 0.5)

    assert vad.output_queue.qsize() == 1


async def test_sustained_speech_over_the_agent_interrupts_it(vad):
    agent_speaks_for(10)
    generation = queues.generation

    await hear(vad, 0.6)

    assert queues.generation == generation + 1
    assert not queues.is_agent_speaking
    assert vad.output_queue.qsize() == 1  # what they said still gets answered


async def test_short_noise_over_the_agent_does_not_interrupt(vad):
    agent_speaks_for(10)
    generation = queues.generation

    await hear(vad, 0.1)  # a cough, a click, an "mm"

    assert queues.generation == generation
    assert queues.is_agent_speaking
    assert vad.output_queue.qsize() == 0


async def test_quick_answer_overlapping_the_end_of_the_agent_is_kept(vad):
    agent_speaks_for(0.3)  # agent finishing "...shall I book that?"
    yes = np.full(int(0.24 * RATE), 0.5, dtype=np.float32)  # too short to barge in
    await vad.input_queue.put(AudioChunk(data=yes, sample_rate=RATE))
    await vad.input_queue.join()

    await asyncio.sleep(0.35)  # the agent stops before the caller's pause ends
    await hear(vad, 0)

    assert vad.output_queue.qsize() == 1


# --- The reply that was interrupted ------------------------------------------

class ScriptedLLM(BaseLLMService):
    """Each step says something; the caller interrupts during the first step."""
    def __init__(self, steps):
        super().__init__("LLM-Test", asyncio.Queue(), asyncio.Queue())
        self.set_system_prompt("test")
        self.steps = list(steps)
        self.calls = 0

    async def _generate_step(self, allow_tools=True):
        self.calls += 1
        say, interrupt, wants_tools = self.steps.pop(0)
        if interrupt:
            await queues.interrupt()
        if say:
            await self._send_response(say)
        self.messages.append({"role": "assistant", "content": say})
        return wants_tools


async def test_reply_interrupted_mid_turn_is_dropped_and_stops_looking_things_up():
    llm = ScriptedLLM([
        ("", True, True),          # caller cuts in while tools are running
        ("Old answer.", False, True),
        ("Older answer.", False, False),
    ])
    llm._append_user_message("Is Dr. Smith in on Monday?")

    await llm._reasoning_loop()

    assert llm.output_queue.empty()
    assert llm.calls == 1


async def test_reply_that_was_not_interrupted_is_spoken():
    llm = ScriptedLLM([("Yes, he is.", False, False)])
    llm._append_user_message("Is Dr. Smith in on Monday?")

    await llm._reasoning_loop()

    assert llm.output_queue.get_nowait() == "Yes, he is."
