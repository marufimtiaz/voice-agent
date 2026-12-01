import os
import tempfile

# Point the app at a throwaway database before any voice_agent module is
# imported (the engine is created from settings at import time).
_DB_DIR = tempfile.mkdtemp(prefix="voice-agent-tests-")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_DB_DIR}/test.db"
os.environ["SEED_DB"] = "false"

import asyncio  # noqa: E402
import base64  # noqa: E402
import dataclasses  # noqa: E402
import json  # noqa: E402
import time as _time  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from datetime import date, datetime, time, timedelta  # noqa: E402

import pytest  # noqa: E402
import numpy as np  # noqa: E402
from fastapi import WebSocketDisconnect  # noqa: E402
from sqlmodel import SQLModel  # noqa: E402

from voice_agent.api.websocket import ConnectionManager  # noqa: E402
from voice_agent.config import settings  # noqa: E402
from voice_agent.core.queue_manager import AudioChunk, LatestOnly, queues  # noqa: E402

from voice_agent.core.database import async_engine, init_db  # noqa: E402
from voice_agent.core.seed import seed_doctors  # noqa: E402
from voice_agent.services.tools import AppointmentToolkit  # noqa: E402


@pytest.fixture
async def empty_db():
    """A database with no tables; the test creates what it needs."""
    async with async_engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.drop_all)
        await conn.exec_driver_sql("DROP TABLE IF EXISTS appointment")
    yield async_engine
    await async_engine.dispose()


@pytest.fixture
async def db(empty_db):
    """A fresh, seeded database: Dr. Smith (Cardiologist, Mon-Fri 9-17),
    Dr. Jones (Dermatologist, Mon/Wed/Fri 8-12), Dr. House (Diagnostician, Tue/Thu 10-14)."""
    await init_db()
    await seed_doctors()
    yield empty_db


def next_weekday(weekday: int) -> date:
    """The next date strictly after today with the given weekday (0 = Monday)."""
    d = date.today() + timedelta(days=1)
    while d.weekday() != weekday:
        d += timedelta(days=1)
    return d


def at(day: date, hour: int, minute: int = 0) -> str:
    return datetime.combine(day, time(hour, minute)).isoformat()


async def call(tool: str, **args) -> dict:
    """Invoke a tool exactly as the LLM does: JSON arguments in, JSON out."""
    return json.loads(await AppointmentToolkit.execute_tool(tool, json.dumps(args)))


RATE = settings.SAMPLE_RATE


@pytest.fixture(autouse=True)
def fresh_queues():
    """New queues per test: asyncio queues stick to the event loop that first used them."""
    for f in dataclasses.fields(queues):
        if f.type is asyncio.Queue:
            setattr(queues, f.name, asyncio.Queue())
    queues.partial_audio = LatestOnly()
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
        self.events.append((_time.monotonic(), json.loads(text)))

    async def send_json(self, data):
        self.events.append((_time.monotonic(), data))

    def audio_seconds(self) -> float:
        samples = sum(
            len(base64.b64decode(m["media"]["payload"])) // 2
            for _, m in self.events if m["event"] == "media"
        )
        return samples / RATE

    def clears(self) -> int:
        return sum(1 for _, m in self.events if m["event"] == "clear")


@pytest.fixture(name="call")
async def call_session():
    """A connected call; named `call` for tests (the plain `call` here invokes tools)."""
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
