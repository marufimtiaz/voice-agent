"""Synthetic caller for end-to-end checks.

Voices two caller lines with Kokoro, streams them to a running server over
/media-stream as real-time 512-sample 16 kHz frames, interrupts the first
answer, prints a timeline of everything the server sent, and exits non-zero
unless the events the browser relies on all arrived.

    uv run python scripts/synthetic_call.py --port 8799 [--interrupt-after 1.5]

With --compare-latency it also runs the same lines against a second server
(--port-off) started with LIVE_TRANSCRIPT=false, and fails if live transcripts
make the final transcript more than 50 ms later (median) than without them, or if
the "on" server did not send partials on every measured line, or the "off" server
sent any (otherwise the comparison is not partials on against partials off).
"""
import argparse
import asyncio
import base64
import json
import statistics
import sys
import time

import numpy as np
import websockets
from kokoro_onnx import Kokoro

from voice_agent.config import settings
from voice_agent.utils.audio import resample_audio

RATE = 16000
FRAME = 512
LINE_1 = "Hi. Can you tell me which doctors work at the hospital and what each of them specializes in?"
LINE_2 = "Sorry, wait. Is Doctor Smith working next Monday?"
# Lines for the latency comparison (the first is a throwaway warm-up).
WARM_UP_LINE = "Hello there, I would like some information please."
LATENCY_LINES = [
    "Which doctors are working this Monday afternoon?",
    "Is there a free slot with Doctor Smith tomorrow morning?",
    "Can you tell me what the cardiology doctor specializes in?",
    "I would like to know when the pediatrician is available this week.",
    "What time does the hospital open on Saturday?",
]
MAX_SLOWER_MS = 50
PARTIAL_MIN_LINE_SECONDS = 3.0
QUIET_SECONDS = 1.5


def say(kokoro: Kokoro, text: str) -> np.ndarray:
    audio, rate = kokoro.create(text, voice="am_adam", speed=1.0, lang="en-us")
    return resample_audio(audio, rate, RATE).astype(np.float32)


async def measure_latency(port: int, lines: list[np.ndarray]) -> list[tuple[float, float, int]]:
    """Speak each line to the server in real time, one at a time, and return for each
    (the server's own stt timing in ms, ms from the end of the line to the stt event,
    the number of live-transcript partials sent for the line, `done` ones not counted)."""
    state = {"last_message": time.monotonic(), "stt_at": None, "stt_ms": None, "partials": 0}
    results: list[tuple[float, float, int]] = []

    async with websockets.connect(f"ws://localhost:{port}/media-stream") as ws:
        await ws.send(json.dumps({"event": "start", "start": {"streamSid": "synthetic-latency"}}))

        async def receiver() -> None:
            async for raw in ws:
                msg = json.loads(raw)
                state["last_message"] = time.monotonic()
                if msg["event"] == "partial" and not msg.get("done"):
                    state["partials"] += 1
                elif msg["event"] == "stt" and state["stt_at"] is None:
                    state["stt_at"] = time.monotonic()
                elif msg["event"] == "timing" and msg.get("stage") == "stt" and state["stt_ms"] is None:
                    state["stt_ms"] = msg["ms"]

        async def send_frame(frame: np.ndarray) -> None:
            pcm = (np.clip(frame, -1, 1) * 32767).astype(np.int16).tobytes()
            await ws.send(json.dumps({"event": "media", "media": {"payload": base64.b64encode(pcm).decode()}}))
            await asyncio.sleep(FRAME / RATE)

        recv_task = asyncio.create_task(receiver())
        silence = np.zeros(FRAME, dtype=np.float32)
        try:
            for line in lines:
                state.update(stt_at=None, stt_ms=None, partials=0)
                for i in range(0, len(line), FRAME):
                    frame = line[i:i + FRAME]
                    await send_frame(np.pad(frame, (0, FRAME - len(frame))))
                ended = time.monotonic()
                # Silence ends the utterance; then wait until the agent has gone quiet.
                deadline = ended + 60
                while time.monotonic() < deadline:
                    await send_frame(silence)
                    if state["stt_at"] is not None and time.monotonic() - state["last_message"] > QUIET_SECONDS:
                        break
                if state["stt_at"] is None or state["stt_ms"] is None:
                    raise RuntimeError(f"no stt answer from port {port}")
                results.append((float(state["stt_ms"]), (state["stt_at"] - ended) * 1000,
                                state["partials"]))
        finally:
            recv_task.cancel()
    return results


def utterance_checks(events: list[dict], first_line_seconds: float) -> dict[str, bool]:
    """Checks on the live transcript events of one call."""
    partials: dict[int, list[dict]] = {}
    for e in events:
        if e["event"] == "partial":
            partials.setdefault(e["utterance"], []).append(e)
    stt_utterances = [e["utterance"] for e in events if e["event"] == "stt"]

    def before_first_stt(utterance: int) -> int:
        count = 0
        for e in events:
            if e["event"] == "stt" and e["utterance"] == utterance:
                break
            if e["event"] == "partial" and e["utterance"] == utterance and not e.get("done"):
                count += 1
        return count

    never_shrinks = True
    for items in partials.values():
        settled = ""
        for e in items:
            if e.get("done"):
                continue
            new = e["settled"]
            never_shrinks &= new.startswith(settled)
            settled = new
    closed = all(
        u in stt_utterances or any(e.get("done") for e in items) for u, items in partials.items()
    )
    checks = {
        "settled text never shrinks": never_shrinks,
        "every utterance with partials is closed": closed,
    }
    if first_line_seconds >= PARTIAL_MIN_LINE_SECONDS:
        checks["at least 2 partials before the first stt"] = (
            bool(stt_utterances) and before_first_stt(stt_utterances[0]) >= 2
        )
    return checks


def partials_check(on: list[int], off: list[int]) -> dict[str, bool]:
    """Whether the comparison really was partials on against partials off, from the
    partials each server sent per measured line. A slow pass turns partials off for
    the rest of a call, so "on" must have sent some on every line, not just once."""
    return {
        "live transcript on: partials on every measured line": bool(on) and all(n > 0 for n in on),
        "live transcript off: no partials": sum(off) == 0,
    }


async def compare_latency(port_on: int, port_off: int, kokoro: Kokoro) -> bool:
    lines = [say(kokoro, text) for text in LATENCY_LINES]
    warm_up = say(kokoro, WARM_UP_LINE)
    medians: dict[str, tuple[float, float]] = {}
    partials: dict[str, list[int]] = {}
    for label, port in (("on", port_on), ("off", port_off)):
        # The first line is a throwaway; only the rest is measured.
        measured = (await measure_latency(port, [warm_up] + lines))[1:]
        medians[label] = (
            statistics.median(r[0] for r in measured),
            statistics.median(r[1] for r in measured),
        )
        partials[label] = [r[2] for r in measured]
        print(f"live transcript {label:<3} (port {port}): "
              f"median stt {medians[label][0]:.0f} ms, "
              f"median end of line to stt event {medians[label][1]:.0f} ms over {len(measured)} lines, "
              f"partials per line {partials[label]}")
    stt_diff = medians["on"][0] - medians["off"][0]
    end_diff = medians["on"][1] - medians["off"][1]
    print(f"on minus off: stt {stt_diff:+.0f} ms, end of line to stt event {end_diff:+.0f} ms")
    checks = {
        **partials_check(partials["on"], partials["off"]),
        f"live transcript adds at most {MAX_SLOWER_MS} ms":
            stt_diff <= MAX_SLOWER_MS and end_diff <= MAX_SLOWER_MS,
    }
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    return all(checks.values())


async def run(port: int, interrupt_after: float, timeout: float,
              port_off: int | None = None, compare: bool = False) -> int:
    if compare and port_off is None:
        raise SystemExit("--compare-latency needs --port-off")
    # The same model files the server's TTS loads (KOKORO_MODEL_PATH / KOKORO_VOICES_PATH).
    kokoro = Kokoro(settings.KOKORO_MODEL_PATH, settings.KOKORO_VOICES_PATH)
    line_1, line_2 = say(kokoro, LINE_1), say(kokoro, LINE_2)

    start = time.monotonic()
    timeline: list[tuple[float, str, object]] = []

    def note(kind: str, detail: object = "") -> None:
        timeline.append((round(time.monotonic() - start, 2), kind, detail))

    mic: asyncio.Queue = asyncio.Queue()
    await mic.put(line_1)
    state = {"first_media": None, "interrupted": False, "interrupted_at": None, "audio_after": 0.0}
    kinds: list[str] = []  # event names in arrival order, media excluded
    events: list[dict] = []

    async with websockets.connect(f"ws://localhost:{port}/media-stream") as ws:
        await ws.send(json.dumps({"event": "start", "start": {"streamSid": "synthetic"}}))

        async def sender() -> None:
            silence = np.zeros(FRAME, dtype=np.float32)
            buf = np.array([], dtype=np.float32)
            while True:
                if len(buf) == 0 and not mic.empty():
                    buf = mic.get_nowait()
                    note("caller speaks", f"{len(buf) / RATE:.2f}s")
                if len(buf):
                    frame, buf = buf[:FRAME], buf[FRAME:]
                    if len(frame) < FRAME:
                        frame = np.pad(frame, (0, FRAME - len(frame)))
                else:
                    frame = silence
                pcm = (np.clip(frame, -1, 1) * 32767).astype(np.int16).tobytes()
                await ws.send(json.dumps({"event": "media", "media": {"payload": base64.b64encode(pcm).decode()}}))
                await asyncio.sleep(FRAME / RATE)

        async def receiver() -> None:
            async for raw in ws:
                msg = json.loads(raw)
                kind = msg["event"]
                if kind == "media":
                    seconds = len(base64.b64decode(msg["media"]["payload"])) / 2 / RATE
                    if state["first_media"] is None:
                        state["first_media"] = time.monotonic()
                        note("agent audio starts")
                    if state["interrupted_at"] is not None:
                        state["audio_after"] += seconds
                    if not state["interrupted"] and time.monotonic() - state["first_media"] > interrupt_after:
                        state["interrupted"] = True
                        await mic.put(line_2)
                    continue
                kinds.append(kind)
                events.append(msg)
                if kind == "interrupt":
                    state["interrupted_at"] = time.monotonic()
                note(kind, {k: v for k, v in msg.items() if k != "event"})

        tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
        await asyncio.sleep(timeout)
        for task in tasks:
            task.cancel()

    for at, kind, detail in timeline:
        print(f"{at:6.2f}s  {kind:<20} {detail}")
    print(f"agent audio after interrupt: {state['audio_after']:.2f}s")

    phases = [e.get("phase") for e in events if e["event"] == "turn"]
    timing_stages = {e.get("stage") for e in events if e["event"] == "timing"}
    checks = {
        "turn thinking then done": "thinking" in phases and "done" in phases
        and phases.index("thinking") < len(phases) - 1 - phases[::-1].index("done"),
        "timing stt and llm": {"stt", "llm"} <= timing_stages,
        "tool event": "tool" in kinds,
        "clear directly followed by interrupt": any(
            a == "clear" and b == "interrupt" for a, b in zip(kinds, kinds[1:])
        ),
        "agent audio after interrupt": state["audio_after"] > 0,
        **utterance_checks(events, len(line_1) / RATE),
    }
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    if compare:
        await asyncio.sleep(2)  # let the servers release the call before the next connection
        checks["latency comparison"] = await compare_latency(port, port_off, kokoro)
    return 0 if all(checks.values()) else 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--interrupt-after", type=float, default=1.5,
                        help="seconds of agent audio before the caller cuts in")
    parser.add_argument("--timeout", type=float, default=60.0, help="total call length in seconds")
    parser.add_argument("--port-off", type=int,
                        help="port of a server started with LIVE_TRANSCRIPT=false, for --compare-latency")
    parser.add_argument("--compare-latency", action="store_true",
                        help="compare the final transcript's timing with live transcripts on (--port) and off (--port-off)")
    args = parser.parse_args()
    if args.compare_latency and args.port_off is None:
        parser.error("--compare-latency needs --port-off")
    sys.exit(asyncio.run(run(args.port, args.interrupt_after, args.timeout, args.port_off, args.compare_latency)))


if __name__ == "__main__":
    main()
