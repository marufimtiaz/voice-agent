"""Whisper runs one pass at a time, and the final transcript always goes first.

A final waits at most for the one live-preview (partial) pass already running.
No new partial starts while a final waits, runs, or sits in `queues.transcribe`."""
import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator

from voice_agent.core.queue_manager import queues


class WhisperGate:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._finals = 0  # finals waiting for, or holding, the lock

    @asynccontextmanager
    async def final(self) -> AsyncIterator[None]:
        # Counted before waiting, so no partial can slip in ahead of it.
        self._finals += 1
        try:
            async with self._lock:
                yield
        finally:
            self._finals -= 1

    def partial_may_start(self) -> bool:
        return (self._finals == 0
                and queues.transcribe.empty()  # a final the VAD has put counts too
                and not self._lock.locked())

    @asynccontextmanager
    async def partial(self) -> AsyncIterator[None]:
        async with self._lock:
            yield
