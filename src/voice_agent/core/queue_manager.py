import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

import numpy as np

@dataclass
class AudioChunk:
    data: np.ndarray
    sample_rate: int
    # Agent audio only: the reply generation it belongs to (see QueueManager.generation).
    generation: int = 0
    # Caller speech only: the call it was heard in (see QueueManager.call_id).
    call_id: int = 0
    # Caller speech only: the utterance it is (see VADService.utterance).
    utterance: int = 0

@dataclass
class Snapshot:
    """The caller's utterance so far, for the live transcript."""
    audio: np.ndarray
    call_id: int
    utterance: int

@dataclass
class UtteranceEnd:
    """An utterance has ended; `final` says whether it went on to be transcribed."""
    call_id: int
    utterance: int
    final: bool

class LatestOnly:
    """A one-item slot: a put replaces whatever is still waiting.

    Its asyncio primitive is made inside the running loop, on first use there,
    so the slot is not tied to whichever loop existed when it was created.

    `cleared` counts the clears (not the gets), so a reader still holding an item
    it took can tell that the slot has been cleared since."""

    def __init__(self):
        self._item: Any = None
        self._has_item = False
        self.cleared = 0
        self._ready: Optional[asyncio.Event] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def _event(self) -> asyncio.Event:
        loop = asyncio.get_running_loop()
        if self._ready is None or self._loop is not loop:
            self._ready = asyncio.Event()
            self._loop = loop
            if self._has_item:
                self._ready.set()
        return self._ready

    def put(self, item: Any) -> None:
        self._item = item
        self._has_item = True
        try:
            self._event().set()
        except RuntimeError:  # no running loop: get() sets the event when it runs
            pass

    async def get(self) -> Any:
        while True:
            ready = self._event()
            await ready.wait()
            if self._has_item:
                item = self._item
                self._empty()
                return item
            ready.clear()

    def clear(self) -> None:
        """Drop the waiting item, and tell holders of earlier items to drop theirs."""
        self.cleared += 1
        self._empty()

    def _empty(self) -> None:
        self._item = None
        self._has_item = False
        if self._ready is not None:
            self._ready.clear()

@dataclass
class QueueManager:
    # 1. Raw Audio from Mic -> VAD
    audio_input: asyncio.Queue = field(default_factory=asyncio.Queue)

    # 2. Speech Segments -> Whisper
    transcribe: asyncio.Queue = field(default_factory=asyncio.Queue)

    # 3. Text from Whisper -> LLM
    llm_input: asyncio.Queue = field(default_factory=asyncio.Queue)

    # 4. Sentences from LLM -> TTS
    tts_input: asyncio.Queue = field(default_factory=asyncio.Queue)

    # 5. Raw Audio from TTS -> Speakers
    audio_output: asyncio.Queue = field(default_factory=asyncio.Queue)

    # 6. Events for the browser UI (transcripts, timings, ...), sent in order
    ui_events: asyncio.Queue = field(default_factory=asyncio.Queue)

    # 7. Snapshots of the utterance in progress -> live transcript (latest only)
    partial_audio: LatestOnly = field(default_factory=LatestOnly)

    # 8. One UtteranceEnd per utterance the VAD finished -> live transcript
    utterance_ends: asyncio.Queue = field(default_factory=asyncio.Queue)

    # Bumped every time the caller interrupts. Replies and audio started under an
    # older generation are stale and get dropped instead of spoken.
    generation: int = 0

    # Bumped when a new call connects (and when one ends). Unlike `generation` (which
    # an interrupt also bumps), it tells a turn from the previous call apart from an
    # interrupted one.
    call_id: int = 0

    # Speech syntheses running right now. Synthesis saturates the CPU, so the live
    # transcript starts no pass while this is above zero.
    tts_synthesizing: int = 0

    # time.monotonic() at which the audio already sent to the caller finishes playing.
    speaking_until: float = 0.0

    # Called on interrupt, e.g. to tell the browser to drop audio it has buffered.
    on_interrupt: Optional[Callable[[Optional[int]], Awaitable[None]]] = None

    @property
    def is_agent_speaking(self) -> bool:
        """True while the caller can still hear agent audio."""
        return time.monotonic() < self.speaking_until

    def emit(self, event: dict) -> None:
        """Queue an event for the browser UI."""
        self.ui_events.put_nowait(event)

    async def interrupt(self, ms: Optional[int] = None) -> None:
        """The caller talked over the agent: stop speaking and drop the rest of the reply.

        `ms` is how long the caller had been talking when this fired, if known."""
        self.generation += 1
        self.speaking_until = 0.0
        self._drain(self.tts_input)
        self._drain(self.audio_output)
        if self.on_interrupt is not None:
            await self.on_interrupt(ms)

    def clear_audio_output(self):
        """Empty the speaker queue instantly."""
        self._drain(self.audio_output)

    def clear_all_queues(self):
        """Clear all queues to reset the pipeline."""
        for queue in [self.audio_input, self.transcribe, self.llm_input,
                     self.tts_input, self.audio_output, self.ui_events,
                     self.utterance_ends]:
            self._drain(queue)
        self.partial_audio.clear()

    @staticmethod
    def _drain(queue: asyncio.Queue) -> None:
        while not queue.empty():
            try:
                queue.get_nowait()
                queue.task_done()
            except asyncio.QueueEmpty:
                break

queues = QueueManager()
