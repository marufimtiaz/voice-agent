"""Synthetic caller for end-to-end checks.

Voices two caller lines with Kokoro, streams them to a running server over
/media-stream as real-time 512-sample 16 kHz frames, interrupts the first
answer, prints a timeline of everything the server sent, and exits non-zero
unless the events the browser relies on all arrived.

    uv run python scripts/synthetic_call.py --port 8799 [--interrupt-after 1.5]
"""
import argparse
import asyncio
import base64
import json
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


def say(kokoro: Kokoro, text: str) -> np.ndarray:
    audio, rate = kokoro.create(text, voice="am_adam", speed=1.0, lang="en-us")
    return resample_audio(audio, rate, RATE).astype(np.float32)


async def run(port: int, interrupt_after: float, timeout: float) -> int:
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
    }
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(checks.values()) else 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--interrupt-after", type=float, default=1.5,
                        help="seconds of agent audio before the caller cuts in")
    parser.add_argument("--timeout", type=float, default=60.0, help="total call length in seconds")
    args = parser.parse_args()
    sys.exit(asyncio.run(run(args.port, args.interrupt_after, args.timeout)))


if __name__ == "__main__":
    main()
