"""The live transcript: Whisper passes over the caller's utterance so far.

Each pass takes the latest snapshot from the VAD, runs behind the final transcript
(see WhisperGate), and turns the hypothesis into settled words plus a tail with
LocalAgreement. The page only displays these; the agent acts on the final alone."""
import asyncio
import time
from typing import Any, Optional

import numpy as np

from voice_agent.config import settings
from voice_agent.core.queue_manager import Snapshot, queues
from voice_agent.services.base import BaseService
from voice_agent.services.local.agreement import LocalAgreement
from voice_agent.services.local.whisper_gate import WhisperGate
from voice_agent.services.vad import VADService


def transcribe(model: Any, audio: np.ndarray) -> str:
    """One Whisper pass, run in the executor. faster-whisper decodes lazily while
    the segments are iterated, so the join belongs in here too."""
    segments, _info = model.transcribe(audio, beam_size=1, language="en", vad_filter=False)
    return " ".join(segment.text for segment in segments).strip()


class PartialSTTService(BaseService):
    # A preview pass should not make the final transcript start later. A pass only
    # starts while the caller speaks (the VAD clears the waiting snapshot at the
    # first trailing-silence window, and a held snapshot is dropped too), and the
    # final waits out the end-of-turn silence. So a pass shorter than that silence
    # has finished before the final wants Whisper. At most one final per call can
    # still be delayed, by a single slow pass (e.g. CPU contention that began
    # mid-pass), after which previews are off. Three rules keep passes short:
    # - No pass starts while speech synthesis runs (queues.tts_synthesizing): it
    #   saturates the CPU, which is when passes spiked to 1.6-3 s.
    # - A pass that takes the whole silence (PARTIAL_HARD_LIMIT_SECONDS) or longer
    #   could have held the gate when the final wanted it: previews turn off for the
    #   rest of the call at once.
    # - A pass over PARTIAL_MAX_RUN_SECONDS (a margin under that) counts as slow;
    #   when 2 of the last 3 passes were slow the machine is too slow to keep the
    #   margin, so previews turn off for the call. One slow pass alone does not.
    # Real calls on a GTX 1650 take about 380-450 ms per pass.
    # Derived from the VAD's real budget (max_silence_windows x window duration,
    # about 0.576 s), not the 0.6 s setting.
    PARTIAL_HARD_LIMIT_SECONDS = VADService.end_of_turn_budget_seconds()
    PARTIAL_MAX_RUN_SECONDS = 0.55
    # Weight of the newest pass in the recent pass time.
    PASS_TIME_ALPHA = 0.5
    # How many recent passes are looked at, and how many of them must be slow.
    SLOW_WINDOW = 3
    SLOW_LIMIT = 2
    # How often to look again while waiting for the gate or for synthesis to end.
    POLL_SECONDS = 0.01

    def __init__(self, model: Any, gate: WhisperGate):
        super().__init__(name="PartialSTT")
        self.model = model
        self.gate = gate
        self.agreement = LocalAgreement()
        self.recent_pass_seconds: Optional[float] = None
        self.last_start = float("-inf")
        # Per-call state, reset when a new call shows up.
        self.call_id = queues.call_id
        self.off = False              # previews are off for the rest of this call
        self.recent_slow: list[bool] = []  # whether each of the last passes was slow
        self.utterance: Optional[int] = None  # the utterance the agreement belongs to
        self.ended_through = -1       # highest utterance number ended in this call

    async def process(self):
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._watch_utterance_ends())
            tasks.create_task(self._transcribe_snapshots())

    # --- Per-call state ------------------------------------------------------------

    def _is_current(self, call_id: int) -> bool:
        """Whether `call_id` is the call in progress; a new one resets the state."""
        if call_id != queues.call_id:
            return False
        if call_id != self.call_id:
            self.call_id = call_id
            self.off = False
            self.recent_slow = []
            self.utterance = None
            self.ended_through = -1
            self.agreement.reset()
        return True

    def _wanted(self, snapshot: Snapshot) -> bool:
        return (self._is_current(snapshot.call_id)
                and not self.off
                and snapshot.utterance > self.ended_through)

    # --- Utterance ends -------------------------------------------------------------

    async def _watch_utterance_ends(self):
        while True:
            end = await queues.utterance_ends.get()
            queues.utterance_ends.task_done()
            if not self._is_current(end.call_id):
                continue
            self.ended_through = max(self.ended_through, end.utterance)
            if not end.final:
                # No final transcript will follow: the page drops its live draft.
                queues.emit({"event": "partial", "utterance": end.utterance, "done": True})

    # --- Passes ---------------------------------------------------------------------

    def _next_start(self) -> float:
        gap = settings.PARTIAL_INTERVAL_SECONDS
        if self.recent_pass_seconds is not None:
            gap = max(gap, 2 * self.recent_pass_seconds)
        return self.last_start + gap

    def _may_start(self) -> bool:
        return (time.monotonic() >= self._next_start()
                and not queues.tts_synthesizing
                and self.gate.partial_may_start())

    @staticmethod
    def _still_held(cleared: int) -> bool:
        """Whether a snapshot taken when the slot's clear count was `cleared` still
        stands. The VAD clears the slot when trailing silence starts, and that
        covers a snapshot already taken and held here: no pass may start late into
        the silence and hold up the final."""
        return queues.partial_audio.cleared == cleared

    async def _transcribe_snapshots(self):
        while True:
            snapshot = await queues.partial_audio.get()
            cleared = queues.partial_audio.cleared
            # Wait for our turn, swapping in any newer snapshot that arrives meanwhile.
            while (self._still_held(cleared) and self._wanted(snapshot)
                   and not self._may_start()):
                wait = max(self._next_start() - time.monotonic(), self.POLL_SECONDS)
                try:
                    snapshot = await asyncio.wait_for(queues.partial_audio.get(), wait)
                    cleared = queues.partial_audio.cleared
                except TimeoutError:
                    pass
            if self._still_held(cleared) and self._wanted(snapshot):
                await self._run_pass(snapshot, cleared)

    async def _run_pass(self, snapshot: Snapshot, cleared: int):
        if snapshot.utterance != self.utterance:
            self.agreement.reset()
            self.utterance = snapshot.utterance

        loop = asyncio.get_running_loop()
        async with self.gate.partial():
            if not self._still_held(cleared):
                return  # cleared while waiting for the lock
            self.last_start = time.monotonic()
            hypothesis = await loop.run_in_executor(None, transcribe, self.model, snapshot.audio)
            took = time.monotonic() - self.last_start

        if self.recent_pass_seconds is None:
            self.recent_pass_seconds = took
        else:
            a = self.PASS_TIME_ALPHA
            self.recent_pass_seconds = a * took + (1 - a) * self.recent_pass_seconds

        if not self._is_current(snapshot.call_id):
            self.logger.debug("Dropping a partial from a call that has ended.")
            return
        if took > self.PARTIAL_MAX_RUN_SECONDS:
            # Probably stale by now, so not shown.
            self.recent_slow = (self.recent_slow + [True])[-self.SLOW_WINDOW:]
            if (took >= self.PARTIAL_HARD_LIMIT_SECONDS
                    or sum(self.recent_slow) >= self.SLOW_LIMIT):
                self.off = True
                self.logger.warning(
                    f"Live-transcript passes are slow (latest {took * 1000:.0f} ms); "
                    "live transcript is off for the rest of the call.")
            return
        self.recent_slow = (self.recent_slow + [False])[-self.SLOW_WINDOW:]
        if snapshot.utterance <= self.ended_through:
            return  # the final transcript takes over from here
        if not hypothesis:
            return

        settled, tail = self.agreement.update(hypothesis)
        # The words can hold the caller's name and phone number: debug log only.
        self.logger.debug(f"Partial ({took * 1000:.0f} ms): {hypothesis!r}")
        queues.emit({"event": "partial", "utterance": snapshot.utterance,
                     "settled": settled, "tail": tail})
