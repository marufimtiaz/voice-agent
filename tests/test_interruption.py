"""Barge-in: the caller talking over the agent stops its audio quickly, in the
browser too, without throwing away the reply to what the caller just said."""
import asyncio
import time

import numpy as np
import pytest
import torch

from tests.conftest import at, next_weekday, tone
from voice_agent.api.websocket import ConnectionManager
from voice_agent.config import settings
from voice_agent.core.queue_manager import AudioChunk, queues
from voice_agent.services.llm_base import HOLDING_LINE, BaseLLMService
from voice_agent.services.vad import VADService

RATE = settings.SAMPLE_RATE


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


class ToolCallingLLM(BaseLLMService):
    """One step that runs a tool, optionally after the caller cut in, then a spoken answer."""
    def __init__(self, tool, interrupt_before_tool=False):
        super().__init__("LLM-Test", asyncio.Queue(), asyncio.Queue())
        self.set_system_prompt("test")
        self.tool = tool
        self.interrupt_before_tool = interrupt_before_tool
        self.ran_tool = False

    async def _generate_step(self, allow_tools=True):
        if not self.ran_tool:
            self.ran_tool = True
            if self.interrupt_before_tool:
                await queues.interrupt()
            await self._ack_once()
            name, args = self.tool
            result = await self._run_tool(name, args)
            self.messages.append({"role": "tool", "content": result})
            return True
        await self._send_response("All booked.")
        self.messages.append({"role": "assistant", "content": "All booked."})
        return False


class RaisingLLM(BaseLLMService):
    def __init__(self):
        super().__init__("LLM-Test", asyncio.Queue(), asyncio.Queue())
        self.set_system_prompt("test")

    async def _generate_step(self, allow_tools=True):
        raise RuntimeError("model unavailable")


def drain_ui_events():
    events = []
    while not queues.ui_events.empty():
        events.append(queues.ui_events.get_nowait())
    return events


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


async def test_turn_events_and_llm_timing_for_a_normal_turn():
    llm = ScriptedLLM([("Yes, he is.", False, False)])
    llm._append_user_message("Is Dr. Smith in?")

    await llm._reasoning_loop()

    events = drain_ui_events()
    assert [e["event"] for e in events] == ["turn", "timing", "turn"]  # ScriptedLLM has no ui_callback
    assert events[0]["phase"] == "thinking" and events[-1]["phase"] == "done"
    assert events[1]["stage"] == "llm" and isinstance(events[1]["ms"], int)


async def test_holding_line_does_not_count_as_the_answer(db):
    llm = ToolCallingLLM(tool=("list_doctors", {}))  # says the holding line, looks up, answers
    llm._append_user_message("Who works there?")

    await llm._reasoning_loop()

    assert llm.output_queue.get_nowait() == HOLDING_LINE
    assert [e["event"] for e in drain_ui_events()] == ["turn", "tool", "timing", "turn"]


async def test_stale_turn_still_emits_tool_and_done(db):
    MON = next_weekday(0)
    llm = ToolCallingLLM(interrupt_before_tool=True,
                         tool=("book_appointment", {"doctor_name": "Dr. Smith", "date_time": at(MON, 10),
                                                    "patient_name": "Ann Lee", "patient_phone": "555-010-2000"}))
    llm._append_user_message("Book it")

    await llm._reasoning_loop()

    events = drain_ui_events()
    assert any(e["event"] == "tool" and e["changed"] for e in events)
    assert events[-1] == {"event": "turn", "phase": "done"}
    assert not any(e["event"] == "timing" for e in events)


async def test_turn_done_sent_when_step_raises():
    llm = RaisingLLM()
    llm._append_user_message("hi")

    with pytest.raises(RuntimeError):
        await llm._reasoning_loop()

    assert drain_ui_events()[-1] == {"event": "turn", "phase": "done"}


async def test_interrupt_reports_time_from_speech_over_agent(vad):
    sent = []

    async def capture(ms):
        sent.append(ms)

    queues.on_interrupt = capture
    agent_speaks_for(10)

    # Feed the speech the way a call does, one 32 ms frame at a time, so the
    # wall clock the VAD measures with moves as the caller talks. Fed as one
    # chunk it barely moves at all and any value, even 0, would look right.
    frame = vad.window_size
    for _ in range(int(0.6 * RATE) // frame):
        await vad.input_queue.put(AudioChunk(data=np.full(frame, 0.5, dtype=np.float32), sample_rate=RATE))
        await asyncio.sleep(frame / RATE)
    await vad.input_queue.join()

    # It fires once the caller has talked over the agent for BARGE_IN_SECONDS,
    # timed from the first frame heard over it (here 7 frames after it, 224 ms).
    assert len(sent) == 1 and isinstance(sent[0], int)
    assert 0.8 * VADService.BARGE_IN_SECONDS * 1000 <= sent[0] <= 400


async def test_turn_from_an_ended_call_sends_nothing_to_the_next_caller(monkeypatch):
    """A turn still looking something up when the caller hangs up must not show its
    tool event (the previous caller's name and phone) or its turn events to the next caller."""
    from tests.conftest import FakeBrowser
    from voice_agent.services.tools import AppointmentToolkit

    release = asyncio.Event()

    async def slow_tool(name, args):
        await release.wait()
        return '{"status": "confirmed", "id": 1, "doctor": "Dr. Smith"}'

    monkeypatch.setattr(AppointmentToolkit, "execute_tool", staticmethod(slow_tool))
    llm = ToolCallingLLM(tool=("book_appointment", {"doctor_name": "Dr. Smith",
                                                    "date_time": "2030-01-07T10:00:00",
                                                    "patient_name": "Ann Lee",
                                                    "patient_phone": "555-010-2000"}))
    llm._append_user_message("Book it")
    turn = asyncio.create_task(llm._reasoning_loop())
    await asyncio.sleep(0.01)  # caller A's turn is now waiting on the tool

    browser = FakeBrowser()  # caller B connects
    manager = ConnectionManager()
    connection = asyncio.create_task(manager.handle_connection(browser))
    await asyncio.sleep(0.01)

    release.set()
    await asyncio.wait_for(turn, 2)
    await asyncio.sleep(0.05)

    sent = [m["event"] for _, m in browser.events if m["event"] != "media"]
    assert "tool" not in sent and "turn" not in sent
    await browser.incoming.put(None)
    await asyncio.wait_for(connection, 2)
    await manager.shutdown()
