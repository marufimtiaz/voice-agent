"""Nothing from one call may reach the next: half-heard speech, a transcript still
being worked on, or a reply still being thought about when the caller hangs up.
Also: who may open the line, and how long a silent client may hold it."""
import asyncio
import base64
import json
import time
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from tests.conftest import FakeBrowser
from voice_agent.api.websocket import ConnectionManager
from voice_agent.config import settings
from voice_agent.core.queue_manager import AudioChunk, queues
from voice_agent.services.llm_base import BaseLLMService
from voice_agent.services.local.stt import STTService
from voice_agent.services.vad import VADService

RATE = settings.SAMPLE_RATE


class LoudIsSpeech:
    """Stands in for Silero: any window with signal counts as speech."""
    def __init__(self):
        self.resets = 0

    def __call__(self, window, sample_rate):
        return torch.tensor(1.0 if float(window.abs().max()) > 0.05 else 0.0)

    def reset_states(self):
        self.resets += 1


def samples(seconds: float, level: float) -> np.ndarray:
    return np.full(int(seconds * RATE), level, dtype=np.float32)


def media(seconds: float, level: float = 0.0) -> str:
    pcm = (samples(seconds, level) * 32767).astype(np.int16)
    return json.dumps({"event": "media", "media": {"payload": base64.b64encode(pcm.tobytes()).decode()}})


@pytest.fixture
async def vad():
    """A VAD reading the real pipeline queues, as the app runs it."""
    service = VADService(queues.audio_input, queues.transcribe, model=LoudIsSpeech())
    task = asyncio.create_task(service.start())
    yield service
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def connect(manager: ConnectionManager, browser) -> asyncio.Task:
    task = asyncio.create_task(manager.handle_connection(browser))
    await asyncio.sleep(0.01)
    return task


async def hang_up(browser, connection: asyncio.Task) -> None:
    await browser.incoming.put(None)
    await asyncio.wait_for(connection, 2)


# --- Half-heard speech (VAD) --------------------------------------------------

async def test_speech_cut_off_by_a_hang_up_is_not_finished_by_the_next_caller(vad):
    manager = ConnectionManager()
    a = FakeBrowser()
    call_a = await connect(manager, a)
    # Caller A: "...my phone number is 555 0123", then End call 0.2 s later.
    await a.incoming.put(media(1.0, 0.5))
    await a.incoming.put(media(0.2))
    await asyncio.sleep(0.05)
    await queues.audio_input.join()
    await hang_up(a, call_a)

    b = FakeBrowser()
    call_b = await connect(manager, b)
    await b.incoming.put(media(1.0))  # caller B stays quiet
    await asyncio.sleep(0.05)
    await queues.audio_input.join()

    assert queues.transcribe.empty()
    await hang_up(b, call_b)
    await manager.shutdown()


async def test_vad_starts_each_call_with_fresh_silero_state(vad):
    await queues.audio_input.put(AudioChunk(data=samples(0.5, 0.5), sample_rate=RATE))
    await queues.audio_input.join()
    resets = vad.model.resets

    queues.call_id += 1  # the next call
    await queues.audio_input.put(AudioChunk(data=samples(0.1, 0.0), sample_rate=RATE))
    await queues.audio_input.join()

    assert vad.model.resets == resets + 1
    assert vad.speech_buffer == [] and vad.speech_windows == 0


async def test_segment_is_tagged_with_the_call_it_was_heard_in(vad):
    await queues.audio_input.put(AudioChunk(data=samples(0.5, 0.5), sample_rate=RATE))
    await queues.audio_input.put(AudioChunk(data=samples(1.0, 0.0), sample_rate=RATE))
    await queues.audio_input.join()

    segment = queues.transcribe.get_nowait()
    assert segment.call_id == queues.call_id


# --- A transcript still being worked on (STT) ---------------------------------

class SlowWhisper:
    """Stands in for faster-whisper: takes a while, then hears the same words."""
    def __init__(self, seconds: float):
        self.seconds = seconds

    def transcribe(self, audio, **kwargs):
        time.sleep(self.seconds)
        return [SimpleNamespace(text="my name is Jane Doe")], None


@pytest.fixture
async def stt():
    async def to_ui(text, utterance):
        queues.emit({"event": "stt", "text": text, "utterance": utterance})

    service = STTService(queues.transcribe, queues.llm_input, ui_callback=to_ui,
                         model=SlowWhisper(0.3))
    task = asyncio.create_task(service.start())
    yield service
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def segment(call_id: int) -> AudioChunk:
    return AudioChunk(data=samples(1.0, 0.5), sample_rate=RATE, call_id=call_id)


async def test_transcript_finished_after_the_next_call_connected_is_dropped(stt):
    await queues.transcribe.put(segment(queues.call_id))
    await asyncio.sleep(0.1)  # Whisper is now working on caller A's words

    queues.clear_all_queues()  # caller B connects (as handle_connection does)
    queues.generation += 1
    queues.call_id += 1
    await asyncio.sleep(0.4)

    assert queues.llm_input.empty()
    assert queues.ui_events.empty()


async def test_segment_from_an_ended_call_is_not_transcribed(stt):
    await queues.transcribe.put(segment(queues.call_id - 1))
    await asyncio.sleep(0.4)

    assert queues.llm_input.empty()
    assert queues.ui_events.empty()


async def test_transcript_for_the_current_call_goes_to_the_llm_and_the_page(stt):
    await queues.transcribe.put(segment(queues.call_id))
    await asyncio.sleep(0.45)

    assert queues.llm_input.get_nowait() == "my name is Jane Doe"
    events = [queues.ui_events.get_nowait()["event"] for _ in range(queues.ui_events.qsize())]
    assert events == ["timing", "stt"]


# --- Hanging up ----------------------------------------------------------------

class LooksThingsUpForever(BaseLLMService):
    """Every step asks for another lookup; each one waits to be released."""
    def __init__(self):
        super().__init__("LLM", asyncio.Queue(), asyncio.Queue())
        self.steps = 0
        self.release = asyncio.Event()

    async def _generate_step(self, allow_tools: bool = True) -> bool:
        self.steps += 1
        await self.release.wait()
        await self._send_response(f"Step {self.steps}.")
        return allow_tools


async def test_hang_up_stops_the_turn_in_progress():
    manager = ConnectionManager()
    browser = FakeBrowser()
    connection = await connect(manager, browser)
    llm = LooksThingsUpForever()
    llm._append_user_message("Find me a cardiologist")
    turn = asyncio.create_task(llm._reasoning_loop())
    await asyncio.sleep(0.01)  # the first lookup is running

    await hang_up(browser, connection)
    llm.release.set()
    await asyncio.wait_for(turn, 2)

    assert llm.steps == 1  # no more lookups (or bookings) for a caller who has gone
    assert llm.output_queue.empty()  # and nothing for TTS to synthesise
    await manager.shutdown()


async def test_hang_up_marks_the_call_as_ended():
    manager = ConnectionManager()
    browser = FakeBrowser()
    connection = await connect(manager, browser)
    call_id, generation = queues.call_id, queues.generation

    await hang_up(browser, connection)

    assert queues.call_id > call_id
    assert queues.generation > generation


async def test_ui_sender_does_not_outlive_the_socket():
    manager = ConnectionManager()
    browser = FakeBrowser()
    connection = await connect(manager, browser)
    ui_task, sender_task = manager.ui_task, manager.sender_task

    await hang_up(browser, connection)

    assert ui_task.done() and sender_task.done()
    queues.emit({"event": "stt", "text": "late"})
    await asyncio.sleep(0.01)
    assert queues.ui_events.qsize() == 1  # nobody is reading it any more


# --- Who may open the line --------------------------------------------------------

class HandshakingBrowser(FakeBrowser):
    """A browser whose handshake carries headers, and which remembers how it ended."""
    def __init__(self, **headers):
        super().__init__()
        self.headers = {k.lower(): v for k, v in headers.items()}
        self.accepted = False
        self.close_code = None

    async def accept(self):
        self.accepted = True

    async def close(self, code=1000, reason=""):
        self.close_code = code
        await super().close(code, reason)


async def test_page_on_another_site_cannot_open_the_line():
    manager = ConnectionManager()
    browser = HandshakingBrowser(host="127.0.0.1:8000", origin="https://evil.example")

    await asyncio.wait_for(manager.handle_connection(browser), 1)

    assert not browser.accepted
    assert browser.close_code == 1008
    assert manager.active_socket is None


@pytest.mark.parametrize("origin", ["null", "http://127.0.0.1:9000", "http://localhost.evil.example:8000"])
async def test_other_origins_on_this_machine_are_refused_too(origin):
    manager = ConnectionManager()
    browser = HandshakingBrowser(host="127.0.0.1:8000", origin=origin)

    await asyncio.wait_for(manager.handle_connection(browser), 1)

    assert not browser.accepted


@pytest.mark.parametrize("headers", [
    {"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:8000"},
    {"host": "LocalHost:8000", "origin": "http://localhost:8000"},
    {"host": "phone.example.com", "origin": "https://phone.example.com"},
    {"host": "127.0.0.1:8000"},  # not a browser: no Origin header at all
])
async def test_the_apps_own_page_can_open_the_line(headers):
    manager = ConnectionManager()
    browser = HandshakingBrowser(**headers)
    connection = await connect(manager, browser)

    assert browser.accepted and manager.active_socket is browser
    await hang_up(browser, connection)
    await manager.shutdown()


def test_real_handshake_from_another_site_is_refused():
    """Through Starlette itself: the handshake is refused before the socket opens."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect as Refused

    manager = ConnectionManager()
    app = FastAPI()
    app.add_api_websocket_route("/media-stream", manager.handle_connection)
    client = TestClient(app)

    with pytest.raises(Refused) as refused:
        with client.websocket_connect("/media-stream", headers={"origin": "https://evil.example"}):
            pass
    assert refused.value.code == 1008

    # The app's own page (TestClient's host is "testserver") gets through.
    with client.websocket_connect("/media-stream", headers={"origin": "http://testserver"}) as ws:
        ws.send_text(json.dumps({"event": "start", "streamSid": "x"}))


async def test_configured_origins_can_open_the_line(monkeypatch):
    monkeypatch.setattr(settings, "ALLOWED_ORIGINS", "https://kiosk.example.com, https://front.example.org/")
    manager = ConnectionManager()
    browser = HandshakingBrowser(host="10.0.0.5:8000", origin="https://front.example.org")
    connection = await connect(manager, browser)

    assert browser.accepted
    await hang_up(browser, connection)
    await manager.shutdown()


# --- How long a silent client may hold the line -----------------------------------

async def test_client_that_sends_no_audio_is_hung_up_on(monkeypatch):
    monkeypatch.setattr(settings, "CALL_IDLE_TIMEOUT_SECONDS", 0.2)
    manager = ConnectionManager()
    browser = FakeBrowser()
    connection = await connect(manager, browser)
    await browser.incoming.put(json.dumps({"event": "start", "streamSid": "x"}))

    await asyncio.wait_for(connection, 1)

    assert browser.client_state.name == "DISCONNECTED"
    assert manager.active_socket is None  # the line is free again
    await manager.shutdown()


async def test_caller_streaming_audio_is_not_hung_up_on(monkeypatch):
    monkeypatch.setattr(settings, "CALL_IDLE_TIMEOUT_SECONDS", 0.2)
    manager = ConnectionManager()
    browser = FakeBrowser()
    connection = await connect(manager, browser)

    for _ in range(10):  # 0.5 s of a caller pausing: silent frames keep arriving
        await browser.incoming.put(media(0.032))
        await asyncio.sleep(0.05)

    assert not connection.done()
    assert manager.active_socket is browser
    await hang_up(browser, connection)
    await manager.shutdown()


def test_idle_limit_is_generous_by_default():
    assert settings.CALL_IDLE_TIMEOUT_SECONDS >= 60
