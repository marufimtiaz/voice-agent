import httpx
import pytest
from sqlalchemy import inspect

from voice_agent.core.database import init_db
from voice_agent.core.models import Appointment
from tests.test_migration import appointment_rows, make_old_database
from tests.test_schedule import get_schedule


# --- Legacy appointment table migration -------------------------------------

@pytest.fixture
async def legacy_db(empty_db):
    """empty_db, also cleaning up a half-migrated appointment_legacy table."""
    async def drop_legacy():
        async with empty_db.begin() as conn:
            await conn.exec_driver_sql("DROP TABLE IF EXISTS appointment_legacy")
    await drop_legacy()
    yield empty_db
    await drop_legacy()


async def table_names(engine) -> set[str]:
    async with engine.connect() as conn:
        return set(await conn.run_sync(lambda sync: inspect(sync).get_table_names()))


async def test_failed_migration_leaves_the_old_table_untouched(legacy_db, monkeypatch):
    await make_old_database(legacy_db)
    table = Appointment.__table__  # type: ignore[attr-defined]
    create = table.create

    def create_then_fail(conn, **kw):
        create(conn, **kw)
        raise RuntimeError("killed mid-migration")

    monkeypatch.setattr(table, "create", create_then_fail)
    with pytest.raises(RuntimeError):
        await init_db()
    monkeypatch.undo()

    tables = await table_names(legacy_db)
    assert "appointment" in tables
    assert "appointment_legacy" not in tables

    # The next start migrates the rows as if nothing had happened.
    await init_db()
    assert await appointment_rows(legacy_db) == [
        (1, "Ann Lee", "cancelled", None),
        (2, "Cy Diaz", "scheduled", None),
    ]


# --- /api/schedule date handling --------------------------------------------

@pytest.mark.parametrize("raw", ["0001-01-01", "9999-12-31", "2026-02-30", "tomorrow", "20261130"])
async def test_schedule_rejects_unusable_dates(db, raw):
    response = await get_schedule(raw=raw)

    assert response.status_code == 400


@pytest.mark.parametrize("raw", ["0001-01-02", "9999-12-30"])
async def test_schedule_answers_for_the_edge_dates_it_accepts(db, raw):
    response = await get_schedule(raw=raw)

    assert response.status_code == 200
    assert response.json()["date"] == raw


# --- Starting the server -----------------------------------------------------

async def test_app_serves_the_front_end_from_any_working_directory(tmp_path, monkeypatch):
    from voice_agent.main import app

    monkeypatch.chdir(tmp_path)
    # ASGITransport skips the lifespan, so no models are loaded.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        page = await client.get("/")
        script = await client.get("/static/js/dsp.js")

    assert page.status_code == 200
    assert "<html" in page.text.lower()
    assert script.status_code == 200


def test_run_starts_uvicorn_on_the_app(monkeypatch):
    import uvicorn
    from voice_agent import main

    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kw: calls.append((args, kw)))
    monkeypatch.delenv("HOST", raising=False)
    monkeypatch.delenv("PORT", raising=False)

    main.run()

    assert calls == [(("voice_agent.main:app",), {"host": "127.0.0.1", "port": 8000})]


def test_run_takes_host_and_port_from_the_environment(monkeypatch):
    import uvicorn
    from voice_agent import main

    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kw: calls.append((args, kw)))
    monkeypatch.setenv("HOST", "0.0.0.0")
    monkeypatch.setenv("PORT", "8443")

    main.run()

    assert calls == [(("voice_agent.main:app",), {"host": "0.0.0.0", "port": 8443})]

