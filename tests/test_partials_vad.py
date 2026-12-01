"""The VAD offers snapshots of the utterance in progress, for the live transcript,
and marks the end of every utterance."""
import asyncio
import time

import numpy as np
import pytest

from tests.test_interruption import LoudIsSpeech
from voice_agent.config import settings
from voice_agent.core.queue_manager import AudioChunk, LatestOnly, Snapshot, UtteranceEnd, queues
from voice_agent.services.vad import VADService

RATE = settings.SAMPLE_RATE


@pytest.fixture
async def vad():
    service = VADService(asyncio.Queue(), asyncio.Queue(), model=LoudIsSpeech())
    task = asyncio.create_task(service.start())
    yield service
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.fixture
def snapshots(vad, monkeypatch):
    """Every snapshot put, with whether the VAD had barged in when it was put."""
    seen = []
    put = queues.partial_audio.put

    def record(item):
        seen.append((item, vad.barged_in))
        put(item)

    monkeypatch.setattr(queues.partial_audio, "put", record)
    return seen


def windows(vad, seconds: float, level: float = 0.5):
    """`seconds` of sound as 32 ms windows, the way a call feeds the VAD."""
    frame = vad.window_size
    return [np.full(frame, level, dtype=np.float32) for _ in range(round(seconds * RATE / frame))]


async def feed(vad, seconds: float, level: float = 0.5, pace: bool = False):
    for window in windows(vad, seconds, level):
        await vad.input_queue.put(AudioChunk(data=window, sample_rate=RATE))
        if pace:
            await asyncio.sleep(len(window) / RATE)
    await vad.input_queue.join()


async def silence(vad, seconds: float = 1.0):
    await feed(vad, seconds, level=0.0)


async def waiting(slot: LatestOnly):
    """What is waiting in the slot, or None."""
    try:
        return await asyncio.wait_for(slot.get(), 0.01)
    except asyncio.TimeoutError:
        return None


def agent_speaks_for(seconds: float):
    queues.speaking_until = time.monotonic() + seconds


def ends():
    out = []
    while not queues.utterance_ends.empty():
        out.append(queues.utterance_ends.get_nowait())
    return out


async def test_snapshots_every_half_second_of_speech(vad, snapshots):
    await feed(vad, 1.6)

    lengths = [len(s.audio) / RATE for s, _ in snapshots]
    assert lengths == pytest.approx([0.512, 1.024, 1.536], abs=0.001)
    assert len({s.utterance for s, _ in snapshots}) == 1

    latest = await waiting(queues.partial_audio)
    assert isinstance(latest, Snapshot)
    assert len(latest.audio) / RATE == pytest.approx(1.536, abs=0.001)
    assert latest.utterance == snapshots[0][0].utterance
    assert await waiting(queues.partial_audio) is None  # only the latest was kept


async def test_snapshot_audio_is_a_copy(vad, snapshots):
    await feed(vad, 0.6)
    audio = snapshots[0][0].audio.copy()

    await feed(vad, 0.6)

    assert np.array_equal(snapshots[0][0].audio, audio)


async def test_no_snapshots_during_trailing_silence(vad, snapshots):
    await feed(vad, 0.6)
    count = len(snapshots)

    await silence(vad, 0.6)

    assert len(snapshots) == count


async def test_utterance_end_follows_every_utterance(vad):
    await feed(vad, 0.6)
    await silence(vad)

    final = vad.output_queue.get_nowait()
    assert ends() == [UtteranceEnd(call_id=queues.call_id, utterance=final.utterance, final=True)]

    await feed(vad, 0.6)
    await silence(vad)

    second = vad.output_queue.get_nowait()
    assert second.utterance > final.utterance
    assert ends() == [UtteranceEnd(call_id=queues.call_id, utterance=second.utterance, final=True)]


async def test_short_sound_ends_without_final(vad):
    await feed(vad, 0.1)
    await silence(vad)

    assert vad.output_queue.empty()
    [end] = ends()
    assert end.final is False and end.utterance == vad.utterance


async def test_backchannel_over_the_agent_sends_no_snapshots(vad, snapshots, monkeypatch):
    # Without the gate, a snapshot would appear at window 2, well before the barge-in at window 8.
    monkeypatch.setattr(settings, "PARTIAL_INTERVAL_SECONDS", 0.064)
    agent_speaks_for(10)

    await feed(vad, 0.6)

    assert snapshots
    assert all(barged_in for _, barged_in in snapshots)
    await silence(vad)
    assert not vad.barged_in  # reset with the segment
    ends()

    snapshots.clear()
    agent_speaks_for(10)
    await feed(vad, 0.1)
    await silence(vad)

    assert snapshots == []
    [end] = ends()
    assert end.final is False


async def test_speech_that_outlasts_the_agent_gets_snapshots(vad, snapshots):
    generation = queues.generation
    agent_speaks_for(0.1)  # the agent's last words

    await feed(vad, 0.16)  # 5 windows: too short to barge in
    assert snapshots == []

    await asyncio.sleep(0.15)  # the agent finishes on its own
    await feed(vad, 1.0)

    assert snapshots
    assert not vad.barged_in and queues.generation == generation
    assert len({s.utterance for s, _ in snapshots}) == 1


async def test_trailing_silence_clears_a_waiting_snapshot(vad, snapshots):
    await feed(vad, 0.6)
    assert snapshots  # one is waiting

    await silence(vad, 0.032)

    assert await waiting(queues.partial_audio) is None


async def test_no_snapshots_past_the_partial_limit(vad, snapshots):
    await feed(vad, 26)

    assert snapshots
    assert max(len(s.audio) for s, _ in snapshots) / RATE <= VADService.PARTIAL_MAX_SECONDS
    assert max(len(s.audio) for s, _ in snapshots) / RATE > VADService.PARTIAL_MAX_SECONDS - 0.6


async def test_live_transcript_off_sends_no_snapshots(vad, snapshots, monkeypatch):
    monkeypatch.setattr(settings, "LIVE_TRANSCRIPT", False)

    await feed(vad, 1.6)

    assert snapshots == []
    assert await waiting(queues.partial_audio) is None


async def test_snapshots_carry_the_call_id(vad, snapshots):
    queues.call_id += 1

    await feed(vad, 0.6)

    assert snapshots and all(s.call_id == queues.call_id for s, _ in snapshots)


async def test_utterance_numbers_keep_growing_across_calls(vad):
    await feed(vad, 0.6)
    before = vad.utterance

    queues.call_id += 1
    await feed(vad, 0.6)

    assert vad.utterance == before + 1


# --- The latest-only slot -----------------------------------------------------

async def test_latest_only_keeps_the_newest_item():
    slot = LatestOnly()
    slot.put(1)
    slot.put(2)

    assert await slot.get() == 2
    assert await waiting(slot) is None


async def test_latest_only_get_waits_for_a_put():
    slot = LatestOnly()
    getter = asyncio.create_task(slot.get())
    await asyncio.sleep(0.01)
    assert not getter.done()

    slot.put("x")

    assert await asyncio.wait_for(getter, 1) == "x"


async def test_latest_only_clear_drops_the_waiting_item():
    slot = LatestOnly()
    slot.put(1)
    slot.clear()

    assert await waiting(slot) is None


async def test_clear_all_queues_clears_partials_and_utterance_ends():
    queues.partial_audio.put(1)
    queues.utterance_ends.put_nowait(UtteranceEnd(call_id=0, utterance=1, final=False))

    queues.clear_all_queues()

    assert await waiting(queues.partial_audio) is None
    assert queues.utterance_ends.empty()


async def test_latest_only_counts_clears_but_not_gets():
    slot = LatestOnly()
    before = slot.cleared

    slot.put(1)
    await slot.get()
    assert slot.cleared == before  # taking the item is not a clear

    slot.clear()
    assert slot.cleared == before + 1
