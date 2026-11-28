import os
import tempfile

# Point the app at a throwaway database before any voice_agent module is
# imported (the engine is created from settings at import time).
_DB_DIR = tempfile.mkdtemp(prefix="voice-agent-tests-")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_DB_DIR}/test.db"
os.environ["SEED_DB"] = "false"

import json  # noqa: E402
from datetime import date, datetime, time, timedelta  # noqa: E402

import pytest  # noqa: E402
from sqlmodel import SQLModel  # noqa: E402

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
