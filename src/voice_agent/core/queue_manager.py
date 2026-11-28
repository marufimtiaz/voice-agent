import asyncio
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional

import numpy as np

@dataclass
class AudioChunk:
    data: np.ndarray
    sample_rate: int
    # Agent audio only: the reply generation it belongs to (see QueueManager.generation).
    generation: int = 0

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

    # 6. STT results for UI
    stt_output: asyncio.Queue = field(default_factory=asyncio.Queue)

    # 7. LLM responses for UI
    llm_output: asyncio.Queue = field(default_factory=asyncio.Queue)

    # Bumped every time the caller interrupts. Replies and audio started under an
    # older generation are stale and get dropped instead of spoken.
    generation: int = 0

    # time.monotonic() at which the audio already sent to the caller finishes playing.
    speaking_until: float = 0.0

    # Called on interrupt, e.g. to tell the browser to drop audio it has buffered.
    on_interrupt: Optional[Callable[[], Awaitable[None]]] = None

    @property
    def is_agent_speaking(self) -> bool:
        """True while the caller can still hear agent audio."""
        return time.monotonic() < self.speaking_until

    async def interrupt(self) -> None:
        """The caller talked over the agent: stop speaking and drop the rest of the reply."""
        self.generation += 1
        self.speaking_until = 0.0
        self._drain(self.tts_input)
        self._drain(self.audio_output)
        if self.on_interrupt is not None:
            await self.on_interrupt()

    def clear_audio_output(self):
        """Empty the speaker queue instantly."""
        self._drain(self.audio_output)

    def clear_all_queues(self):
        """Clear all queues to reset the pipeline."""
        for queue in [self.audio_input, self.transcribe, self.llm_input,
                     self.tts_input, self.audio_output, self.stt_output, self.llm_output]:
            self._drain(queue)

    @staticmethod
    def _drain(queue: asyncio.Queue) -> None:
        while not queue.empty():
            try:
                queue.get_nowait()
                queue.task_done()
            except asyncio.QueueEmpty:
                break

queues = QueueManager()
